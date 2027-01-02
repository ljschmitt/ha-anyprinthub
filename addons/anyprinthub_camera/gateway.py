"""Internal HA Core endpoint. No exposed ports, session store or SDK process at idle."""
import asyncio
import base64
import contextlib
import json
import os
import resource
import sys
import tempfile

from aiohttp import web

WORKER = "/opt/camera/receiver"
CORE = "172.30.32.1"  # Supervisor bridge gateway (Core uses host networking)
LIMIT = 2
QUIET = {"stderr": asyncio.subprocess.DEVNULL}
READY = b"anyprinthub-agora-v1"


def credentials(data):
    if data["transport"] != "agora":
        raise ValueError
    mode = {"AES_128_GCM2": "7", "AES_256_GCM2": "8"}[
        data["encryption_mode"].upper().replace("-", "_")]
    salt = base64.b64decode(data["encryption_kdf_salt"], validate=True)
    if len(salt) != 32 or not any(salt):
        raise ValueError
    uid, target = data["client_uid"], data.get("printer_uid", 0)
    if any(type(n) is not int or not 0 <= n < 2**32 for n in (uid, target)):
        raise ValueError
    fields = [data["appid"], data["channel"], data["rtc_token"], str(uid),
              str(target), data["encryption_key"], mode, salt.hex()]
    if any(not isinstance(s, str) or not s.strip() or not s.isprintable()
           or len(s.encode()) > 8192 for s in fields):
        raise ValueError
    return ("\n".join(fields) + "\n").encode()


async def terminate(process):
    async def drain():
        if process.stdout is not None:
            while await process.stdout.read(65536):
                pass
        await process.wait()

    if process.returncode is None:
        with contextlib.suppress(ProcessLookupError):
            process.terminate()
        try:
            await asyncio.wait_for(drain(), 2)
        except TimeoutError:
            with contextlib.suppress(ProcessLookupError):
                process.kill()
            await drain()


async def verify():
    # Offline native self-test. No connect() or real credentials.
    with tempfile.TemporaryDirectory(dir="/dev/shm") as directory:
        process = await asyncio.create_subprocess_exec(
            WORKER, "--check", cwd=directory, stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.DEVNULL, **QUIET)
        try:
            config = dict(transport="agora", appid="0" * 32, channel="fixture",
                          rtc_token="fixture", client_uid=1, printer_uid=2,
                          encryption_key="example-encryption", encryption_mode="AES_128_GCM2",
                          encryption_kdf_salt=base64.b64encode(bytes(range(32))).decode())
            await asyncio.wait_for(process.communicate(credentials(config)), 25)
            if process.returncode:
                raise RuntimeError("SDK initialization failed")
        finally:
            await terminate(process)


async def remux():
    # No input URL, decoder or encoder. Emit init plus keyframe-aligned fMP4.
    # Raw H.264 carries no transport timestamps. Do not force the nominal
    # SDK rate: a 10 fps source timed at 15 fps exhausts the player's buffer.
    return await asyncio.create_subprocess_exec(
        "/usr/bin/ffmpeg", "-nostdin", "-v", "error", "-protocol_whitelist", "pipe",
        "-probesize", "32768", "-analyzeduration", "200000", "-use_wallclock_as_timestamps", "1", "-f", "h264",
        "-i", "pipe:0", "-map", "0:v:0", "-c:v", "copy", "-movflags",
        "+empty_moov+default_base_moof+frag_keyframe+skip_trailer", "-flush_packets", "1",
        "-f", "mp4", "pipe:1", stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, **QUIET)


async def forward(source, destination):
    try:
        while chunk := await source.read(65536):
            destination.write(chunk)
            await destination.drain()
    finally:
        destination.close()


async def receive(request, config):
    async with contextlib.AsyncExitStack() as stack:
        directory = stack.enter_context(tempfile.TemporaryDirectory(dir="/dev/shm"))
        worker = await asyncio.create_subprocess_exec(
            WORKER, cwd=directory, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, **QUIET)
        stack.push_async_callback(terminate, worker)
        worker.stdin.write(config)
        await worker.stdin.drain()
        worker.stdin.close()
        if await asyncio.wait_for(worker.stdout.readexactly(1), 22) != b"\x01":
            raise ValueError
        mux = await remux()
        stack.push_async_callback(terminate, mux)
        pump = asyncio.create_task(forward(worker.stdout, mux.stdin))
        try:
            response = web.StreamResponse(headers={"Content-Type": "video/mp4", "Cache-Control": "no-store"})
            first = await asyncio.wait_for(mux.stdout.readexactly(8), 10)
            if first[4:] != b"ftyp":
                raise ValueError
            await response.prepare(request)
            await response.write(first)
            while chunk := await asyncio.wait_for(mux.stdout.read(65536), 12):
                await asyncio.wait_for(response.write(chunk), 8)
            return response
        finally:
            pump.cancel()
            await asyncio.gather(pump, return_exceptions=True)


async def health(request):
    if request.remote != CORE:
        raise web.HTTPForbidden
    if len(request.app["sessions"]) >= LIMIT:
        raise web.HTTPServiceUnavailable
    return web.Response(body=READY)


async def stream(request):
    await health(request)
    if request.content_type != "application/json" or request.headers.get("Content-Encoding"):
        raise web.HTTPBadRequest
    try:
        config = credentials(json.loads(await asyncio.wait_for(request.read(), 3)))
    except (TimeoutError, KeyError, TypeError, ValueError, AttributeError, RecursionError):
        raise web.HTTPBadRequest from None
    sessions = request.app["sessions"]
    if len(sessions) >= LIMIT:
        raise web.HTTPServiceUnavailable
    task = asyncio.create_task(receive(request, config))
    sessions.add(task)
    try:
        while not task.done():
            if request.transport is None or request.transport.is_closing():
                raise web.HTTPGone
            await asyncio.wait({task}, timeout=0.5)
        return task.result()
    except (OSError, EOFError, ValueError, TimeoutError, RuntimeError):
        raise web.HTTPBadGateway from None
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        sessions.discard(task)


def application():
    app = web.Application(client_max_size=65536)
    app["sessions"] = set()
    app.router.add_get("/ready", health)
    app.router.add_post("/stream", stream)
    return app


if __name__ == "__main__":
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    os.umask(0o077)
    asyncio.run(verify())
    if sys.argv[1:] == ["--check"]:
        print("Agora RTC initialization, encryption, observers and release OK")
    else:
        web.run_app(application(), host="0.0.0.0", port=8100, access_log=None, print=None)
