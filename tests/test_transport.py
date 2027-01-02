"""Exercise the standalone provider using entirely synthetic data."""

import json
import os
import ssl
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock, patch

import aiohttp

from custom_components.anyprinthub import hardware
from custom_components.anyprinthub.cloud import Application, Cloud, CloudError
from custom_components.anyprinthub.mqtt import Broker, make_client, routes
from custom_components.anyprinthub.snapshot import project
from custom_components.anyprinthub.spools import merge_cloud
from custom_components.anyprinthub.telemetry import PREPARATION, job_readings, readings, report


def response(payload, status=200, retry=None):
    class Response:

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        async def iter_chunked(self, size):
            yield json.dumps(payload).encode()

    result = Response()
    result.content = result
    result.status = status
    result.headers = {"Retry-After": retry} if retry else {}
    return result


class CloudTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.http = Mock()
        self.api = Cloud(self.http, Application("fixture", "dummy-value"))

    def test_toolpath_preview_omits_travel_and_handles_modes_arcs_and_gzip(self):
        import base64
        import gzip
        import io
        import struct
        from custom_components.anyprinthub.toolpath import preview

        source = (b"G90\nM82\nG0 X10 Y10 Z1\nG1 X20 E5\nG1 Y60 E3\nG92 E0\n"
                  b"G91\nM83\nG1 X10 E1\nG90\nM83\nG3 X32 Y60 I1 J0 E1\n")
        data = preview(io.BytesIO(source), "part.gcode")
        self.assertEqual(preview(io.BytesIO(gzip.compress(source)), "part.gcode.gz"), data)
        lines = list(struct.iter_unpack("<6f", base64.b64decode(data)))
        self.assertEqual(lines[0], (10, 10, 1, 20, 10, 1))
        self.assertEqual(lines[1], (20, 60, 1, 30, 60, 1))
        self.assertEqual(lines[-1][3:], (32, 60, 1))
        self.assertIsNone(preview(io.BytesIO(b"G1 X8 Y3\n"), "part.gcode"))
        self.assertIsNone(preview(io.BytesIO(b"G20\n"+source), "part.gcode"))
        self.assertIsNone(preview(io.BytesIO(source), "bad.gcode.gz"))

    def test_preview_layer_tags_and_tool_changes_follow_sampled_extrusions(self):
        import base64
        import io
        import struct
        from unittest.mock import patch
        from custom_components.anyprinthub import toolpath

        prime = b"M83\nG1 X8 E1\n"
        data = (b"; CHANGE_LAYER\n; layer num/total_layer_count: 1/2\nG0 Z0.2\n"
                b"G1 X3 E1\nG1 Y2 E1\nT1\nG1 X6 E1\n; CHANGE_LAYER\n"
                b"; layer num/total_layer_count: 2/2\nG0 Z0.4\nG1 X5 E1\nT0\nG1 X7 E1\nG1 X4 E1\n")
        for limit in (3, 32_000):
            animation = {}
            with patch.object(toolpath, "LIMIT", limit):
                paths = toolpath.preview(io.BytesIO(prime + data), "sample.gcode", animation)
            tags = list(struct.iter_unpack("<HB", base64.b64decode(animation["tags"])))
            self.assertEqual(len(base64.b64decode(paths)), 24*len(tags))
            expected = [(1, 0), (1, 0), (1, 1), (2, 1), (2, 0), (2, 0)]
            self.assertEqual(tags, expected[1::2] if limit == 3 else expected)
            self.assertEqual(animation["layers"], 2)
            self.assertFalse(animation["inferred"])
        z_only = b"M83\nG0 Z0.2\nG1 X1 E1\nG0 Z1\nG0 Z0.2\nG1 X2 E1\nG0 Z0.4\nG1 X3 E1\n"
        meta = {}
        self.assertTrue(toolpath.preview(io.BytesIO(z_only), "sample.gcode", meta))
        self.assertTrue(meta["inferred"])
        self.assertEqual(meta["layers"], 2)

    def test_camera_support_is_passive_and_model_specific(self):
        from custom_components.anyprinthub.camera_session import support
        from custom_components.anyprinthub.capabilities import detect
        from custom_components.anyprinthub.models import PRODUCTS

        for model, technology in PRODUCTS.items():
            video = 7 if technology == "resin" else 22
            profile = detect({"model": model, "type_function_ids": [video]})
            if profile.model.observation_only:
                self.assertIsNone(support(profile, {"peripheral_camera": SimpleNamespace(value="on")}))
                continue
            self.assertFalse(support(profile, {})["detected"])
            self.assertTrue(support(profile, {"peripheral_camera": SimpleNamespace(value="on")})["detected"])
            self.assertIsNone(support(profile, {"peripheral_camera": SimpleNamespace(value="off")}))
            self.assertIsNone(support(detect({"model": model, "type_function_ids": [29-video]}), {}))
        self.assertTrue(support(detect({"machine_type": 20023}), {})["legacy"])
        self.assertIsNone(support(detect({"model": "Kobra 3"}), {}))
        self.assertIsNone(support(detect({"machine_type": 20030, "model": "Kobra 2 Max"}), {}))

    async def test_camera_order_is_explicit_and_never_automatically_retried(self):
        from custom_components.anyprinthub.camera_session import prepare

        self.api.token = "session"
        self.http.request.side_effect = [response({"code": "200", "data": {}}), response({"code": 1, "data": {}})]
        data = await self.api.camera_order("9")
        self.assertEqual(self.http.request.call_count, 1)
        self.assertEqual(self.http.request.call_args.kwargs["json"],
                         {"order_id": 1001, "printer_id": 9, "shengwang_rtc_support": True})
        self.assertEqual(await prepare(self.http, data, True, "fixture"), {"transport": "legacy_required"})
        with self.assertRaises(ValueError):
            await prepare(self.http, data, False, "fixture")
        await self.api.camera_order("9", True)
        self.assertEqual(self.http.request.call_args.kwargs["json"], {"order_id": 1001, "printer_id": 9})
        self.api.profile = "web"
        with self.assertRaises(CloudError):
            await self.api.camera_order("9")
        self.assertEqual(self.http.request.call_count, 2)

    async def test_kinesis_viewer_restricts_endpoints_and_credentials(self):
        from custom_components.anyprinthub.camera_session import prepare

        token = dict(region="us-east-2", tmpSecretId="viewer", tmpSecretKey="fixture-only", sessionToken="sample")
        domain = "example.kinesisvideo.us-east-2.amazonaws.com"
        endpoints = [{"Protocol": proto, "ResourceEndpoint": proto.lower() + "://" + domain}
                     for proto in ("WSS", "HTTPS")]

        def replies():
            return [response({"ChannelInfo": {"ChannelARN": "fixture-channel"}}),
                    response({"ResourceEndpointList": endpoints}),
                    response({"IceServerList": [dict(Uris=["turn:" + domain + ":443?transport=udp"],
                                                     Username="fixture", Password="temporary")]})]

        self.http.post.side_effect = replies()
        view = await prepare(self.http, {"token": token}, True, "fixture")
        self.assertEqual(view["transport"], "kinesis")
        self.assertEqual(len(view["ice_servers"]), 2)
        self.assertTrue(view["signaling_url"].startswith("wss://" + domain + "/?"))
        self.assertIn("X-Amz-Expires=60", view["signaling_url"])
        self.assertNotIn("fixture-only", json.dumps(view))
        self.assertTrue(all(not call.kwargs["allow_redirects"] for call in self.http.post.call_args_list))
        self.assertEqual(self.http.post.call_count, 3)
        for endpoint in ("https://example.invalid", "https://user@" + domain, "https://" + domain + "/extra"):
            endpoints[1]["ResourceEndpoint"] = endpoint
            self.http.post.side_effect = replies()
            with self.assertRaises(ValueError):
                await prepare(self.http, {"token": token}, True, "fixture")
        self.assertEqual(self.http.post.call_count, 9)
        with self.assertRaises(ValueError):
            await prepare(self.http, {"token": token}, False, "fixture")

    async def test_session_profiles_use_distinct_headers_and_limit_web_access(self):
        app = self.api.application
        android = app.headers("sample", "android", "fixture-phone")
        self.assertEqual(android["XX-Device-Id"], "fixture-phone")
        self.assertEqual(android["Xx-Device-Type"], "android")
        self.assertEqual(android["Xx-Is-Cn"], "0")
        self.assertRegex(android["Xx-Nonce"], r"^[A-Za-z0-9]{22}$")
        web = app.headers("sample", "web")
        self.assertEqual(web["Origin"], "https://uc.makeronline.com")
        self.assertNotIn("XX-Device-Id", web)
        for value in [None, "", "a\nb", "x" * 129]:
            with self.assertRaises(CloudError):
                app.headers("sample", "android", value)
        self.api.profile = "web"
        self.api.token = "session-sample"
        self.assertNotIn(self.api.token, repr(self.api))
        with self.assertRaises(CloudError):
            await self.api.login("sample")
        with self.assertRaises(CloudError):
            await self.api.control("pause_print", "5", "9")
        with self.assertRaises(ValueError):
            make_client("fixture", "test", b"", profile="web")
        self.http.request.assert_not_called()

    def test_spool_distinguishes_mass_length_and_unknown_file_usage(self):
        from custom_components.anyprinthub import files
        from custom_components.anyprinthub.models import Model

        def parse(**extra):
            row = dict(id=1, old_filename="box.gcode", gcode_id=4, machine_type=20030, supplies_usage=8)
            return files.cloud_item(dict(row, **extra), 1, Model("20030", "Kobra X", "fdm"))

        self.assertIsNone(parse()["grams"])
        self.assertEqual(parse(supplies_unit="kg")["grams"], 8000)
        self.assertEqual(parse(supplies_unit="m")["meters"], 8)
        colors = [{"paint_index": 0, "filament_used": 13.75}, {"paint_index": 1, "filament_used": 9.83}]
        self.assertEqual(parse(paint_infos=colors)["grams"], 23.58)
        colors[1]["filament_unit"] = "mm"
        self.assertIsNone(parse(paint_infos=colors)["grams"])

    def test_spool_replacement_prefers_matching_color_and_usable_stock(self):
        from custom_components.anyprinthub.rolls import replacement

        slot = dict(bay="ace/0/1", material="PLA", color=[1, 2, 3], slot=2, source="ace", tag=None, loaded=True)
        spare = dict(material="PLA", color=[1, 2, 3], archived=False, estimated=True, name="Sample",
                     scope=None, bay=None, remaining=90)
        stock = {"other": dict(spare, scope="other"), "used": dict(spare, remaining=5),
                 "wrong": dict(spare, material="PETG"), "hidden": dict(spare, archived=True),
                 "free": spare, "loaded": dict(spare, scope="one", bay=slot["bay"], remaining=110),
                 "red": dict(spare, color=[255, 0, 0])}

        def suggest(*excluded):
            return replacement(stock, "one", {2: slot}, slot, 60, set(excluded))

        self.assertEqual(suggest()["slot"], 2)
        self.assertEqual(suggest("loaded")["id"], "free")
        self.assertFalse(suggest("loaded", "free")["same_color"])
        self.assertIsNone(suggest("loaded", "free", "red"))

    def test_spool_uid_cross_printer_duplicate_and_swap(self):
        from custom_components.anyprinthub import rolls, spools
        spool = {"status": 5, "index": 0, "type": "PLA", "color": [1, 2, 3], "sku": "demo"}
        self.assertIsNone(spools._tag(spool))
        spool["rfid_uid"] = "01020304"
        slot = rolls.slot_data(spools.cloud_spools({"multi_color_box": [{"id": 0, "slots": [spool]}]}, ""))[1]
        self.assertNotIn(spool["rfid_uid"], str(slot))
        roll = dict(archived=False, scope=None, bay=None, tag=slot["tag"], material="PLA", color=[1, 2, 3])
        a = {"slots": {1: slot}}
        rolls.reconcile({"r": roll}, {"one": a})
        self.assertEqual(roll["scope"], "one")
        rolls.reconcile({"r": roll}, {"one": a, "two": a})
        self.assertIsNone(roll["scope"])
        rolls.reconcile({"r": roll}, {"two": a})
        self.assertEqual(roll["scope"], "two")

    def test_spare_stock_and_history_previews(self):
        from custom_components.anyprinthub import archive, rolls
        with TemporaryDirectory() as folder:
            path = Path(folder) / "inventory.sqlite3"
            machine = dict(slots={}, busy=False, job=None, paints=[], file=None)

            def update(**msg):
                return rolls.update(path, "example", {"a": machine}, "2025-02-02", "a", msg)

            rev = update(action="list")[2]
            profile = dict(action="stock", name="Reserve", material="PLA", capacity=1000, remaining=40,
                           threshold=80, revision=rev, color=[12, 34, 56], manufacturer="Example")
            with self.assertRaises(ValueError):
                update(**profile, slot=2)
            state, totals, rev, _ = update(**profile)
            rid, = state["rolls"]
            assert state["rolls"][rid]["scope"] is None and totals["all"]["grams"] == 0
            slot = dict(slot=1, bay="ace/0/0", material="PLA", loaded=True, wire=0,
                        color=[12, 34, 56], tag=None, fed=True, source="ace")
            machine["slots"][1] = slot
            state, _, rev, _ = update(action="list")
            assert not rolls.locate(state["rolls"], "a", slot)
            state, _, _, _ = update(action="assign", revision=rev, roll=rid, slot=1)
            assert rolls.locate(state["rolls"], "a", slot) == rid
            archive.save(path, [("a","job",None,{"result":"finished","name":"Example.gcode.3mf"},None)], {})
            archive.store_picture(path, "a", "job", b"demo")
            self.assertEqual(archive.file_preview(path,"a","example.GCODE.GZ"), "ZGVtbw==")
            self.assertIsNone(archive.file_preview(path,"a","examples.3mf"))
            self.assertIsNone(archive.file_preview(path,"b","example.3mf"))

    def test_local_spool_profile_and_change_review(self):
        from custom_components.anyprinthub import rolls

        with TemporaryDirectory() as folder:
            path = Path(folder) / "temp.sqlite3"
            slot = dict(slot=1, bay="ace/0/0", material="PLA", loaded=True, wire=0,
                        color=[8, 9, 10], tag=None, fed=True)
            machine = dict(slots={1: slot}, busy=False, job=None, paints=[], file="example")

            def update(**msg):
                return rolls.update(path, "test", {"a": machine}, "2025-02-02", "a", msg)

            basic = dict(name="Test", capacity=1000, remaining=400, threshold=100, price=20)
            rev = update(action="list")[2]
            state, _, rev, _ = update(action="create", slot=1, revision=rev, **basic)
            rid = next(iter(state["rolls"]))
            state, _, rev, _ = update(action="edit", roll=rid, revision=rev, **basic, manufacturer="Other",
                                      product="Test+", material="PETG", color=[90, 8, 7],
                                      code="R-01", diameter=1.75, tare=185)
            stock = state["rolls"]
            self.assertEqual(rolls.locate(stock, "a", slot), rid)
            self.assertEqual(stock[rid]["reported_material"], "PLA")
            self.assertEqual(stock[rid]["reported_color"], [8, 9, 10])
            self.assertEqual(rolls.allocation(stock, "a", dict(machine, paints=[dict(grams=2, material="PETG")]), None), {})
            for bad in (dict(code="!"), dict(color=[0, 0, True]), dict(tare=-1),
                        dict(diameter=0.1), dict(product="test\n"), dict(material=" ")):
                with self.assertRaises(ValueError):
                    update(action="edit", roll=rid, revision=rev, **basic, **bad)
            slot["loaded"] = False
            update(action="list")
            slot["loaded"] = True
            state, _, next_rev, _ = update(action="list")
            self.assertIsNone(rolls.locate(state["rolls"], "a", slot))
            self.assertEqual(state["review"]["a"][slot["bay"]], rid)
            with self.assertRaises(ValueError):
                update(action="assign", roll=rid, slot=1, revision=rev)
            for code in ("r-01", rid.upper()):
                with self.assertRaises(ValueError):
                    update(action="create", slot=1, revision=next_rev, **basic, code=code)
            state, _, rev, _ = update(action="assign", roll=rid, slot=1, revision=next_rev)
            self.assertFalse(state["review"]["a"])
            self.assertEqual(state["rolls"][rid]["color"], [90, 8, 7])
            state, _, rev, booked = update(action="consume", roll=rid, revision=rev, grams=10)
            self.assertEqual(booked[rid], (10, False))
            state, _, _, booked = update(action="edit", roll=rid, revision=rev, **basic, code="")
            self.assertEqual(booked[rid], (10, False))
            self.assertIsNone(state["rolls"][rid]["code"])
            self.assertEqual(state["rolls"][rid]["manufacturer"], "Other")

    def test_spool_multicolor_single_receipt_and_cancelled_job(self):
        from custom_components.anyprinthub import archive, rolls
        import time

        with TemporaryDirectory() as folder:
            path = Path(folder) / "temp.sqlite3"
            slots = {i: dict(slot=i, bay=str(i), material="PLA", loaded=True, wire=i-1, color=[4,5,6],
                             tag=None, fed=False) for i in (1, 2)}
            machine = dict(slots=slots, busy=False, job=None, paints=[], file="example")
            def update(day="2025-02-02", msg=None, plan=None, account="test"):
                return rolls.update(path, account, {"a": machine}, day, "a", msg, plan)

            state, stats, rev, _ = update()
            for i in (1, 2):
                state, stats, rev, _ = update(msg=dict(action="create", name="Demo", capacity=750, remaining=400,
                                                    threshold=50, price=20, revision=rev, slot=i))
            first, second = state["rolls"]
            machine.update(busy=True, job="job1", paints=[dict(index=i, grams=5, material="PLA") for i in range(3)])
            plan = dict(file="example", until=time.time()+180, slots=[dict(index=i, wire=i%2, roll=r)
                                                                     for i,r in enumerate([first,second,first])])
            state, _, _, _ = update(plan=plan)
            machine["job"] = "job2"
            state, _, _, _ = update()
            self.assertTrue(any(x["entries"] == {first:10, second:5} for x in state["active"].values()))
            archive.save(path, [("a","job2",None,{"result":"finished"},None)], {})
            machine["job"] = None
            update()
            state, stats, rev, _ = update()
            self.assertEqual(update(msg={"action": "list"})[3], {first: (10, True), second: (5, True)})
            self.assertEqual(update(msg={"action": "list"}, account="other")[3], {})
            self.assertEqual(state["rolls"][first]["remaining"], 390)
            self.assertEqual(stats["day"]["grams"], 15)
            self.assertEqual(stats["all"]["cost"], 0.30)
            self.assertEqual(update("2025-03-01")[1]["month"]["grams"], 0)
            self.assertFalse(update(account="other")[0]["rolls"])
            update(plan=plan)
            machine["job"] = "job3"
            update()
            archive.save(path, [("a","job3",None,{"result":"cancelled"},None)], {})
            state, stats, rev, _ = update()
            self.assertEqual(stats["all"]["grams"], 15)
            self.assertEqual(state["last"]["a"], "manual")

    def test_local_gcode_metadata_and_bounds(self):
        import gzip
        from io import BytesIO
        from custom_components.anyprinthub import gcode
        from custom_components.anyprinthub.models import Model

        model = Model("20030", "Kobra X", "fdm")
        data = (b"; estimated printing time (normal mode) = 1h 2m 9s\n"
                b"; printer_model = Anycubic Kobra X\n; filament_type = PLA;PETG\n"
                b"; filament used [g] = 8.5, 14\n; filament used [mm] = 1200, 2300\n"
                b"; filament_colour = #ff0011;#213141\nG1 X10 Y10 E0.2\n")
        for raw, name in ((data, "demo.gcode"), (gzip.compress(data), "demo.gcode.gz")):
            item = gcode.analyze(BytesIO(raw), name, len(raw), model)
            self.assertEqual(item["seconds"], 3729)
            self.assertEqual(item["grams"], 22.5)
            self.assertEqual(item["meters"], 3.5)
            self.assertEqual(item["paints"][1]["material"], "PETG")
            self.assertEqual(item["paints"][0]["color"], [255, 0, 17])
            self.assertIsNone(item["reason"])
            wrong = gcode.analyze(BytesIO(raw), name, len(raw), Model(label="Kobra 3"))
            self.assertEqual(wrong["reason"], "model")
        for blob, name in ((b"G28\n", "a.gcode"), (data, "../a.gcode"), (data, "a.stl"),
                           (b"broken", "a.gcode.gz"), (data+b"\0", "a.gcode")):
            with self.assertRaises(ValueError):
                gcode.analyze(BytesIO(blob), name, len(blob), model)
        with patch.object(gcode, "MAX_DECODED", 10), self.assertRaises(ValueError):
            gcode.analyze(BytesIO(gzip.compress(data)), "a.gcode.gz", 100, model)

    async def test_upload_lock_claim_and_failure_cleanup(self):
        from custom_components.anyprinthub.cloud import LOCK, UNLOCK, CLAIM, DELETE
        self.api.token = "session"
        tx = SimpleNamespace(size=10, name="demo.gcode", sent=10, check=Mock(), chunks=Mock(), put=lambda operation: operation)
        target = "https://example.s3.us-east-2.amazonaws.com/demo?test=1"
        locked = {"code": 1, "data": {"id": 18, "preSignUrl": target}}
        empty = {"code": 1, "data": ""}
        self.http.request.side_effect = [
            response(locked), response({"code": 1, "data": {"id": 23}}), response(empty), response(empty),
            response(locked), response(empty), response({"code": 1, "data": {"used_bytes": 6, "total_bytes": 10}}),
        ]
        self.http.put.side_effect = [response(None), response(None, status=403)]
        self.assertEqual(await self.api.upload(tx, True), 23)
        lock, claim, release = self.http.request.call_args_list
        self.assertTrue(lock.args[1].endswith(LOCK) and claim.args[1].endswith(CLAIM))
        self.assertEqual(lock.kwargs["json"], {"name": "demo.gcode", "size": 10, "is_temp_file": 1})
        self.assertEqual(claim.kwargs["json"], {"user_lock_space_id": 18})
        self.assertTrue(release.args[1].endswith(UNLOCK))
        self.assertEqual(release.kwargs["json"], {"id": 18, "is_delete_cos": 0})
        self.assertFalse(self.http.put.call_args.kwargs["allow_redirects"])
        self.assertEqual(self.http.put.call_args.kwargs["headers"], {"Content-Length": "10"})
        await self.api.remove_file(23)
        self.assertTrue(self.http.request.call_args.args[1].endswith(DELETE))
        self.assertEqual(self.http.request.call_args.kwargs["json"], {"idArr":[23]})
        with self.assertRaises(CloudError):
            await self.api.upload(tx, True)
        self.assertEqual(self.http.request.call_args.kwargs["json"], {"id":18, "is_delete_cos":1})
        with self.assertRaisesRegex(CloudError, "no_space"):
            await self.api.upload(tx, False)
        with self.assertRaises(CloudError):
            await self.api._put_file("https://example.invalid/a?test=1", tx)
        self.assertEqual(self.http.put.call_count, 2)

    def test_file_delete_orders_and_acks(self):
        from custom_components.anyprinthub import files
        for source, code, action in (("usb", 102, "deleteUdisk"), ("local", 104, "deleteLocal")):
            item = dict(name="part.gcode", folder=False)
            order = files.delete_order("1", source, "/folder", item)
            self.assertEqual(order["order_id"], code)
            self.assertEqual(order["data"], {"filename":"part.gcode","filetype":-1,"path":"/folder"})
            with self.assertRaises(ValueError):
                files.delete_order("1", source, "/folder", dict(item, folder=True))
            msg = dict(type="file", action=action, state="success", msgid="ack")
            self.assertEqual(files.delete_report(msg), (source,"ack"))
            self.assertIsNone(files.delete_report(dict(msg, code=500)))

    async def test_file_library_paths_and_identity(self):
        self.api.token = "session"
        self.http.request.side_effect = [
            response({"code": 1, "data": []}),
            response({"code": 1, "data": {"used_bytes": 100, "total_bytes": 200, "other": 1}}),
            response({"code": 1, "data": {"file_id": 3, "gcode_id": 7}}),
            response({"code": 1, "data": {"msgid": "ok"}}),
        ]
        self.assertEqual(await self.api.file_page(2), [])
        self.assertEqual(self.http.request.call_args.kwargs["json"], {"page": 2, "limit": 20})
        self.assertEqual(await self.api.space(), {"used_bytes": 100, "total_bytes": 200})
        with self.assertRaises(CloudError):
            await self.api.file_colors({"_id": 4, "_gcode": 7})
        self.assertEqual(self.http.request.call_args.kwargs["params"], {"id": "7"})
        self.assertEqual(await self.api.file_order({"order_id": 103}), "ok")
        self.assertEqual([x.args[0] for x in self.http.request.call_args_list], ["POST","POST","GET","POST"])

    def test_file_list_folders_and_malformed_records(self):
        from custom_components.anyprinthub import files
        for action, source, order in (("listLocal", "local", 103), ("listUdisk", "usb", 101)):
            body = {"type": "file", "action": action, "state": "done", "data": {"list_mode": 0}}
            self.assertEqual(files.directory_report(body), (source, None, None, []))
            self.assertEqual(files.directory_order("1", source, "/Folder")["order_id"], order)
            with self.assertRaises(ValueError):
                files.directory_order("1", source, "/../Folder")
            body["data"].update(path="/", records=[{"filename": "../bad"}, {"filename": "Folder", "is_dir": 1},
                                                   {"filename": "gear.gcode"}, {"filename": "part.stl"}])
            rows = files.directory_report(body)[3]
            self.assertEqual(len(rows), 3)
            self.assertTrue(rows[0]["folder"])
            self.assertIsNone(rows[1]["reason"])
            self.assertEqual(rows[2]["reason"], "format")
            self.assertIsNone(files.directory_report(dict(body, code=400)))

    def test_slicer_preflight_and_color_mapping(self):
        from custom_components.anyprinthub import files, materials, spools
        from custom_components.anyprinthub.capabilities import Profile
        from custom_components.anyprinthub.models import Model
        from custom_components.anyprinthub.snapshot import Reading
        profile = Profile(Model("20030", "Kobra X", "fdm"))
        raw = {"id": 8, "gcode_id": 9, "old_filename": "Sample.gcode", "printer_names": ["Kobra X 0.4 nozzle"],
               "slice_param": {"curr_bed_type": "Textured PEI Plate", "paint_infos": [
                   {"paint_index": n, "material_type": "PLA", "paint_color": color, "filament_used": 10}
                   for n, color in enumerate([[255, 255, 255], [42, 42, 42], [20, 200, 40]])]}}
        item = files.cloud_item(raw, 1, profile.model)
        values = {"spool:x": True, "spool:-1:0": spools.Slot(5, "PETG", (42, 42, 42), None),
                  "spool:-1:1": spools.Slot(5, "PLA", (255, 255, 255), None),
                  "spool:0:0": spools.Slot(5, "PLA High Speed", (48, 48, 48), None),
                  "spool:0:2": spools.Slot(5, "PLA High Speed", (20, 190, 50), None),
                  "nozzle_diameter": Reading("0.4"), "build_plate_type": Reading("textured_pei_plate")}
        view = files.preparation(profile, values, item)
        self.assertTrue(all(c["state"] == "match" for c in view["checks"].values()))
        chosen = materials.suggestions(item["paints"], view["slots"])
        self.assertEqual(chosen, [2, 4, 6])
        with self.assertRaises(ValueError):
            files.start_order("1", "cloud", "/", item, view, chosen, {})
        with self.assertRaises(ValueError):
            files.start_order("1", "cloud", "/", item, view, [2, 1, 6], {}, variants=True)
        sent = files.start_order("1", "cloud", "/", item, view, chosen, {}, variants=True)
        self.assertEqual([x["ams_index"] for x in sent["ams_info"]["ams_box_mapping"]], [-3, 0, 2])
        self.assertEqual([x["material_type"] for x in sent["ams_info"]["ams_box_mapping"]], ["PLA"] * 3)
        view["slots"][-1]["remaining_g"] = 1
        self.assertIsNone(materials.suggestions(item["paints"], view["slots"])[-1])
        for key, new in (("nozzle_diameter", "0.6"), ("build_plate_type", "low_temperature_plate")):
            conflict = files.preparation(profile, {**values, key: Reading(new)}, item)
            self.assertEqual(conflict["reason"], "hardware")
        for material in ("PLA-CF", "PLA Wood", "PLA+ unknown", "PETG", "ABS"):
            self.assertEqual(materials.match("PLA", material), "blocked")
        self.assertEqual(materials.match("PLA", "PLA +"), "variant")

    def test_profile_wire_format_and_bounds(self):
        from custom_components.anyprinthub import materials
        data = {"colors": [[0, 0, 0, 0]], "icon": 0, "brand": "generic", "material": "PETG"}
        glow = dict(material="PLA Glow", brand="anycubic", icon=3,
                    colors=[[255, 255, 255, 255], [20, 240, 40, 255]])
        self.assertEqual(materials.selection(0, 1, glow)["multi_color_box"][0]["slots"][0]["icon_type"], 3)
        with self.assertRaises(ValueError):
            materials.selection(0, 1, dict(glow, colors=glow["colors"] * 2))
        order = materials.selection(-1, 4, data)["multi_color_box"][0]
        self.assertEqual(order["id"], -1)
        self.assertEqual(order["slots"][0]["index"], 3)
        self.assertEqual(order["slots"][0]["material_name"], "Generic")
        for wrong in ({"icon": True}, {"icon": 1}, {"colors": [[False, 1, 1, 255]]}, {"colors": [[1, 2, 3, 0]]},
                      {"colors": [[0, 0, 256, 255]]}, {"brand": "unknown"}, {"material": "PLA"}, {"extra": True}):
            with self.assertRaises(ValueError):
                materials.selection(-1, 4, {**data, **wrong})
        for box, slot in ((True, 1), (-2, 1), (0, 0), (0, 5)):
            with self.assertRaises(ValueError):
                materials.selection(box, slot, data)

    def test_file_kobra_x_mapping_start_options_and_model_conflict(self):
        from custom_components.anyprinthub import files, spools
        from custom_components.anyprinthub.capabilities import Profile
        from custom_components.anyprinthub.models import Model
        profile = Profile(Model("20030", "Kobra X", "fdm"), frozenset({36, 37, 38, 39}))
        raw = {"id": 4, "gcode_id": 7, "old_filename": "Gear.gcode", "printer_names": ["Kobra X 0.4 nozzle"],
               "slice_param": {"paint_infos": [{"paint_index": 3, "material_type": "PLA", "filament_used": 5.3},
                                               {"paint_index": 1, "material_type": "PLA"}]}}
        item = files.cloud_item(raw, 1, profile.model)
        self.assertEqual(files.cloud_item(dict(raw, machine_type=20023), 1, profile.model)["reason"], "model")
        values = {"spool:x": True, **{f"spool:-1:{i}": spools.Slot(5, "PLA", (20, 40, 60), None) for i in range(4)}}
        for ace, expected in ((False, [0, 3]), (True, [-4, 0])):
            if ace:
                values["spool:0:0"] = spools.Slot(5, "PLA", (45, 50, 55), None)
            view = files.preparation(profile, values, item)
            self.assertEqual(len(view["options"]), 5)
            for slots in ([1], [1, True], [1, 8]):
                with self.assertRaises(ValueError):
                    files.start_order("1", "cloud", "/", item, view, slots, {})
            for source, code in files.SOURCES.items():
                order = files.start_order("1", source, "/folder", item, view, [1, 4], {"auto_leveling": True})
                self.assertEqual(order["data"]["filetype"], code)
                if code:
                    self.assertEqual(order["data"]["filepath"], "/folder")
                mapping = order["ams_info"]["ams_box_mapping"]
                self.assertEqual([m["ams_index"] for m in mapping], expected)
                self.assertEqual([m["paint_index"] for m in mapping], [1, 3])
                self.assertEqual(order["data"]["task_settings"], {"auto_leveling": 1, "ai_detect": 0, "camera_timelapse": 0})

    async def test_history_pages_are_read_only_and_bounded(self):
        self.api.token = "session"
        self.http.request.return_value = response({"code": 1, "data": []})
        for bad in (0, 1000001, True, "2"):
            with self.assertRaises(ValueError):
                await self.api.project_page(bad)
        self.http.request.assert_not_called()
        self.assertEqual(await self.api.project_page(2), [])
        call = self.http.request.call_args
        self.assertEqual(call.args[0], "GET")
        self.assertEqual(call.kwargs["params"], {"page": "2", "limit": "50"})

    def test_history_privacy_dates_units_and_malformed_rows(self):
        from custom_components.anyprinthub.history import history_page

        record = {"printer_id": 5, "id": 9, "gcode_name": "demo/cube.gcode", "print_status": 2,
                  "print_time": 120, "material": 12, "slice_param": '{"paint_infos":[{"filament_used":4.5}]}',
                  "start_time": 1700000000, "end_time": 1700000120, "key": "excluded"}
        rows = [None, record, record, dict(record, id=1, printer_id=1), dict(record, id=3, print_status=1),
                dict(record, id=2, print_status=3, end_time=1700000150000, gcode_name="https://example.invalid",
                     material="invalid", slice_param="{}", print_time=None)]
        jobs = history_page(rows, "5", "20029")
        self.assertEqual(len(jobs), 2)
        self.assertEqual(jobs[0]["minutes"], 2.5)
        self.assertEqual(jobs[0]["result"], "cancelled")
        self.assertNotIn("name", jobs[0])
        self.assertNotIn("amount", jobs[0])
        self.assertNotIn("excluded", str(jobs))
        self.assertEqual(jobs[1]["name"], "cube.gcode")
        self.assertEqual(jobs[1]["minutes"], 2)
        self.assertEqual(jobs[1]["amount"], 4.5)
        self.assertTrue(jobs[1]["estimated"])
        self.assertEqual(history_page([record], "5", "20030")[0]["minutes"], 120)

    async def test_resin_cloud_fields_are_allowlisted(self):
        self.api.token = "session"
        row = {"id": 8, "printer_id": 5, "print_status": 1,
               "settings": {"model_hight": 20, "anti_count": 4,
                            "settings": {"bottom_layers": 0, "on_time": 2.5, "private": "excluded"}}}
        self.http.request.side_effect = [
            response({"code": 1, "data": [row]}), response({"code": 1, "data": {"id": 8, "z_thick": 0.05}}),
        ]
        data = (await self.api.projects({"5"}, details_for={"5"}))["5"]
        self.assertNotIn("excluded", str(data))
        readings_ = job_readings(data, "")
        self.assertEqual(readings_["job_bottom_layers"].value, "0.0")
        self.assertEqual(readings_["job_z_thick"].value, "0.05")
        self.assertEqual(readings_["job_on_time"].unit, "s")
        self.assertTrue(all(call.args[0] == "GET" for call in self.http.request.call_args_list))

    async def test_filtered_project_details_and_mismatched_response(self):
        self.api.token = "session"
        row = {"id": 8, "printer_id": 5, "gcode_name": "demo/cube.gcode", "print_status": 1,
               "settings": '{"curr_layer":0,"total_layers":18,"private":"excluded"}', "user_id": 123}
        extra = {"id": 8, "print_speed_pct": 135, "fan_speed_pct": 0, "private": "excluded"}
        self.http.request.side_effect = [
            response({"code": 1, "data": [row]}), response({"code": 1, "data": extra}),
            response({"code": 1, "data": [row]}), response({"code": 1, "data": dict(extra, id=7)}),
        ]
        data = (await self.api.projects({"5"}, details_for={"5"}))["5"]
        self.assertNotIn("excluded", str(data))
        self.assertNotIn("user_id", data)
        values = job_readings(data, "20030")
        self.assertEqual(values["job_name"].value, "cube.gcode")
        self.assertEqual(values["job_current_layer"].value, "0.0")
        self.assertEqual(values["job_total_layers"].value, "18.0")
        self.assertEqual(values["print_speed_pct"].value, "135.0")
        self.assertEqual(values["fan_speed_pct"].value, "0.0")
        self.assertNotIn("fan_speed_pct", (await self.api.projects({"5"}, details_for={"5"}))["5"])
        self.assertTrue(all(call.args[0] == "GET" for call in self.http.request.call_args_list))

    async def test_project_selection_hardware_and_guarded_order(self):
        self.api.token = "session"
        self.http.request.side_effect = [
            response({"code": 1, "data": [{"printer_id": 5, "id": 9, "filename": "private"}, {"printer_id": 6, "id": 8},
                                           {"printer_id": 5, "id": 7}]}),
            response({"code": 1, "data": {"hotbed_settings": {"value": {"material": 3}},
                                            "other": {"value": "private"}}}),
            response({"code": 1, "data": {"msgid": "ok"}}),
            response({"code": 1, "data": None}),
        ]
        self.assertEqual(await self.api.projects({"5"}), {"5": {"printer_id": 5, "id": 9}})
        self.assertEqual(await self.api.hardware("5"), {"hotbed_settings": {"material": 3}})
        for action, pid, job in [("start", "5", "9"), ("pause_print", "-1", "9"), ("pause_print", "5", "")]:
            with self.assertRaises(ValueError):
                await self.api.control(action, pid, job)
        await self.api.control("pause_print", "5", "9")
        call = self.http.request.call_args
        self.assertEqual(call.args[0], "POST")
        self.assertTrue(call.args[1].endswith("/work/operation/sendOrder"))
        self.assertFalse(call.kwargs["allow_redirects"])
        self.assertEqual(call.kwargs["json"], {"order_id": 2, "printer_id": 5, "project_id": 9,
                                               "data": None, "ams_info": None, "settings": None})
        with self.assertRaises(CloudError):
            await self.api.control("cancel_print", "5", "9")
        self.assertEqual(self.http.request.call_count, 4)

    async def test_profile_order_keeps_rack_address(self):
        from custom_components.anyprinthub import materials
        self.api.token = "session"
        self.http.request.side_effect = [response({"code": 1})]
        data = materials.selection(-1, 3, {"colors": [[0, 0, 0, 255]], "brand": "anycubic", "icon": 0, "material": "PLA"})
        await self.api.set_slot_profile("5", data)
        self.http.request.assert_called_once()
        self.assertEqual(self.http.request.call_args.kwargs["json"],
                         {"printer_id": 5, "order_id": 1211, "data": data})

    async def test_ace_wire_requests_are_explicit_and_never_replayed(self):
        self.api.token = "session"
        self.http.request.side_effect = [response({"code": 1, "data": {"msgid": "ok"}}) for _ in range(7)]
        color = [15, 105, 255]
        for action, args, order, fields in [
            ("dry", {"temperature": 50, "minutes": 180}, 1207,
             {"drying_status": {"duration": 180, "target_temp": 50, "remain_time": None, "status": 1}}),
            ("stop", {}, 1207, {"drying_status": {"duration": 0, "target_temp": 40, "remain_time": None, "status": 0}}),
            ("edit", {"material": "PETG", "color": color, "slot": 4}, 1211,
             {"slots": [{"color": color, "type": "PETG", "index": 3}]}),
            ("feed", {"slot": 2}, 1208, {"feed_status": {"slot_index": 1, "type": 1}}),
            ("finish", {"slot": 2}, 1208, {"feed_status": {"slot_index": 1, "type": 3}}),
            ("retract", {"slot": 2}, 1208, {"feed_status": {"slot_index": -1, "type": 2}}),
            ("refill", {"enabled": False}, 1212, {"auto_feed": 0}),
        ]:
            await self.api.ace_control("5", action, 1, args)
            self.assertEqual(self.http.request.call_args.kwargs["json"], {
                "printer_id": 5, "project_id": 0, "order_id": order,
                "data": {"multi_color_box": [{"id": 1, **fields}]}})
        for action, box, args in [
            ("dry", 0, {"temperature": 56, "minutes": 180}), ("dry", 0, {"temperature": 40, "minutes": 721}),
            ("stop", -1, {}), ("stop", True, {}), ("stop", 0, {"id": 1}), ("feed", 0, {"slot": True}),
            ("edit", 0, {"material": "PETG", "color": [0, 0, 256], "slot": 1}),
            ("edit", 1, {"material": "unknown", "color": color, "slot": 2}),
            ("refill", 0, {"enabled": 1}), ("custom", 1, {}),
        ]:
            with self.assertRaises(ValueError):
                await self.api.ace_control("5", action, box, args)
        self.http.request.side_effect = [response({"code": 1, "data": {}})]
        with self.assertRaises(CloudError):
            await self.api.ace_control("5", "stop", 0, {})
        self.api.profile = "web"
        with self.assertRaises(CloudError):
            await self.api.ace_control("5", "stop", 0, {})
        self.assertEqual(self.http.request.call_count, 8)

    async def test_preference_and_queue_transport(self):
        from custom_components.anyprinthub import controls
        self.api.token = "session"
        self.http.request.side_effect = [
            response({"code": 1, "data": {"list": [{"name": "item", "progress": 0, "private": "ignored"}]}}),
            response({"code": 1}), response({"code": 1})]
        self.assertEqual(controls.queue_view(await self.api.queue("5"), "5"),
                         {"items": [{"name": "item", "progress": 0}], "more": False})
        await self.api.preference("5", 1242)
        await self.api.preference("5", *controls.command("flush", {"flush": 0}, "flush", 600))
        queue, query, send = self.http.request.call_args_list
        self.assertEqual(queue.args[0], "GET")
        self.assertTrue(queue.args[1].endswith("/farm/device/bulkProjectList"))
        self.assertEqual(queue.kwargs["params"], {"printer_id": "5"})
        self.assertEqual(query.kwargs["json"], {"order_id": 1242, "printer_id": 5})
        self.assertEqual(send.kwargs["json"], {"order_id": 1254, "printer_id": 5, "data": {"flush_volume": 600}})
        with self.assertRaises(ValueError):
            controls.queue_view({"list": [{"printer_id": 6}]}, "5")
        for bad in (-10, True, 21, 0, 610, "30", 10.0):
            with self.assertRaises(ValueError):
                controls.command("flush", {"flush": 0}, "flush", bad)
        with self.assertRaises(ValueError):
            controls.command("assist", {"refill": True}, "refill", False)
        data = {"status": 3, "sensitivity_level": [0, 2, 0], "notice_type": [0, 2, 0]}
        values, safe = controls.ai_view(data)
        self.assertTrue(safe)
        self.assertFalse(values["pause"])
        self.assertEqual(controls.command("ai", values, "foreign_level", 1),
                         (1243, {"ai_settings": {**data, "sensitivity_level": [1, 2, 0], "type": 2, "count": 60}}))
        for future in ({"status": 7}, {"status": 11}, {"future": True}, {"sensitivity_level": [3]},
                       {"notice_type": [0, 2, 1]}, {"notice_type": None}):
            state, safe = controls.ai_view({**data, **future})
            self.assertTrue(state["spaghetti"])
            self.assertFalse(safe)

    def test_forecast_does_not_mix_jobs_or_project_units(self):
        from custom_components.anyprinthub import controls
        job = {"id": 8, "taskid": 9, "print_status": 1, "progress": 25, "print_time": 10}
        project = {"id": 7, "estimate_seconds": 3600, "flush_volume": 0}
        controls.supplement(job, {"_project": project})
        self.assertNotIn("flush_volume", job)
        self.assertEqual(job_readings(job, "")["job_eta_source"].value, "progress")
        controls.supplement(job, {"_project": dict(project, id=9)})
        for remain, source, result in [(None, "slicer", 50), (25, "reported", 25), (3000, "converted", 50)]:
            view = job_readings(dict(job, remain_time=remain), "")
            self.assertEqual(view["job_eta_source"].value, source)
            self.assertEqual(float(view["job_time_remaining"].value), result)
        for inactive in ({"pause": 1}, {"print_status": 2}, {"progress": 100}):
            self.assertNotIn("job_eta", job_readings({**job, **inactive}, ""))

    async def test_printer_assistant_wire_and_selected_objects(self):
        self.api.token = "session"
        self.http.request.side_effect = [
            response({"code": 1, "data": {"printer_id": 5, "assistant_settings":
                                         {"value": [{"option": 4, "value": 1}]}}}),
            response({"code": 1, "data": {"objects_skip_parts": ["a", "b"]}}),
            response({"code": 1}), response({"code": 1})]
        self.assertEqual(await self.api.assistant_flags("5"), {"jam": True})
        self.assertEqual((await self.api.parts("5", "7"))["objects_skip_parts"], ["a", "b"])
        await self.api.skipped("5", "7")
        await self.api.skip("5", ["b"])
        self.assertEqual([c.kwargs["json"] for c in self.http.request.call_args_list], [
            {"printer_id": 5, "properties": ["assistant_settings"]},
            {"printer_id": 5, "taskid": "7"},
            {"printer_id": 5, "order_id": 1236, "data": {"taskid": "7"}},
            {"printer_id": 5, "order_id": 1238, "data": {"objects_skip_parts": ["b"]}}])
        for bad in ([], [1, "1"], ["x\n"], ["../name"], [True], [{}]):
            with self.assertRaises(ValueError):
                await self.api.skip("5", bad)
        self.assertEqual(self.http.request.call_count, 4)

    def test_device_firmware_and_assist_are_bounded(self):
        from custom_components.anyprinthub import guide
        data = {"version": {"firmware_version": "1.0", "target_version": "2.0", "need_update": 1},
                "multi_color_box_version": [{"box_id": 0, "firmware_version": "3.1", "need_update": 0},
                                            {"box_id": 1, "firmware_version": "bad path"}]}
        fw = guide.firmware(data)
        self.assertEqual(set(fw), {"printer", "ace0"})
        self.assertEqual(fw["printer"]["target"], "2.0")
        self.assertEqual(guide.assistant({"project": {"task_settings": {"print_result_photo": 1, "ai_detect": 0}},
                                          "assistant_settings": [{"option": 0, "value": 1}, {"option": 3, "value": 0},
                                                                 {"option": 6, "value": 0}]}),
                         {"photo": True, "ai": False, "belt": True, "break": False})
        base = {"type": "ota", "action": "update", "code": 200, "state": "updating"}
        self.assertEqual(report(dict(base, data={"box_id": 1, "current_progress": 12}), "")["wb_ota_ace1"].value,
                         "install:12")
        self.assertFalse(report(dict(base, data={"box_id": 4}), ""))
        self.assertFalse(report(dict(base, code=1), ""))
        self.assertFalse(report(dict(base, state="bad"), ""))
        self.assertFalse(report({"type": "print", "action": "tip", "code": 10401}, ""))
        self.assertEqual(report({"type": "print", "action": "tip", "code": 10101}, "")["wb_tip"].value, "10101")

    def test_phase_context_for_heat_and_loading(self):
        def read(state, **data):
            return report(dict(type="print", action="start", code=200, state=state, data=data), "20030")
        self.assertEqual(read("nozzle_heating", target_temp=210)["wb_phase_target"].value, "210.0")
        self.assertNotIn("wb_phase_target", read("hotbed_heating", target_temp=260))
        self.assertEqual(read("ace_filament_feeding", unit_no=1, channel_no=0)["wb_channel_no"].value, "0")

    async def test_firmware_wire_and_redacted_monitor(self):
        from custom_components.anyprinthub import maintenance
        self.api.token = "session"
        self.http.request.side_effect = [response({"code": 1, "data": data}) for data in (
            {"update_status": 1}, {"target_version": "1.1"}, {"target_version": "1.2"}, [], {"id": 5})]
        calls = []
        self.api.observer = lambda *args: calls.append(args)
        await self.api.install_firmware("5", "printer", "1.0", "1.1")
        req = self.http.request.call_args
        assert req.args[0] == "GET" and req.args[1].endswith("/work/printer/update_version")
        assert req.kwargs["params"] == {"id": "5", "target_version": "1.0"}
        await self.api.install_firmware("5", "ace1", "1.0", "1.1")
        req = self.http.request.call_args
        assert req.args[0] == "POST" and req.args[1].endswith("/v2/printer/update_multi_color_box_version")
        assert req.kwargs["json"] == {"id": 5, "box_id": 1}
        with self.assertRaises(CloudError):
            await self.api.install_firmware("5", "ace0", "1.0", "1.1")
        assert not calls and self.http.request.call_count == 3
        assert maintenance.newer("1.9", "1.10") and not maintenance.newer("1.10", "1.9")
        assert not maintenance.newer("2.0", "2.0-beta")
        await self.api.printers()
        await self.api.info("5")
        assert [x[:3] for x in calls] == [(None, "printers", "ok"), ("5", "detail", "ok")]

    async def test_workbench_status_orders_only_and_cloud_routes(self):
        from custom_components.anyprinthub import workbench as wb
        self.api.token = "session"
        self.http.request.side_effect = [response({"code": 1}) for _ in range(len(wb.QUERIES) + 1)] + [
            response({"code": 1, "data": {}}) for _ in range(4)]
        for key, order in (("temperatures", 1222), ("fans", 1241), ("accessories", 1231),
                           ("extruder", 1262), ("calibration", 1260), ("external", 1230), ("material", 1206)):
            await self.api.query_status("5", key)
            expected = {"order_id": order, "printer_id": 5}
            if key == "calibration":
                expected["data"] = {}
            self.assertEqual(self.http.request.call_args.kwargs["json"], expected)
        for key in ("calibration_start", "light_control", 1259):
            with self.assertRaises(CloudError):
                await self.api.query_status("5", key)
        await self.api.overview("5", {})
        await self.api.profile_choices("5")
        await self.api.task_detail({"id": 7, "taskid": 9, "printer_id": "5"})
        await self.api.reasons("de")
        for call, path, args in zip(self.http.request.call_args_list[len(wb.QUERIES)+1:],
                                    (wb.HOME, wb.OPTIONS, wb.DETAIL, wb.REASONS),
                                    ({"printer_id": "5"}, {"print_id": "5"}, {"task_id": "9"}, None), strict=True):
            self.assertEqual(call.args[0], "GET")
            self.assertTrue(call.args[1].endswith(path))
            self.assertEqual(call.kwargs.get("params"), args)
        self.assertEqual(self.http.request.call_args.kwargs["headers"]["XX-LANGUAGE"], "DE")

    def test_scoped_workbench_projection_and_choices(self):
        from custom_components.anyprinthub import workbench as wb
        row = {"key": "fixture", "machine_type": 20030}
        printer = {"key": "fixture", "id": 3, "model_id": 20030, "temperature": {"curr_nozzle_temp": 0},
                   "name": "hidden", "features": [{"name": "calibration_support", "value": True}],
                   "statistics": {"print_count": 0}, "type_function_ids": [48]}
        home = wb.overview({"printer": printer}, "3", row)
        self.assertEqual(home["curr_nozzle_temp"], 0)
        self.assertTrue(home["part_skip"])
        self.assertNotIn("hidden", str(home))
        self.assertFalse(wb.overview({"printer": printer}, "4", row))
        self.assertFalse(wb.overview({"printer": printer}, "3", dict(row, key="other")))
        options = wb.choices({"hotbed_material": [{"value": 2}], "nozzle_material": [
            {"value": 1, "children": [{"value": "0.4"}, {"value": "0.9"}]}]})
        self.assertEqual(options, {"nozzle_selection": ["brass_04"], "build_plate_selection": ["smooth_transfer_plate"]})
        self.assertFalse(hardware.accepts("nozzle_selection", "steel_04", {"options": ["brass_04"]}))
        data = {"id": 7, "layer_count": 120, "print_params": {"fill_density": 0}, "file_name": "secret"}
        ref = {"printer_id": 3, "id": 7, "start_time": 10}
        self.assertEqual(wb.task_detail(data, ref), {"layer_count": 120, "fill_density": 0})
        for bad in (dict(data, id=8), dict(data, printer_id=1), dict(data, start_time=20)):
            self.assertFalse(wb.task_detail(bad, ref))
        reasons = wb.reason_index([{"reason": 2, "desc": "Verify sensor", "help_url": "https://wiki.anycubic.com/en/test"},
                                   {"reason": 3, "desc": "Test", "help_url": "https://wiki.anycubic.com.example.test/"},
                                   {"reason": 4, "desc": "<img>"}])
        self.assertIn("url", reasons[2])
        self.assertNotIn("url", reasons[3])
        self.assertNotIn(4, reasons)

    def test_workbench_telemetry_filters(self):
        def read(kind, data, state="done", action="getInfo"):
            return {k: v.value for k, v in report({"type": kind, "action": action, "state": state,
                                                    "data": data}, "20030").items()}
        self.assertEqual(read("peripherie", {"camera": 1, "udisk": 0}, action="query"),
                         {"peripheral_camera": "on", "peripheral_usb": "off"})
        self.assertEqual(read("video", {}, "initFailed"), {"wb_video": "initFailed"})
        self.assertFalse(read("video", {}, "unknown"))
        self.assertEqual(read("calibration", {"status": "running", "current_item": "auto_leveling",
                                             "remain_time_s": 0}),
                         {"wb_calibration": "running", "wb_step": "auto_leveling", "wb_remaining": "0"})
        self.assertEqual(read("extrudeControl", {"current_status": 2, "channel_index": 0, "has_filaments": False}),
                         {"wb_extruder": "extruding", "wb_channel": "0", "wb_filament": "off"})
        self.assertFalse(read("extrudeControl", {"index": -3, "current_status": 12}))
        self.assertFalse(read("calibration", {"status": "running"}, "failed"))

    async def test_slicer_light_query_and_typed_list(self):
        self.api.token = "session"
        self.http.request.side_effect = [response({"code": 1, "data": {"msgid": "test"}})]
        await self.api.query_lights("5")
        self.assertEqual(self.http.request.call_args.kwargs["json"], {"order_id": 1232, "printer_id": 5})
        self.api.profile = "web"
        with self.assertRaises(CloudError):
            await self.api.query_lights("5")
        self.http.request.assert_called_once()
        packet = {"type": "light", "action": "query", "code": 200}
        rows = [{"type": "3", "status": 0}, {"type": 1, "status": "1"}, {"type": 2, "status": "off"}]
        parsed = report(dict(packet, data={"lights": rows}), "20030")
        self.assertEqual({k: v.value for k, v in parsed.items()},
                         {"light_list": "complete", "light_1": "on", "light_2": "off", "light_3": "off"})
        for malformed in (True, [None], [rows[0], rows[0]], [{"type": True, "status": 1}],
                          [{"type": 3, "status": "bad"}], [{"type": 4, "status": 1}]):
            self.assertFalse(report(dict(packet, data={"lights": malformed}), "20030"))
        self.assertFalse(report(dict(packet, state="failed", data={"lights": rows}), "20030"))
        self.assertEqual(set(report(dict(packet, data={"lights": None}), "20030")), {"light_list"})

    async def test_hardware_wire_formats_and_project_bounds(self):
        self.api.token = "session"
        self.http.request.side_effect = [
            response({"code": 1}), response({"code": 1, "data": None}),
            *[response({"code": 1, "data": {"msgid": "ok"}}) for _ in range(8)],
            response({"code": 0}),
        ]
        for action, option, fields in [
            ("nozzle_selection", "brass_025", {"hardware_settings": {"diameter": "0.25", "material": 1}}),
            ("build_plate_selection", "textured_pei_plate", {"hotbed_settings": {"material": 1}}),
        ]:
            await self.api.adjust("5", action, option, count=4)
            self.assertEqual(self.http.request.call_args.kwargs["json"],
                             {"printer_id": 5, "order_id": 1253, "data": {"head_channel_count": 4, **fields}})
        for action, kind, value in (("camera_light", 3, True), ("box_light", 2, False)):
            await self.api.adjust("5", action, value, light=kind)
            self.assertEqual(self.http.request.call_args.kwargs["json"], {
                "printer_id": 5, "order_id": 1233, "project_id": 0,
                "data": {"type": kind, "status": int(value), "brightness": int(value)*100}})
        for key, value in zip(hardware.TUNING, (210, 60, 30, 50, 2, 4), strict=True):
            await self.api.adjust("5", key, value, project="7")
            self.assertEqual(self.http.request.call_args.kwargs["json"], {
                "printer_id": 5, "order_id": 6, "project_id": 7, "data": {"settings": {key: value}}})
        for action, value, context in [
            ("nozzle_selection", "steel_025", {"count": 4}), ("build_plate_selection", "x", {"count": 4}),
            ("nozzle_selection", "steel_04", {"count": True}), ("camera_light", True, {"light": 2}),
            ("camera_light", True, {"light": 1}), ("printhead_light", True, {"light": 3}),
            ("box_light", 1, {"light": 2}), ("fan_speed_pct", 101, {"project": "9"}),
            ("target_nozzle_temp", 999, {"project": "9"}), ("print_speed_mode", 1, {"project": "0"}),
        ]:
            with self.assertRaises(ValueError):
                await self.api.adjust("5", action, value, **context)
        with self.assertRaises(CloudError):
            await self.api.adjust("5", "camera_light", False, light=3)
        self.assertEqual(self.http.request.call_count, 11)
        self.api.profile = "web"
        with self.assertRaises(CloudError):
            await self.api.adjust("5", "camera_light", True, light=1)

    async def test_temperature_limits_belong_to_one_project(self):
        self.api.token = "session"
        row = {"printer_id": 5, "id": 8, "print_status": 1, "pause": 0}
        details = dict(row, temp={"target_nozzle_temp": 200, "limit": {"nozzle_temp_limit": [160, 260],
                                                                       "ignored": "excluded"}})
        self.http.request.side_effect = [
            response({"code": 1, "data": [row]}), response({"code": 1, "data": details}),
            response({"code": 1, "data": [row]}), response({"code": 1, "data": dict(details, printer_id=9)}),
        ]
        job = (await self.api.projects({"5"}, details_for={"5"}))["5"]
        self.assertNotIn("excluded", str(job))
        values = job_readings(job, "20030")
        self.assertEqual(hardware.tuning(job, values), {"target_nozzle_temp": {"min": 160, "max": 260, "current": 200}})
        for limit in ([1], [True, 270], [250, 220], [150, 999], [210, 250], None):
            job["temp"]["limit"]["nozzle_temp_limit"] = limit
            self.assertFalse(hardware.tuning(job, values))
        self.assertNotIn("temp", (await self.api.projects({"5"}, details_for={"5"}))["5"])

    def test_hardware_feedback_and_exact_profiles(self):
        for option, (metal, size) in hardware.NOZZLES.items():
            self.assertEqual(hardware.nozzle(metal, size), option)
        for option, code in hardware.PLATE_CODES.items():
            self.assertEqual(hardware.profile_value("build_plate_selection", {"hotbed_settings": {"material": code}}), option)
        msg = {"type": "light", "action": "control", "state": "done", "data": {"status": 0, "type": 2}}
        self.assertEqual(report(msg, "20029")["light_2"].value, "off")
        self.assertFalse(report(dict(msg, state="failed"), "20029"))
        self.assertFalse(report(dict(msg, data={"type": 2, "status": 1, "ret_code": -1}), "20029"))
        self.assertEqual(report(dict(msg, action="query", data={"light": "on"}), "20030")["light_3"].value, "on")
        msg = {"type": "properties", "action": "write", "state": "failed", "data": {"hotbed_settings": {"material": 3}}}
        self.assertFalse(report(msg, "20030"))
        self.assertEqual(report(dict(msg, state="done"), "20030")["build_plate_type"].value, "low_temperature_plate")
        self.assertFalse(report(dict(msg, state="done"), "20023"))

    async def test_login_profile_printers(self):
        self.http.request.side_effect = [
            response({"code": 1, "data": {"token": "synthetic"}}),
            response({"code": 1, "data": {"id": 7, "user_email": "fixture"}}),
            response({"code": 1, "data": [{"id": 1}, {"id": 2, "delete": 1}]}),
            response({"code": 1, "data": {"id": 1}}),
        ]
        await self.api.login("unused")
        await self.api.identify("7")
        self.assertEqual(list(await self.api.printers()), ["1"])
        self.assertEqual(await self.api.info("1"), {"id": 1})
        first, *calls = self.http.request.call_args_list
        self.assertEqual(first.args[0], "POST")
        self.assertEqual(first.kwargs["json"]["device_type"], "pc")
        self.assertEqual(first.kwargs["headers"]["Xx-Device-Type"], "pcf")
        self.assertIn("AnyPrintHub/", first.kwargs["headers"]["User-Agent"])
        self.assertNotIn("Origin", first.kwargs["headers"])
        self.assertNotIn("XX-Token", first.kwargs["headers"])
        for call in calls:
            self.assertEqual(call.args[0], "GET")
            self.assertTrue(call.args[1].startswith("https://cloud-universe.anycubic.com/"))
            self.assertFalse(call.kwargs["allow_redirects"])
            self.assertEqual(call.kwargs["headers"]["XX-Token"], "synthetic")
            self.assertIn("Xx-Signature", call.kwargs["headers"])
            self.assertNotIn("dummy-value", str(call.kwargs))
        self.assertNotIn("synthetic", repr(self.api))

    async def test_unauthorized_then_fresh_token(self):
        self.http.request.side_effect = [
            response({"code": 0, "data": {"private": "do-not-log"}}),
            response({"code": 1, "data": {"token": "new"}}),
            response({"code": 1, "data": {"id": 8}}),
        ]
        with self.assertRaisesRegex(CloudError, "invalid_auth"):
            await self.api.login("bad")
        await self.api.login("replacement")
        self.assertEqual(self.api.token, "new")
        with self.assertRaisesRegex(CloudError, "wrong_account"):
            await self.api.identify("7")

    async def test_cooldown_does_not_repeat_request(self):
        self.http.request.return_value = response({}, 429, "120")
        with patch("time.monotonic", return_value=99):
            for _ in range(2):
                with self.assertRaisesRegex(CloudError, "rate_limited"):
                    await self.api.login("sample")
            self.assertEqual(self.api.retry_at, 219)
        self.http.request.assert_called_once()

    async def test_invalid_reply_is_not_a_credential_error(self):
        self.http.request.side_effect = [
            response([], 503), response({"code": True}), response({"code": 1, "data": {"id": 2}}),
            aiohttp.ClientError("private response"),
        ]
        self.api.token = "session"
        for _ in range(4):
            with self.assertRaisesRegex(CloudError, "^cannot_connect$"):
                await self.api.info("1")

    async def test_throttle_in_success_body_and_unavailable_response(self):
        for reply in (
            response({"code": 0, "msg": "Requests are too frequent. private"}),
            response({"code": "429"}), response({}, 503, "120"),
        ):
            self.http.request.reset_mock()
            self.http.request.return_value = reply
            api = Cloud(self.http, self.api.application, token="previous")
            for _ in range(2):
                with self.assertRaisesRegex(CloudError, "^rate_limited$") as caught:
                    await api.login("replacement")
                self.assertEqual(api.retry_at, caught.exception.retry_at)
            self.assertEqual(api.token, "previous")
            self.http.request.assert_called_once()

    async def test_upload_index_wait_is_read_only_and_bounded(self):
        from unittest.mock import AsyncMock
        item = dict(name="part.gcode", size=22, paints=[dict(index=0, material="PLA", color=None)])
        file = dict(id=11, gcode_id=12)
        project = dict(file_id=11, gcode_id=12, paint_infos=[dict(paint_index=0, material_type="PLA")])
        with patch("asyncio.sleep", new_callable=AsyncMock), patch.object(Cloud, "file_order") as order, \
                patch.object(Cloud, "upload") as upload, patch.object(Cloud, "file_page") as page, \
                patch.object(Cloud, "_request") as get:
            page.side_effect = [[], [{"id":11}], [{"id":14}, file], [file], [file]]
            get.side_effect = [{}, dict(project, paint_infos=[]), project]
            await self.api.wait_for_project(11, item, None, lambda: True)
            self.assertEqual(page.await_count, 5)
            page.side_effect = None
            page.return_value = [file]
            for bad in (dict(project, file_id=14), dict(project, gcode_id=14),
                        dict(project, paint_infos=[dict(paint_index=0, material_type="ABS")])):
                get.side_effect = [bad]
                with self.assertRaisesRegex(CloudError, "indexing"):
                    await self.api.wait_for_project(11, item, None, lambda: True)
            page.return_value = []
            page.reset_mock()
            with self.assertRaisesRegex(CloudError, "indexing"):
                await self.api.wait_for_project(11, item, None, lambda: True)
            self.assertEqual(page.await_count, 6)
            with self.assertRaisesRegex(CloudError, "indexing"):
                await self.api.wait_for_project(11, item, None, lambda: False)
            self.assertEqual(page.await_count, 6)
            order.assert_not_called()
            upload.assert_not_called()

    async def test_retry_after_date_and_malformed_delay(self):
        for header, delay in (("Thu, 01 Jan 1970 00:04:00 GMT", 140), ("oops", 300), ("0", 30)):
            reply = response({}, 429)
            reply.headers = {"Retry-After": header}
            self.http.request.return_value = reply
            api = Cloud(self.http, self.api.application)
            with patch("time.monotonic", return_value=99), patch("time.time", return_value=100):
                with self.assertRaisesRegex(CloudError, "rate_limited"):
                    await api.login("sample")
                self.assertEqual(api.retry_at, 99 + delay)

    async def test_malformed_exchange_is_not_a_credential_rejection(self):
        for body in ({"code": 0, "msg": "Request error"}, {"code": 1, "data": {}}, {"code": False}, {"code": 1}):
            self.http.request.return_value = response(body)
            with self.assertRaisesRegex(CloudError, "cannot_connect"):
                await self.api.login("fixture")

    async def test_missing_profile_does_not_invalidate_session(self):
        self.api.token = "session"
        self.http.request.side_effect = [response({"code": 1}), response({"code": 1, "data": None})]
        with self.assertRaisesRegex(CloudError, "cannot_connect"):
            await self.api.identify()
        with self.assertRaisesRegex(CloudError, "invalid_auth"):
            await self.api.identify()

    @patch.dict(os.environ, {}, clear=True)
    def test_application_data_is_external(self):
        with TemporaryDirectory() as work:
            folder = Path(work)
            with self.assertRaisesRegex(CloudError, "application_missing"):
                Application.load(folder)
            (folder / "application.json").write_text(json.dumps({
                "app_id": "test", "app_secret": "local-test-value"
            }))
            self.assertNotIn("local-test-value", repr(Application.load(folder)))
            os.environ["ANYPRINTHUB_APP_ID"] = "other"
            with self.assertRaisesRegex(CloudError, "application_missing"):
                Application.load(folder)
            os.environ["ANYPRINTHUB_APP_SECRET"] = "fixture-secret"
            self.assertEqual(Application.load(folder), Application("other", "fixture-secret"))
            os.environ["ANYPRINTHUB_CLIENT_ID"] = "test-client"
            self.assertEqual(Application.load(folder).client_id, "test-client")
            self.assertNotIn("fixture-secret", repr(Application.load(folder)))


