"""GPSD interface and network gate tests without external network traffic."""
import asyncio
import importlib.util
import json
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

path = Path(__file__).resolve().parents[1] / "image/rootfs/usr/local/lib/cbox/virtual_gps.py"
spec = importlib.util.spec_from_file_location("gps", path)
gps = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gps)


class VirtualGpsTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.run_dir = Path(tmp.name)
        self.enterContext(patch.object(gps, "RUN", self.run_dir))
        (self.run_dir / "state").write_text("running")
        self.gate("192.0.2.1")
        self.lookup = Mock(return_value={"latitude": 42.0, "longitude": 11.0})
        self.enterContext(patch.dict(gps.provider, location=self.lookup))
        self.receiver = gps.Receiver()

    def gate(self, ip, opened=True):
        (self.run_dir / "gate.json").write_text(json.dumps(
            dict(open=opened, checkedTs=time.time(), exitIP=ip)))

    async def test_share_lookup_and_drop_cached_fix(self):
        a, b = await asyncio.gather(self.receiver.report(), self.receiver.report())
        self.assertEqual(a, b)
        self.assertEqual(a["mode"], 2)
        self.assertTrue(a["simulated"])
        self.lookup.assert_called_once()
        (self.run_dir / "paused").touch()
        self.assertNotIn("lat", await self.receiver.report())
        self.lookup.assert_called_once()
        (self.run_dir / "paused").unlink()
        self.gate("192.0.2.2")
        self.lookup.return_value = {"latitude": 1.0, "longitude": 2.0}
        self.assertEqual((await self.receiver.report())["lat"], 1.0)
        self.receiver.next_check = 0
        self.lookup.side_effect = TimeoutError()
        self.assertNotIn("lon", await self.receiver.report())

    async def test_exit_changes_during_lookup(self):
        def switch(_):
            self.gate("192.0.2.2")
            return {"latitude": 1.0, "longitude": 2.0}
        self.lookup.side_effect = switch
        self.assertEqual((await self.receiver.report())["mode"], 1)

    async def test_protocol(self):
        server = await asyncio.start_server(lambda r, w: gps.client(r, w, self.receiver), "127.0.0.1", 0)
        async with server:
            reader, writer = await asyncio.open_connection(*server.sockets[0].getsockname())
            async def receive():
                return json.loads(await asyncio.wait_for(reader.readline(), 3))
            try:
                self.assertEqual((await receive())["class"], "VERSION")
                self.lookup.assert_not_called()
                writer.write(b'?WATCH={"enable":true,"json":true};\n')
                self.assertEqual((await receive())["class"], "DEVICES")
                self.assertTrue((await receive())["enable"])
                self.assertEqual((await receive())["mode"], 2)
                self.gate("192.0.2.1", False)
                offline = await receive()
                self.assertEqual(offline["mode"], 1)
                self.assertNotIn("lat", offline)
                writer.write(b'?WATCH={"enable":false};\n?POLL;\n')
                self.assertEqual((await receive())["class"], "DEVICES")
                self.assertFalse((await receive())["enable"])
                self.assertNotIn("lon", (await receive())["tpv"][0])
            finally:
                writer.close()
                await writer.wait_closed()
