"""Strict ACE orders. Display slot numbers and AMS mapping indices are never wire addresses."""

from .spools import PRIMARY, SECONDARY

GROUPS = (PRIMARY, SECONDARY)
MATERIALS = ("PLA", "PLA SE", "PETG", "ABS", "ASA", "PC", "PA", "PACF", "HIPS")
ORDERS = {"dry": 1207, "stop": 1207, "feed": 1208, "finish": 1208, "retract": 1208,
          "edit": 1211, "refill": 1212}
FIELDS = {"dry": {"temperature", "minutes"}, "stop": set(), "feed": {"slot"},
          "finish": {"slot"}, "retract": {"slot"}, "edit": {"slot", "material", "color"},
          "refill": {"enabled"}}


def integer(value, low, high):
    return type(value) is int and low <= value <= high


def valid(action, box, args):
    if (not integer(box, 0, 1) or not isinstance(action, str) or action not in FIELDS
            or not isinstance(args, dict) or args.keys() != FIELDS[action]):
        return False
    if "slot" in args and not integer(args["slot"], 1, 4):
        return False
    if action == "dry":
        return integer(args["temperature"], 40, 55) and integer(args["minutes"], 30, 720)
    if action == "edit":
        color = args["color"]
        return (args["material"] in MATERIALS and isinstance(color, list)
                and len(color) == 3 and all(integer(v, 0, 255) for v in color))
    if action == "refill":
        return type(args["enabled"]) is bool
    return True


def payload(printer, action, box, args):
    if (not valid(action, box, args) or not isinstance(printer, str) or not printer.isascii()
            or not printer.isdigit() or not 0 < len(printer) <= 20 or not int(printer)):
        raise ValueError("Invalid ACE request")
    data = {"id": box}
    if action in ("dry", "stop"):
        data["drying_status"] = {"duration": args.get("minutes", 0), "remain_time": None,
                                 "status": int(action == "dry"), "target_temp": args.get("temperature", 40)}
    elif action == "refill":
        data["auto_feed"] = int(args["enabled"])
    elif action == "edit":
        data["slots"] = [{"index": args["slot"] - 1, "type": args["material"], "color": args["color"]}]
    else:
        data["feed_status"] = {"slot_index": -1 if action == "retract" else args["slot"] - 1,
                               "type": {"feed": 1, "retract": 2, "finish": 3}[action]}
    return {"printer_id": int(printer), "project_id": 0, "order_id": ORDERS[action],
            "data": {"multi_color_box": [data]}}


def presets(options):
    values = (options.get(f"ace_preset_{n}") for n in range(1, 5))
    return [value if valid("dry", 0, value) else None for value in values]


def available(groups, box, active, idle, finish):
    """Offer only actions supported by explicit device readings."""
    group = groups.get(GROUPS[box])
    if not group or group.get("connected") is not True:
        return {}
    actions = {}
    if active is True:
        actions["stop"] = True
    if not idle or finish:
        return actions
    if active is False:
        actions["dry"] = True
    if isinstance(group["auto_feed"], bool):
        actions["refill"] = True
    # Retraction has no slot on the wire. Require a single unambiguous loaded path.
    loaded = [(g["box_id"], g["loaded_slot"]) for g in groups.values()
              if g["source"] != "external" and g["loaded_slot"] != -1]
    if any(g["source"] == "external" and g["spool_info"][0]["spool_loaded"] for g in groups.values()):
        loaded.append((-1, None))
    for item in group["spool_info"]:
        if not item["spool_loaded"] or item["reserved_by_ace"]:
            continue
        slot = item["local_slot"]
        if item["editable"]:
            actions.setdefault("edit", []).append(slot)
        if not loaded:
            actions.setdefault("feed", []).append(slot)
        elif loaded == [(box, slot - 1)]:
            actions["retract"] = [slot]
    return actions


def allowed(view, box, action, args):
    if not valid(action, box, args):
        return False
    enabled = view.get("boxes", {}).get(str(box), {}).get(action)
    return args["slot"] in (enabled or []) if "slot" in args else enabled is True


def matches(group, dry, action, args):
    """Only observable state transitions count. Finish has no distinct readback."""
    if not group or not group.get("connected"):
        return False
    if action in ("dry", "stop"):
        return dry is not None and (not dry.active if action == "stop" else
                                    dry.active and dry.target == args["temperature"])
    if action == "refill":
        return group["auto_feed"] is args["enabled"]
    if action == "edit":
        item = group["spool_info"][args["slot"] - 1]
        return item["color"] == args["color"] and item["material_type"] == args["material"]
    if action == "feed":
        return group["loaded_slot"] == args["slot"] - 1
    return action == "retract" and group["loaded_slot"] == -1