class BrokerTests(unittest.TestCase):
    def setUp(self):
        self.emit = Mock()
        self.broker = Broker({"1": {"machine_type": 20030, "key": "fixture"}},
                             "test", "unused", b"no-ca", self.emit)

    def test_unknown_ca_does_not_create_client(self):
        with patch("paho.mqtt.client.Client") as create:
            with self.assertRaises(ValueError):
                make_client("fixture", "test", b"bad")
            create.assert_not_called()

    def test_hash_and_wildcard_key_rejected(self):
        self.assertFalse(routes({"1": {"machine_type": 1, "key": "#"}}))
        self.assertFalse(routes({"1": {"model": "Anycubic Kobra X", "codec": "20030", "key": "fixture"}}))
        self.assertEqual(routes({"1": {"machine_type": "29999", "codec": "20030", "key": "fixture"}}),
                         {("29999", "fixture"): "1"})
        self.assertFalse(routes({"1": {"machine_type": 1, "key": "a/+"}}))

    def test_passive_work_reports_and_safe_message_categories(self):
        broker = self.broker
        generation = broker.session.begin()
        broker.session.connected(generation, accepted=True, subscriptions={1})
        broker.session.acknowledged(generation, 1, accepted=True)
        client = Mock()

        def receive(payload, prefix="printer/app", retain=False):
            self.emit.reset_mock()
            message = SimpleNamespace(
                topic=f"anycubic/anycubicCloud/v1/{prefix}/20030/fixture/report", retain=retain,
                payload=payload if isinstance(payload, bytes) else json.dumps(payload).encode(),
            )
            broker.message(client, None, message)
            self.emit.assert_called_once()
            return self.emit.call_args.args

        lamp = {"type": "light", "action": "query", "state": "done", "data": {"lights": [{"type": 3, "status": 1}]}}
        self.assertEqual(receive(lamp, retain=True)[0], "message")
        self.assertEqual(receive(lamp)[0], "report")
        ai = {"type": "aiSettings", "action": "query", "code": 200, "data": {"ai_settings": {"status": 7}}}
        self.assertEqual(receive(ai)[:3], ("ai", "1", {"status": 7}))
        for payload, retained in ((ai, True), (dict(ai, action="set"), False), (dict(ai, code=500), False)):
            self.emit.reset_mock()
            broker.message(client, None, SimpleNamespace(
                topic="anycubic/anycubicCloud/v1/printer/app/20030/fixture/report",
                retain=retained, payload=json.dumps(payload).encode()))
            self.emit.assert_not_called()
        for state, prefix in (("free", "printer/app"), ("busy", "printer/public")):
            packet = {"type": "status", "action": "workReport", "state": state, "code": 200, "data": None}
            event, pid, values, kind = receive(packet, prefix)
            self.assertEqual((event, pid, kind), ("report", "1", "status/workReport"))
            self.assertEqual(set(values), {"work_state"})
            self.assertEqual(values["work_state"].value, state)
            self.assertEqual(receive({**packet, "code": 500})[0], "message")
        for payload, kind in [
            ({**packet, "state": "private"}, "status/workReport"),
            ({"type": "private", "action": "private"}, "other"),
            ({"msgid": "private"}, "ack"), ({"type": "light"}, "light"),
            (b"not-json", "invalid"), ([], "invalid"), (b"x" * 262145, "oversize"),
        ]:
            self.assertEqual(receive(payload), ("message", "1", None, kind))
        client.publish.assert_not_called()

    def test_only_selected_topics_after_all_acknowledgements(self):
        b = self.broker
        client = Mock()
        client.subscribe.return_value = 0, 5
        ok = SimpleNamespace(is_failure=False)
        msg = SimpleNamespace(
            topic="anycubic/anycubicCloud/v1/printer/app/20030/fixture/report",
            payload=b'{"action":"onlineReport","state":"online"}',
        )

        def loop(timeout):
            client.on_connect(client, None, {}, ok, None)
            client.on_message(client, None, msg)
            self.assertFalse(b.session.ready)
            client.on_subscribe(client, None, 5, [ok, ok], None)
            self.assertTrue(b.session.ready)
            client.on_message(client, None, msg)
            msg.topic = msg.topic.replace("fixture", "other")
            client.on_message(client, None, msg)
            return 7

        client.loop.side_effect = loop
        self.assertEqual(b._attempt(client), "disconnected")
        self.assertEqual([c.args[0] for c in self.emit.call_args_list],
                         ["connecting", "subscribing", "ready", "report"])
        self.assertEqual(self.emit.call_args.args[1], "1")
        client.publish.assert_not_called()

    def test_refusal_stops_retries(self):
        client = Mock()
        def loop(timeout):
            client.on_connect(client, None, {}, SimpleNamespace(is_failure=True, value=135), None)
            return 0
        client.loop.side_effect = loop
        with patch("custom_components.anyprinthub.mqtt.make_client", return_value=client):
            self.broker._run()
        self.emit.assert_called_with("refused", None, 135)
        client.connect.assert_called_once()

    def test_temporarily_unavailable_broker_retries(self):
        client = Mock()
        def unavailable(timeout):
            client.on_connect(client, None, {}, SimpleNamespace(is_failure=True, value=136), None)
            return 0
        client.loop.side_effect = unavailable
        self.assertEqual(self.broker._attempt(client), "disconnected")
        self.assertFalse(self.broker.session.ready)
        client.publish.assert_not_called()

    def test_tls_alert_is_not_a_bad_certificate_or_mqtt_login(self):
        error = ssl.SSLError("private peer details")
        error.reason = "SSLV3_ALERT_HANDSHAKE_FAILURE"
        client = Mock()
        client.connect.side_effect = error
        with patch("custom_components.anyprinthub.mqtt.make_client", return_value=client), patch.object(
            self.broker._stop, "wait", return_value=True
        ) as wait:
            self.broker._run()
        self.assertEqual(self.emit.call_args.args[0], "tls_rejected")
        self.assertNotIn("private peer details", str(self.emit.call_args_list))
        wait.assert_called_once_with(30)
        client.subscribe.assert_not_called()
        client.publish.assert_not_called()

    def test_disconnect_uses_backoff(self):
        with patch("custom_components.anyprinthub.mqtt.make_client", side_effect=OSError), patch.object(
            self.broker._stop, "wait", side_effect=[False, True]
        ) as wait:
            self.broker._run()
        self.assertEqual([c.args[0] for c in wait.call_args_list], [30, 60])
        self.assertEqual([c.args[0] for c in self.emit.call_args_list], ["disconnected"] * 2)
        first, second = self.emit.call_args_list
        self.assertGreaterEqual(second.args[2] - first.args[2], 30)

    def test_missing_ack_timeout_and_late_callbacks(self):
        client = Mock()
        client.subscribe.return_value = 0, 5
        ok = SimpleNamespace(is_failure=False)

        def loop(timeout):
            client.on_connect(client, None, {}, ok, None)
            return 0

        client.loop.side_effect = loop
        with patch("custom_components.anyprinthub.mqtt.make_client", return_value=client), patch.object(
            self.broker._stop, "wait", return_value=True
        ), patch("time.monotonic", side_effect=[10, 41, 42]):
            self.broker._run()
        self.emit.assert_called_with("timeout", None, 72)
        self.emit.reset_mock()
        client.on_connect(client, None, {}, ok, None)
        client.on_subscribe(client, None, 5, [ok, ok], None)
        self.emit.assert_not_called()
        client.subscribe.assert_called_once()
        self.assertFalse(self.broker.session.ready)


