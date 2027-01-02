"""Local print archive. All file operations are run in the HA executor."""

from base64 import b64encode
from contextlib import closing, contextmanager
from datetime import datetime
import hashlib
import json
from pathlib import Path
import sqlite3

PAGE_SIZE = 12


def fingerprint(*values):
    return hashlib.sha256(json.dumps(values, separators=(",", ":")).encode()).hexdigest()


def database_path(hass):
    return Path(hass.config.path("anyprinthub", "history.sqlite3"))


@contextmanager
def _database(path):
    if path.parent.is_symlink() or path.is_symlink():
        raise OSError("Invalid history path")
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    if not path.exists():
        path.touch(mode=0o600, exist_ok=True)
    with closing(sqlite3.connect(path, timeout=5)) as db, db:
        db.execute("""CREATE TABLE IF NOT EXISTS prints (
            scope TEXT NOT NULL, job TEXT NOT NULL, task TEXT, stamp TEXT NOT NULL,
            result TEXT NOT NULL, details TEXT NOT NULL, picture BLOB,
            PRIMARY KEY (scope, job))""")
        db.execute("CREATE INDEX IF NOT EXISTS recent ON prints(scope,stamp DESC,job DESC)")
        db.execute("CREATE INDEX IF NOT EXISTS tasks ON prints(scope,task)")
        db.execute("CREATE TABLE IF NOT EXISTS totals (scope TEXT PRIMARY KEY, count INTEGER NOT NULL)")
        yield db


def missing_details(path, keys):
    """Only backfill known projects. No clear-text cloud identifiers in the cache."""
    with _database(path) as db:
        return [(scope, job) for scope, job in keys if db.execute(
            "SELECT 1 FROM prints WHERE scope=? AND job=? AND json_extract(details,'$.slicer') IS NULL",
            (scope, job)).fetchone()]


def add_details(path, scope, job, detail):
    with _database(path) as db:
        db.execute("""UPDATE prints SET details=json_set(details,'$.slicer',json(?))
                      WHERE scope=? AND job=? AND json_extract(details,'$.slicer') IS NULL""",
                   (json.dumps(detail, allow_nan=False), scope, job))


def save(path, records, totals):
    """Merge a page atomically. Cloud URLs never enter SQLite."""
    missing = {}
    with _database(path) as db:
        db.execute("BEGIN IMMEDIATE")
        db.executemany("""INSERT INTO totals VALUES (?,?) ON CONFLICT(scope)
            DO UPDATE SET count=excluded.count WHERE count!=excluded.count""", totals.items())
        for scope, key, task, data, url in records:
            # Join a task-only MQTT observation to the exact cloud project, never by name.
            if task:
                if key == task:
                    matches = db.execute("SELECT job FROM prints WHERE scope=? AND task=?", (scope, task)).fetchall()
                    if len(matches) > 1:
                        continue
                    if matches:
                        key = matches[0][0]
                else:
                    db.execute("UPDATE OR IGNORE prints SET job=? WHERE scope=? AND job=?", (key, scope, task))
            previous = db.execute(
                "SELECT details, picture IS NULL FROM prints WHERE scope=? AND job=?", (scope, key)
            ).fetchone()
            old = json.loads(previous[0]) if previous else {}
            if old.get("result") in ("finished", "failed", "cancelled") and data["result"] == "active":
                continue
            merged = {**old, **data}
            if old.get("result") == "failed":
                merged["result"] = "failed"
            if old.get("estimated") is False and data.get("estimated"):
                merged.update({k: old[k] for k in ("amount", "unit", "estimated")})
            if old != merged or task:
                db.execute("""INSERT INTO prints(scope,job,task,stamp,result,details) VALUES(?,?,?,?,?,?)
                    ON CONFLICT(scope,job) DO UPDATE SET task=coalesce(excluded.task,task),
                    stamp=excluded.stamp,result=excluded.result,details=excluded.details
                    WHERE details!=excluded.details OR (task IS NULL AND excluded.task IS NOT NULL)""",
                    (scope, key, task, merged.get("date", ""), merged["result"], json.dumps(merged)))
            if url and (not previous or previous[1]):
                missing[scope, key] = url
    return missing


def store_picture(path, scope, key, picture):
    with _database(path) as db:
        db.execute("UPDATE prints SET picture=? WHERE scope=? AND job=? AND picture IS NULL",
                   (picture, scope, key))


