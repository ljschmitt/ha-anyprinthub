"""Measure only the local release process. No configurable hosts or media inputs."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from http.client import HTTPConnection
import json
import os
from pathlib import Path
import subprocess
from threading import Event
from time import monotonic, sleep
from urllib.parse import urlsplit


@contextmanager
def simulation():
    binary = "anyprinthub-camera" + (".exe" if os.name == "nt" else "")
    path = Path(__file__).resolve().parent / "target" / "release" / binary
    with subprocess.Popen([path], stdout=subprocess.PIPE, text=True) as server:
        try:
            url = urlsplit(server.stdout.readline().strip())
            if url.hostname != "127.0.0.1" or not url.port:
                raise RuntimeError("Expected local simulation")
            yield server.pid, url.port
        finally:
            server.terminate()
            server.wait(timeout=5)


def request(port, path, method="GET"):
    conn = HTTPConnection("127.0.0.1", port, timeout=3)
    conn.request(method, path)
    return conn.getresponse()


def status(port):
    with request(port, "/status") as response:
        state = json.load(response)
    if not state["simulation"]:
        raise RuntimeError("Expected simulation")
    return state


def wait_viewers(port, count, model="kobra3"):
    deadline = monotonic() + 4
    while monotonic() < deadline:
        state = status(port)
        if state[model]["viewers"] == count:
            return state
        sleep(0.05)
    raise RuntimeError(f"Expected {count} viewers, got {state}")


def consume(port, stop, model):
    with request(port, "/stream/" + model) as response:
        if response.status != 200:
            raise RuntimeError(response.status)
        received = 0
        while not stop.is_set():
            chunk = response.read1(65536)
            if not chunk:
                raise RuntimeError("Stream closed early")
            received += len(chunk)
        return received


def cycles(pid):
    """Windows process times can round down to zero for a low-duty relay."""
    if os.name != "nt":
        return None
    import ctypes
    from ctypes import wintypes

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.OpenProcess.restype = wintypes.HANDLE
    handle = kernel.OpenProcess(0x1000, False, pid)  # QUERY_LIMITED_INFORMATION
    if not handle:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        result = ctypes.c_uint64()
        if not kernel.QueryProcessCycleTime(wintypes.HANDLE(handle), ctypes.byref(result)):
            raise ctypes.WinError(ctypes.get_last_error())
        return result.value
    finally:
        kernel.CloseHandle(wintypes.HANDLE(handle))


def measure(proc, port, streams, seconds):
    models = ("kobra3", "kobrax")
    stop = Event()
    with ThreadPoolExecutor(max_workers=2) as pool:
        clients = [pool.submit(consume, port, stop, model) for model in models[:streams]]
        try:
            for i, model in enumerate(models):
                wait_viewers(port, int(i < streams), model)
            sleep(1)
            before = status(port)
            start = monotonic()
            initial_cycles = cycles(proc.pid)
            cpu = proc.cpu_times()
            samples = []
            while monotonic() - start < seconds:
                samples.append(proc.memory_info().rss)
                sleep(0.1)
            end_cpu = proc.cpu_times()
            final_cycles = cycles(proc.pid)
            duration = monotonic() - start
            after = status(port)
        finally:
            stop.set()
        totals = [client.result() for client in clients]
    parts = []
    for i, model in enumerate(models):
        wait_viewers(port, 0, model)
        count = after[model]["fragments"] - before[model]["fragments"]
        parts.append(count)
        active = i < streams
        if after[model]["viewers"] != int(active) or (
            abs(count - duration) > 2 if active else count != 0
        ):
            raise RuntimeError(f"Unexpected delivery: {before}, {after}")
    if any(total < seconds * 40000 for total in totals):
        raise RuntimeError(f"Too little data: {totals}")
    used = end_cpu.user - cpu.user + end_cpu.system - cpu.system
    rate = "-" if initial_cycles is None else f"{(final_cycles-initial_cycles)/duration/1e6:.3f}"
    print(f"{streams:>7} {duration:7.2f} {used*1000:8.2f} {100*used/duration:8.3f} "
          f"{sum(samples)/len(samples)/2**20:9.2f} {max(samples)/2**20:9.2f} "
          f"{parts[0]:4} {parts[1]:4} {rate:>9}", flush=True)


if __name__ == "__main__":
    import psutil

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seconds", type=int, default=30)
    args = parser.parse_args()
    if args.seconds < 5:
        parser.error("Use at least 5 seconds per phase")
    with simulation() as (pid, port):
        process = psutil.Process(pid)
        print("streams seconds   cpu_ms  %1_core   avg_MiB   max_MiB   K3   KX Mcycles/s", flush=True)
        for count in (0, 1, 2, 0):
            measure(process, port, count, args.seconds)