class FilamentTests(unittest.TestCase):
    @staticmethod
    def box(box_id, loaded=0):
        return {"id": box_id, "loaded_slot": loaded, "model_id": 40002,
                "slots": [{"index": i, "status": 5, "color": [i, 20, 200], "type": "PLA Silk",
                           "edit_status": 0, "consumables_percent": i * 25, "sku": "not-exported"}
                          for i in (3, 1, 0, 2)]}

    def groups(self, boxes, model="20030", **extra):
        _, attrs = project(readings(dict(device_status=1, multi_color_box=boxes, **extra), model))
        return attrs.get("filament", {})

    def test_kobra_x_no_one_or_two_aces_reordered_slots_and_boxes(self):
        rack, first, second = self.box(-1, 3), self.box(0, 0), self.box("1", 3)
        for boxes, expected in (([rack], [0, 1, 2, 3]),
                                ([first, rack], [-4, -3, -2, 0, 1, 2, 3]),
                                ([second, rack, first], [-4, -3, -2, *range(8)])):
            groups = self.groups(boxes)
            slots = [slot for group in groups.values() for slot in group["spool_info"]
                     if not slot["reserved_by_ace"]]
            self.assertEqual([s["display_slot"] for s in slots], list(range(1, len(expected) + 1)))
            self.assertEqual([s["ams_index"] for s in slots], expected)
            self.assertEqual([s["color"][0] for s in slots], [s["local_slot"] - 1 for s in slots])
            self.assertEqual(slots[3]["box_id"], -1 if len(boxes) == 1 else 0)
            self.assertNotIn("not-exported", str(groups))
            inlet = groups["material_rack_spools"]["spool_info"][3]
            self.assertIsNone(inlet["consumables_percent"])
            if len(boxes) > 1:
                self.assertTrue(inlet["reserved_by_ace"])
                self.assertFalse(inlet["fed"])
                for field in ("material_type", "display_slot", "ams_index", "color"):
                    self.assertIsNone(inlet[field])
                self.assertTrue(groups["ace_spools"]["spool_info"][0]["fed"])
            else:
                self.assertTrue(inlet["fed"])
        self.assertEqual([slots[i-1]["ams_index"] for i in (5, 5, 2)], [1, 1, -3])
        self.assertTrue(groups["secondary_ace_spools"]["spool_info"][3]["fed"])

    def test_standard_models_and_partial_inventory(self):
        for model in ("20021", "20024", "20029"):
            groups = self.groups([self.box(1), self.box(0, -1)], model)
            slots = [s for group in groups.values() for s in group["spool_info"]]
            self.assertEqual([s["slot"] for s in slots], list(range(1, 9)))
            self.assertEqual([s["ams_index"] for s in slots], list(range(8)))
            self.assertEqual(groups["ace_spools"]["loaded_slot"], -1)
            self.assertFalse(any(s["fed"] for s in slots[:4]))
        self.assertEqual(self.groups([self.box(1)])["secondary_ace_spools"]["spool_info"][0]["slot"], 8)
        self.assertEqual(self.groups([self.box(0)])["ace_spools"]["spool_info"][0]["slot"], 4)
        self.assertFalse(self.groups([self.box(0), self.box("0"), self.box(True)]))
        ambiguous = self.groups([self.box(-1), self.box(0), self.box("0")])
        self.assertTrue(ambiguous["material_rack_spools"]["spool_info"][3]["reserved_by_ace"])
        self.assertTrue(all(s["spool_loaded"] is None for s in ambiguous["ace_spools"]["spool_info"]))

    def test_rack_only_detail_preserves_printer_list_ace_but_not_removed_boxes(self):
        primary = self.box(0, 2)
        rack = self.box(-1)
        values = readings({"device_status": 1, "multi_color_box": [rack, primary]}, "20030")
        detail = readings({"multi_color_box": rack}, "20030")
        merge_cloud(values, detail)
        groups = project(values)[1]["filament"]
        self.assertTrue(groups["material_rack_spools"]["spool_info"][3]["reserved_by_ace"])
        slots = groups["ace_spools"]["spool_info"]
        self.assertEqual([s["display_slot"] for s in slots], [4, 5, 6, 7])
        self.assertEqual([s["consumables_percent"] for s in slots], [0, 25, 50, 75])
        self.assertNotIn("spool:0:0", detail)
        merge_cloud(values, readings({"multi_color_box": [rack]}, "20030"))
        self.assertEqual(set(project(values)[1]["filament"]), {"material_rack_spools"})
        self.assertEqual(project(values)[1]["filament"]["material_rack_spools"]["spool_info"][3]["ams_index"], 3)

    def test_slot_bounds_empty_unknown_and_fill_validation(self):
        box = self.box(0)
        zero = next(s for s in box["slots"] if s["index"] == 0)
        for raw, expected in ((0, 0), (100, 100), (1.5, 1.5), (True, None), ("45", None),
                              (101, None), (-1, None), (float("nan"), None)):
            zero["consumables_percent"] = raw
            self.assertEqual(self.groups(box)["ace_spools"]["spool_info"][0]["consumables_percent"], expected)
        zero.update(consumables_percent=100, edit_status=1, color=[-1, 1, 2], type="<script>")
        first = self.groups(box)["ace_spools"]["spool_info"][0]
        self.assertIsNone(first["consumables_percent"])
        self.assertIsNone(first["color"])
        self.assertIsNone(first["material_type"])
        zero.update(edit_status=0)
        box["model_id"] = 40001
        self.assertIsNone(self.groups(box)["ace_spools"]["spool_info"][0]["consumables_percent"])
        zero["status"] = 4
        box["slots"] = [zero, dict(zero, index=2), dict(zero, index=2), dict(zero, index=-1)]
        slots = self.groups(box)["ace_spools"]["spool_info"]
        self.assertEqual([s["spool_loaded"] for s in slots], [False, None, None, None])
        self.assertFalse(any(s["fed"] for s in slots))

    def test_external_holder_and_partial_mqtt(self):
        holder = {"id": 0, "type": "PLA", "color": [1, 2, 3], "current_status": 5, "loaded": 1}
        data = readings({"device_status": 1, "external_shelves": holder}, "20021")
        self.assertFalse(self.groups([], "20021", external_shelves=dict(holder, id=None)))
        self.assertNotIn("material_rack_spools", self.groups([self.box(0)], "20021", external_shelves=holder))
        msg = {"type": "extfilbox", "action": "reportInfo", "state": "success", "data": {"type": "PETG"}}
        data.update(report(msg, "20021"))
        slot = project(data)[1]["filament"]["material_rack_spools"]["spool_info"][0]
        self.assertEqual((slot["material_type"], slot["color"], slot["spool_loaded"]), ("PETG", [1, 2, 3], True))
        self.assertFalse(report(dict(msg, action="auto", state="done"), "20021"))
        self.assertFalse(report(msg, "20030"))

    def test_refill_feedback_is_scoped_to_one_explicit_box(self):
        msg = {"type": "multiColorBox", "action": "setAutoFeed", "state": "done",
               "data": {"multi_color_box": [{"id": 1, "auto_feed": 0, "loaded_slot": 3}]}}
        self.assertEqual(report(msg, "20030"), {"spool:1:auto_feed": False})
        self.assertFalse(report(dict(msg, state="failed"), "20030"))
        for bad in ({"id": -1, "auto_feed": 1}, {"auto_feed": 1}, {"id": 0, "auto_feed": 2}):
            self.assertFalse(report(dict(msg, data={"multi_color_box": [bad]}), "20030"))

    def test_mqtt_slot_reports_only_touch_reported_fields(self):
        data = readings({"device_status": 1, "multi_color_box": [self.box(0), self.box(1)]}, "20030")
        box = {"id": 1, "slots": [{"index": 2, "status": 5, "type": "ABS", "edit_status": 1}]}
        msg = {"type": "multiColorBox", "state": "success", "data": {"multi_color_box": [box]}}
        for action in ("refresh", "getInfo", "setInfo"):
            data.update(report(dict(msg, action=action), "20030"))
            self.assertFalse(report(dict(msg, action=action, state="failed"), "20030"))
        self.assertFalse(report(dict(msg, action="refresh", code=500), "20030"))
        data.update(report(dict(msg, action="autoUpdateInfo", state="done", data={"id": 1, "loaded_slot": 2}), "20030"))
        groups = project(data)[1]["filament"]
        slots = groups["secondary_ace_spools"]["spool_info"]
        self.assertEqual([s["material_type"] for s in slots], ["PLA Silk", "PLA Silk", "ABS", "PLA Silk"])
        self.assertTrue(slots[2]["fed"])
        self.assertIsNone(slots[2]["consumables_percent"])
        self.assertEqual(groups["ace_spools"]["loaded_slot"], 0)
        data.update(report(dict(msg, action="feedFilament", state="done",
                                data={"multi_color_box": [{"id": 1, "loaded_slot": -1}]}), "20030"))
        self.assertEqual(project(data)[1]["filament"]["secondary_ace_spools"]["loaded_slot"], -1)
        data.update(report({"action": "onlineReport", "state": "offline"}, "20030"))
        self.assertEqual(project(data), ("offline", {}))