def _preview_name(value):
    if not isinstance(value, str):
        return ""
    name = value.replace(chr(92), "/").rsplit("/", 1)[-1].strip().casefold()
    for suffix in (".gcode.3mf", ".gcode.gz", ".gcode", ".3mf"):
        if name.endswith(suffix):
            return name[:-len(suffix)]
    return name


def file_preview(path, scope, name):
    """Illustration only. A matching name is never evidence for a print order."""
    with _database(path) as db:
        key = _preview_name(name)
        if not key:
            return None
        db.create_function("preview_name", 1, _preview_name, deterministic=True)
        row = db.execute("""SELECT picture FROM prints WHERE scope=? AND picture IS NOT NULL
            AND preview_name(json_extract(details,'$.name'))=?
            ORDER BY json_extract(details,'$.name')=? DESC,stamp DESC,job DESC LIMIT 1""",
            (scope, key, name)).fetchone()
        return b64encode(row[0]).decode("ascii") if row else None


def statistics(path, scope, zone):
    """Summarize a printer's completed records without loading thumbnails or returning job names."""
    results = dict(finished=0, failed=0, cancelled=0)
    totals = dict(count=0, minutes=0, timed=0, grams=0, weighed=0, estimated=False)
    months = {}
    with _database(path) as db:
        rows = db.execute("""SELECT stamp,result,details FROM prints
            WHERE scope=? AND result IN ('finished','failed','cancelled')""", (scope,))
        for stamp, result, raw in rows:
            item = json.loads(raw)
            results[result] += 1
            targets = [totals]
            if stamp:
                date = datetime.fromisoformat(stamp).astimezone(zone)
                month = date.year*12 + date.month-1
                if month not in months:
                    months[month] = dict(count=0, minutes=0, timed=0, grams=0, weighed=0, estimated=False)
                targets.append(months[month])
            for group in targets:
                group["count"] += 1
                if ("minutes" in item and item.get("unit") in ("kg", "g") and "amount" in item):
                    basis = group.setdefault("cost_basis", {"count": 0, "grams": 0, "minutes": 0})
                    basis["count"] += 1
                    basis["grams"] += item["amount"] * (1000 if item["unit"] == "kg" else 1)
                    basis["minutes"] += item["minutes"]
                if item.get("unit") in ("ml", "mL", "L") and "amount" in item:
                    volume = item["amount"] * (1000 if item["unit"] == "L" else 1)
                    group["ml"] = group.get("ml", 0) + volume
                    group["measured"] = group.get("measured", 0) + 1
                    if "minutes" in item:
                        resin = group.setdefault("resin_basis", {"count": 0, "ml": 0, "minutes": 0})
                        resin["count"] += 1
                        resin["ml"] += volume
                        resin["minutes"] += item["minutes"]
                if "minutes" in item:
                    group["minutes"] += item["minutes"]
                    group["timed"] += 1
                if item.get("unit") in ("kg", "g") and "amount" in item:
                    group["grams"] += item["amount"] * (1000 if item["unit"] == "kg" else 1)
                    group["weighed"] += 1
                    group["estimated"] |= bool(item.get("estimated"))
    recent = []
    if months:
        last = max(months)
        for key in range(last-5, last+1):
            year, month = divmod(key, 12)
            recent.append(dict(year=year, month=month+1, **months.get(key, {"count": 0})))
    return dict(results=results, totals=totals, months=recent)


def page(path, scope, number):
    with _database(path) as db:
        db.execute("BEGIN")
        total = db.execute("SELECT count FROM totals WHERE scope=?", (scope,)).fetchone()
        count = db.execute("SELECT count(*) FROM prints WHERE scope=? AND result!='active'", (scope,)).fetchone()[0]
        rows = db.execute("""SELECT details,picture FROM prints WHERE scope=? AND result!='active'
            ORDER BY stamp DESC,job DESC LIMIT ? OFFSET ?""", (scope, PAGE_SIZE, (number-1)*PAGE_SIZE))
        jobs = []
        for raw, image in rows:
            item = json.loads(raw)
            if image:
                item["thumbnail"] = b64encode(image).decode("ascii")
            jobs.append(item)
        return {"jobs": jobs, "total": total[0] if total else None, "saved": count,
                "more": number * PAGE_SIZE < count}
