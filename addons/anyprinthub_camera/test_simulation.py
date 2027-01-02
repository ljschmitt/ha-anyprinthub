"""Black-box checks against the local simulation binary."""
from contextlib import ExitStack
import socket
import subprocess
from time import monotonic, sleep
import unittest

from playwright.sync_api import sync_playwright

from benchmark import request, simulation, status, wait_viewers


class CameraTest(unittest.TestCase):
    def setUp(self):
        _, self.port = self.enterContext(simulation())

    def test_idle_limit_and_reconnect(self):
        self.assertEqual(status(self.port)["kobra3"], {"viewers": 0, "fragments": 0})
        with request(self.port, "/stream/kobra3", "POST") as response:
            self.assertEqual(response.status, 405)
        with request(self.port, "/camera") as response:
            self.assertEqual(response.status, 404)
        with ExitStack() as stack:
            clients = [stack.enter_context(request(self.port, "/stream/kobra3")) for _ in range(4)]
            for client in clients:
                self.assertEqual(client.status, 200)
                self.assertEqual(client.read(8)[4:], b"ftyp")
            with request(self.port, "/stream/kobra3") as extra:
                self.assertEqual(extra.status, 429)
            self.assertEqual(status(self.port)["kobra3"]["viewers"], 4)
            clients[0].close()
            wait_viewers(self.port, 3)
            with request(self.port, "/stream/kobra3") as new:
                self.assertEqual(new.status, 200)
                self.assertIn(b"moof", new.read(2048))
        idle = wait_viewers(self.port, 0)
        sleep(1.1)
        self.assertEqual(status(self.port), idle)

    def test_stalled_reader_does_not_hold_slot(self):
        with socket.socket() as stalled:
            stalled.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4096)
            stalled.connect(("127.0.0.1", self.port))
            stalled.sendall(b"GET /stream/kobra3 HTTP/1.1\r\nHost: localhost\r\n\r\n")
            wait_viewers(self.port, 1)
            deadline = monotonic() + 75
            with request(self.port, "/stream/kobra3") as healthy:
                wait_viewers(self.port, 2)
                while status(self.port)["kobra3"]["viewers"] == 2 and monotonic() < deadline:
                    self.assertTrue(healthy.read(65536))
                self.assertEqual(status(self.port)["kobra3"]["viewers"], 1)
                self.assertTrue(healthy.read(65536))
        wait_viewers(self.port, 0)

    def test_two_independent_cameras(self):
        with request(self.port, "/stream/kobrax") as x:
            with request(self.port, "/stream/kobra3") as three:
                self.assertNotEqual(x.read(32768), three.read(32768))
                wait_viewers(self.port, 1, "kobrax")
                wait_viewers(self.port, 1, "kobra3")
            idle = wait_viewers(self.port, 0, "kobra3")
            sleep(1.2)
            after = status(self.port)
            self.assertEqual(idle["kobra3"], after["kobra3"])
            self.assertGreater(after["kobrax"]["fragments"], idle["kobrax"]["fragments"])
        wait_viewers(self.port, 0, "kobrax")

    def test_decode_across_fixture_loop(self):
        for model in ("kobra3", "kobrax"):
            with self.subTest(model=model), request(self.port, "/stream/" + model) as stream:
                # Four complete fragments include two passes over the test pattern.
                data = bytearray()
                for _ in range(10):  # ftyp, moov, then four moof/mdat pairs
                    header = stream.read(8)
                    size = int.from_bytes(header[:4], "big")
                    self.assertTrue(8 <= size <= 256 * 1024)
                    data.extend(header)
                    data.extend(stream.read(size - 8))
                decoded = subprocess.run(
                    ["ffmpeg", "-v", "error", "-xerror", "-i", "pipe:0",
                     "-an", "-f", "framemd5", "pipe:1"],
                    input=data, capture_output=True, check=True, timeout=10,
                )
                frames = [line.split(b",")[-1] for line in decoded.stdout.splitlines()
                          if not line.startswith(b"#")]
                self.assertEqual(len(frames), 60)
                self.assertEqual(len(set(frames)), 30)
                self.assertEqual(frames[:30], frames[30:])

    def test_browser(self):
        with sync_playwright() as playwright, playwright.chromium.launch(args=[
            "--no-proxy-server", "--disable-background-networking",
            "--host-resolver-rules=MAP camera.test 127.0.0.1, MAP * ~NOTFOUND",
        ]) as browser:
            page = browser.new_page(locale="de-DE")
            origin = f"http://camera.test:{self.port}/"
            page.route("**/*", lambda route: route.continue_()
                       if route.request.url.startswith(origin) else route.abort())
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.goto(origin)
            self.assertFalse(page.evaluate("window.isSecureContext"))
            self.assertEqual(page.evaluate("typeof crypto.subtle"), "undefined")
            self.assertEqual(status(self.port)["kobra3"]["fragments"], 0)
            button = page.locator("button")
            button.click()
            page.wait_for_function("document.querySelector('video').currentTime > 9", timeout=20000)
            video = page.locator("video")
            self.assertEqual(video.evaluate("v => [v.videoWidth, v.videoHeight]"), [640, 360])
            self.assertGreater(video.evaluate("v => v.getVideoPlaybackQuality().totalVideoFrames"), 60)
            self.assertGreater(video.evaluate("v => v.buffered.start(0)"), 0)
            page.select_option("select", "kobrax")
            wait_viewers(self.port, 0)
            button.click()
            page.wait_for_function("document.querySelector('video').currentTime > 0.3", timeout=5000)
            wait_viewers(self.port, 1, "kobrax")
            page.evaluate("window.dispatchEvent(new Event('pagehide'))")
            wait_viewers(self.port, 0, "kobrax")
            self.assertEqual(errors, [])

            # HTTPS must never ask the add-on for video or call the real provider.
            with request(self.port, "/") as response:
                html = response.read()
            secure = browser.new_page()
            urls = []
            secure.on("request", lambda r: urls.append(r.url))
            secure.route("**/*", lambda route: route.fulfill(content_type="text/html", body=html))
            secure.goto("https://camera.test/")
            secure.locator("button").click()
            self.assertIn("HTTPS", secure.locator("output").inner_text())
            self.assertEqual(urls, ["https://camera.test/"])


if __name__ == "__main__":
    unittest.main()
