"""Read-only, loopback-only GPSD JSON subset for a simulated city fix."""
import asyncio
import http.client
import json
from pathlib import Path
import runpy
import time

RUN = Path("/run/cbox")
SCRIPT = Path(__file__).resolve().parents[2] / "share/easycc/skills/easycc-location/scripts/easycc-location"
provider = runpy.run_path(str(SCRIPT))
VERSION = {"class": "VERSION", "release": "easyCC-sim", "proto_major": 3, "proto_minor": 14}
DEVICE = {"class": "DEVICE", "path": "easycc://simulated-city", "driver": "easyCC simulation"}
DEVICES = {"class": "DEVICES", "devices": [DEVICE]}


class Receiver:
    """Share one bounded lookup between local applications while subscribed."""
    def __init__(self):
        self.lock = asyncio.Lock()
        self.ip = self.fix = None
        self.next_check = 0

    async def report(self):
        async with self.lock:
            empty = {"class": "TPV", "device": DEVICE["path"], "mode": 1, "simulated": True}
            try:
                ip = provider["checked_exit"](RUN)
                if ip != self.ip or time.monotonic() >= self.next_check:
                    self.ip, self.fix = ip, None
                    self.next_check = time.monotonic() + 30
                    data = await asyncio.wait_for(asyncio.to_thread(provider["location"], RUN), 12)
                    if provider["checked_exit"](RUN) != ip:
                        return empty
                    self.fix = dict(empty, mode=2, lat=data["latitude"], lon=data["longitude"],
                                    time=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()))
                return self.fix or empty
            except (OSError, ValueError, KeyError, TypeError, AttributeError, OverflowError,
                    http.client.HTTPException):
                self.fix = None
                return empty


async def client(reader, writer, receiver):
    async def send(obj):
        writer.write((json.dumps(obj, separators=(",", ":")) + "\r\n").encode())
        await asyncio.wait_for(writer.drain(), 5)

    watching = False
    pending = None
    try:
        await send(VERSION)
        while True:
            if pending is None:
                pending = asyncio.create_task(reader.readuntil(b";"))
            ready, _ = await asyncio.wait([pending], timeout=1 if watching else 60)
            if not ready:
                if not watching:
                    break
                await send(await receiver.report())
                continue
            command, _, options = pending.result()[:-1].strip().partition(b"=")
            pending = None
            if command == b"?WATCH":
                if options:
                    request = json.loads(options)
                    if not isinstance(request, dict):
                        break
                    watching = request.get("enable") is True
                await send(DEVICES)
                await send({"class": "WATCH", "enable": watching, "json": True})
                if watching:
                    await send(await receiver.report())
            elif command == b"?POLL":
                fix = await receiver.report()
                await send({"class": "POLL", "active": 1, "tpv": [fix], "sky": [], "gst": []})
            elif command in (b"?VERSION", b"?DEVICES", b"?DEVICE"):
                await send({b"?VERSION": VERSION, b"?DEVICES": DEVICES, b"?DEVICE": DEVICE}[command])
            else:
                await send({"class": "ERROR", "message": "Only GPSD JSON location queries are supported"})
    except (OSError, asyncio.IncompleteReadError, asyncio.LimitOverrunError, ValueError, RecursionError):
        pass
    finally:
        if pending:
            pending.cancel()
            await asyncio.gather(pending, return_exceptions=True)
        writer.close()


async def main():
    receiver = Receiver()
    server = await asyncio.start_server(lambda r, w: client(r, w, receiver), "127.0.0.1", 2947, limit=4096)
    async with server:
        await server.serve_forever()


if __name__ == "__main__":
    asyncio.run(main())
