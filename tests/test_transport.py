"""Exercise the standalone provider using entirely synthetic data."""

import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock, patch

import aiohttp

from custom_components.anyprinthub.cloud import Application, Cloud, CloudError
from custom_components.anyprinthub.mqtt import Broker, make_client, routes
from custom_components.anyprinthub.snapshot import project
from custom_components.anyprinthub.telemetry import readings, report


def response(payload, status=200):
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
    result.headers = {"Retry-After": "120"}
    return result


class CloudTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.http = Mock()
        self.api = Cloud(self.http, Application("fixture", "dummy-value"))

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
        self.http.request.return_value = response({}, 429)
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

    def test_application_data_is_external(self):
        with TemporaryDirectory() as work:
            folder = Path(work)
            with self.assertRaisesRegex(CloudError, "application_missing"):
                Application.load(folder)
            (folder / "application.json").write_text(json.dumps({
                "app_id": "test", "app_secret": "local-test-value"
            }))
            self.assertNotIn("local-test-value", repr(Application.load(folder)))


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
        self.assertFalse(routes({"1": {"machine_type": 1, "key": "a/+"}}))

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

    def test_disconnect_uses_backoff(self):
        with patch("custom_components.anyprinthub.mqtt.make_client", side_effect=OSError), patch.object(
            self.broker._stop, "wait", side_effect=[False, True]
        ) as wait:
            self.broker._run()
        self.assertEqual([c.args[0] for c in wait.call_args_list], [30, 60])


class ReadingTests(unittest.TestCase):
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
