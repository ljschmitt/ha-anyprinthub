"""Run in the offline test container with /test.h264 mounted read-only."""
import asyncio
import base64
import os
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
            path.write_text("import sys\nsys.stdin.buffer.read()\n"
                            "sys.stdout.buffer.write(bytes([15])+open('/test.h264','rb').read()*3)\n")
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
                assert not app["sessions"]
                sys.stdout.buffer.write(output)


asyncio.run(main())