class ReadingTests(unittest.TestCase):
    def test_monitor_reports_only_explicit_states_and_safe_values(self):
        settings = {"print_speed_mode": 2, "print_speed_pct": 125, "fan_speed_pct": 70,
                    "aux_fan_speed_pct": 0, "box_fan_level": 2, "curr_layer": 4}
        msg = {"type": "print", "action": "start", "state": "printing",
               "data": {"settings": settings, "filename": r"C:\folder\part.3mf", "remain_time": 30}}
        values = report(msg, "20030")
        self.assertEqual(values["job_name"].value, "part.3mf")
        self.assertEqual(values["job_current_layer"].value, "4.0")
        self.assertEqual(values["aux_fan_speed_pct"].value, "0.0")
        self.assertEqual(values["box_fan_level"].value, "2")
        self.assertIn("job_eta", values)
        for name in ("https://example.invalid/x", "a?session=test", "<img>", "a\nb"):
            self.assertNotIn("job_name", job_readings({"gcode_name": name}, "20030"))
        for key in ("fan_speed_pct", "aux_fan_speed_pct"):
            self.assertNotIn(key, readings({key: 101}, "20030"))
        self.assertNotIn("job_state", report(dict(msg, action="control", state="failed"), "20030"))
        self.assertEqual(report(dict(msg, state="failed"), "20030")["job_state"].value, "failed")
        self.assertNotIn("job_state", job_readings({"progress": 100}, "20030"))

    def test_v1_job_units_and_preparation(self):
        data = {"print_time": "2601", "remain_time": 224, "progress": 0, "print_status": 19}
        self.assertEqual(job_readings(data, "20029")["job_time_elapsed"].value, "43.35")
        self.assertEqual(job_readings(data, "20029")["job_time_remaining"].value, "224.0")
        self.assertNotIn("job_state", job_readings(data, "20029", busy=True))
        self.assertNotIn("job_state", job_readings(data, "20030"))
        self.assertEqual(job_readings(data, "20030", busy=True)["job_state"].value, "preheating")
        for model in ("20021", "20023", "20024", "20030", "unknown"):
            self.assertEqual(job_readings(data, model)["job_time_elapsed"].value, "2601.0")
        for state, expected in (("auto_leveling", "preheating"), ("nozzle_purging", "preheating"),
                                ("stoped", "cancelled"), ("finished", "finished")):
            values = report({"type": "print", "state": state, "data": data}, "20030")
            self.assertEqual(values["job_state"].value, expected)

    def test_detailed_phases_and_targets(self):
        data = {"settings": {"target_hotbed_temp": 60, "target_nozzle_temp": 210}, "progress": 0}
        for phase in PREPARATION:
            values = report({"type": "print", "state": phase, "data": data}, "20030")
            _, attrs = project({**readings({"device_status": 1}, "20030"), **values})
            self.assertEqual(attrs["job_state"], "preheating")
            self.assertEqual(attrs["job_phase"], phase)
            self.assertEqual(attrs["target_bed_temperature"], 60)
            self.assertEqual(attrs["target_nozzle_temperature"], 210)
            self.assertEqual(attrs["progress"], 0)
        for name, phase in (("resumed", "printing"), ("stoped", "cancelled"),
                            ("levelling", "leveling"), ("resuming", "resuming"),
                            ("pausing", "pausing"), ("stopping", "stopping")):
            self.assertEqual(report({"type": "print", "state": name}, "20030")["job_phase"].value, phase)
        self.assertNotIn("job_phase", report({"type": "print", "state": "unrecognized"}, "20030"))
        self.assertEqual(job_readings({"print_status": 9}, "20030")["job_phase"].value, "leveling")

    def test_kobra_x_rack_is_not_an_ace(self):
        data = readings({"device_status": 1, "multi_color_box": [
            {"id": -1, "temp": 99}, {"id": 0, "model_id": 40001, "temp": 25},
            {"id": 1, "model_id": 40002, "temp": 22, "humidity": 0},
        ]}, "20030")
        _, attrs = project(data)
        self.assertEqual(attrs["ace_temperature"], 25)
        self.assertEqual(attrs["secondary_ace_humidity"], 0)
        self.assertNotIn("ace_humidity", attrs)

    def test_partial_ace_reports_use_box_id_not_list_position(self):
        primary = {"id": 0, "temp": 21, "model_id": 40001, "humidity": 70}
        secondary = {"id": "1", "temp": 26, "model_id": "40002", "humidity": 0}
        for model in ("20021", "20030"):
            full = readings({"device_status": 1, "multi_color_box": [secondary, primary]}, model)
            for partial in (secondary, [secondary], [{"id": -1, "temp": 99}, secondary]):
                update = report({"type": "multiColorBox", "action": "getInfo", "state": "success",
                                 "data": {"multi_color_box": partial}}, model)
                self.assertEqual(set(update), {"secondary_ace_current_temperature", "secondary_ace_humidity"})
            _, attrs = project(full)
            self.assertEqual(attrs["ace_temperature"], 21)
            self.assertEqual(attrs["secondary_ace_temperature"], 26)
            self.assertEqual(attrs["secondary_ace_humidity"], 0)
            self.assertNotIn("ace_humidity", attrs)

    def test_ambiguous_boxes_do_not_replace_known_readings(self):
        for invalid in (-1, 2, 0.5, None, False, "invalid", [], {}):
            self.assertFalse(readings({"multi_color_box": {"id": invalid, "temp": 99}}, "20030"))
        boxes = [{"id": 0, "temp": 25}, {"id": "0", "temp": 99}, {"id": 1, "temp": 28}]
        self.assertEqual(set(readings({"multi_color_box": boxes}, "20021")), {"secondary_ace_current_temperature"})
        self.assertFalse(report({"data": {"multi_color_box": {"temp": 90}}}, "20030"))
        self.assertFalse(readings({"multi_color_box": [{"id": -1}, {"temp": 90}]}, "20030"))
        for invalid in (-1, 101, True, "NaN", "inf", None):
            box = {"id": 1, "model_id": 40002, "temp": 20, "humidity": invalid}
            update = report({"data": {"multi_color_box": box}}, "20030")
            self.assertEqual(set(update), {"secondary_ace_current_temperature"})

    def test_drying_cloud_status_by_box_and_unknown_fields(self):
        boxes = [
            {"id": -1, "drying_status": {"status": 1, "target_temp": 90}},
            {"id": "1", "drying_status": {"status": 0, "target_temp": 40, "remain_time": 10}},
            {"id": 0, "drying_status": {"status": "1", "target_temp": "50", "remain_time": "474",
                                       "duration": 28800, "private": "ignored"}},
        ]
        data = readings({"device_status": 1, "multi_color_box": boxes}, "20030")
        _, attrs = project(data)
        self.assertIs(attrs["dry_status_is_drying"], True)
        self.assertEqual(attrs["dry_status_remaining_time"], 474)
        self.assertEqual(attrs["dry_status_remaining_time_unit"], "min")
        self.assertEqual(attrs["dry_status_target_temperature"], 50)
        self.assertEqual(attrs["dry_status_target_temperature_unit"], "°C")
        self.assertIs(attrs["secondary_dry_status_is_drying"], False)
        self.assertEqual(attrs["secondary_dry_status_remaining_time"], 0)
        self.assertEqual(attrs["secondary_dry_status_target_temperature"], 0)
        self.assertNotIn("ignored", str(attrs))
        for raw in (None, {}, [], {"status": True}, {"status": 2}, {"status": "on"}):
            self.assertFalse(readings({"multi_color_box": {"drying_status": raw}}, "20021"))
        for value in (None, -1, True, "NaN", "inf", "unknown"):
            dry = {"status": 1, "target_temp": value, "remain_time": value}
            _, attrs = project(readings({"device_status": 1, "multi_color_box": {"drying_status": dry}}, "20021"))
            self.assertEqual(attrs, {"dry_status_is_drying": True})

    def test_drying_accepts_only_confirmed_mqtt_reports(self):
        box = {"id": 1, "drying_status": {"status": 1, "remain_time": 8, "target_temp": 50}}
        msg = {"type": "multiColorBox", "state": "success", "data": {"multi_color_box": [box]}}
        for action in ("getInfo", "autoUpdateDryStatus", "setDry"):
            data = report(dict(msg, action=action), "20029")
            self.assertEqual(set(data), {"secondary_dry_status"})
            self.assertEqual(data["secondary_dry_status"].remaining, 8)
            self.assertFalse(report(dict(msg, action=action, state="failed"), "20029"))
            self.assertFalse(report(dict(msg, action=action, code=500), "20029"))
        self.assertFalse(report(dict(msg, action="other"), "20030"))
        self.assertFalse(report(dict(msg, action="getInfo", type="print"), "20030"))
        box.pop("id")
        self.assertFalse(report(dict(msg, action="getInfo"), "20030"))

    def test_printer_list_and_details(self):
        data = readings({"device_status": 1, "print_count": 65, "parameter": {"curr_nozzle_temp": 22}}, "20030")
        data.update(readings({
            "base": {"material_used": "2700g", "print_totaltime": "130hour36min"},
            "multi_color_box": [{"temp": 21, "humidity": 34, "model_id": 40002}, {"temp": 25}],
        }, "20030"))
        status, attrs = project(data)
        self.assertEqual(status, "online")
        self.assertEqual(attrs["total_print_time"], 470160)
        self.assertEqual(attrs["total_material_used"], 2.7)
        self.assertEqual(attrs["print_count"], 65)
        self.assertEqual(attrs["ace_humidity"], 34)
        self.assertEqual(attrs["secondary_ace_temperature"], 25)
        self.assertEqual(attrs["nozzle_temperature"], 22)

    def test_no_assumed_hardware(self):
        raw = {"hotbed_settings": {"material": 1}, "hardware_settings": {"material": 2, "diameter": "0.4"},
               "multi_color_box": {"temp": 20, "model_id": 40001, "humidity": 0}}
        self.assertEqual(set(readings(raw, "20021")), {"ace_current_temperature"})
        self.assertEqual(readings(raw, "20030")["nozzle_material"].value, "hardened_steel")
        self.assertEqual(report({"code": 500, "data": raw}, "20030"), {})

    def test_offline(self):
        _, attrs = project(report({"action": "onlineReport", "state": "offline"}, "20021"))
        self.assertEqual(attrs, {})


class ArchiveTests(unittest.TestCase):
    def test_task_merge_and_failed_job_after_reopen(self):
        from custom_components.anyprinthub import archive

        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "local" / "history.sqlite3"
            scope = archive.fingerprint("sample", "device")
            task = archive.fingerprint("task", "7")
            key = archive.fingerprint("project", "8")
            end = {"result": "failed", "name": "cube", "minutes": 5}
            archive.save(path, [(scope, task, task, end, None)], {scope: 10})
            cloud = {"result": "cancelled", "amount": 4, "unit": "g", "estimated": False}
            archive.save(path, [(scope, key, task, cloud, None)], {})
            archive.save(path, [(scope, key, task, {"result": "active"}, None)], {})
            data = archive.page(path, scope, 1)
            self.assertEqual(data["total"], 10)
            self.assertEqual(data["saved"], 1)
            self.assertEqual(data["jobs"], [{**cloud, **end}])
