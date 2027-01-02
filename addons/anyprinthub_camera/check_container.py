"""Run in the offline test container with /test.h264 mounted read-only."""
import asyncio
import base64
import os
import re
from pathlib import Path
import sys
import tempfile
from unittest.mock import patch

from aiohttp.test_utils import TestClient, TestServer

sys.path.insert(0, "/opt/camera")
import gateway


async def main():
    assert os.getuid() != 0
    await gateway.verify()
    app = gateway.application()
    data = dict(transport="agora", appid="0" * 32, channel="fixture", rtc_token="fixture",
                client_uid=5, printer_uid=6, encryption_mode="AES_128_GCM2",
                encryption_key="example-encryption",
                encryption_kdf_salt=base64.b64encode(bytes(range(32))).decode())
    async with TestClient(TestServer(app)) as client:
        assert (await client.get("/ready")).status == 403
        assert (await client.post("/stream", json=data)).status == 403
        # The real receiver is never passed a join request. Only its output is simulated.
        with patch.object(gateway, "CORE", "127.0.0.1"), tempfile.TemporaryDirectory(dir="/dev/shm") as temp:
            path = Path(temp, "fixture.py")
            # Deliberately deliver a nominal 15 fps fixture at 10 fps.
            path.write_text(r"""import sys, time
sys.stdin.buffer.read()
out = sys.stdout.buffer
out.write(bytes([1]))
aud = bytes([0, 0, 0, 1, 9])
frames = open('/test.h264','rb').read().split(aud)[1:]
assert len(frames) == 30
start = time.monotonic()
for i, frame in enumerate(frames * 3):
    time.sleep(max(0, start + i / 10 - time.monotonic()))
    out.write(aud + frame)
    out.flush()
""")
            original = asyncio.create_subprocess_exec

            async def simulated(exe, *args, **kwargs):
                if exe == gateway.WORKER:
                    assert not args
                    return await original(sys.executable, "-IB", str(path), **kwargs)
                return await original(exe, *args, **kwargs)

            with patch.object(asyncio, "create_subprocess_exec", simulated):
                assert await (await client.get("/ready")).read() == gateway.READY
                for invalid in ({"encryption_mode": "unknown"}, {"rtc_token": "a\nb"},
                                {"encryption_kdf_salt": base64.b64encode(bytes(32)).decode()}):
                    assert (await client.post("/stream", json=dict(data, **invalid))).status == 400
                response = await client.post("/stream", json=data)
                assert response.status == 200 and response.content_type == "video/mp4"
                output = await response.read()
                assert output[4:8] == b"ftyp" and b"avcC" in output and output.count(b"moof") == 6
                # The last of six keyframes starts 75 frames after the first.
                mdhd = output.index(b"mdhd")
                assert output[mdhd+4] == 0
                scale = int.from_bytes(output[mdhd+16:mdhd+20], "big")
                times = []
                for match in re.finditer(b"tfdt", output):
                    pos = match.end()
                    size = 8 if output[pos] else 4
                    times.append(int.from_bytes(output[pos+4:pos+4+size], "big") / scale)
                assert len(times) == 6 and 7.0 < times[-1] - times[0] < 8.0, times
                assert not app["sessions"]
                sys.stdout.buffer.write(output)


asyncio.run(main())
