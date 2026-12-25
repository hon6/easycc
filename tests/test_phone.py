"""LAN-only phone sharing. Use fake endpoints and no personal configuration."""
import asyncio
import base64
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch
from urllib.parse import urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "manager"))
import cbox_manager as m


class PhoneTests(unittest.TestCase):
    def setUp(self):
        self.exit = "socks5://user:private@exit.example:3000"
        self.key = "clash:" + "a" * 32
        self.node = {"type": "anytls", "server": "relay.example", "port": 443, "password": "first"}
        self.route = (self.exit, m.build_proxy(m.cbox_clash.reference(self.key)), ())

    def test_local_only_private_dns_and_chain(self):
        dns = {"proxy-server-nameserver-policy": {"+.example": ["https://dns.example/dns-query/private"]}}
        with patch.object(m.cbox_clash, "nodes", return_value={self.key: self.node}), \
                patch.object(m.cbox_clash, "config", return_value=dict(dns=dns)):
            cfg = m._phone_config(self.route, 9999, "temporary")
        self.assertEqual(cfg["dns"], dns)
        self.assertEqual(cfg["listeners"][0]["listen"], "127.0.0.1")
        self.assertFalse(cfg["listeners"][0]["udp"])
        self.assertNotIn("DIRECT", str(cfg))
        first, last = cfg["proxies"]
        self.assertEqual(first["server"], "relay.example")
        self.assertEqual(last["server"], "exit.example")
        self.assertEqual(last["dialer-proxy"], first["name"])
        self.assertEqual(cfg["rules"][-1], "MATCH," + last["name"])
        s = m.PhoneShare("demo", "10.0.0.8", self.route)
        s.port = 13245
        uri = urlsplit(s.status()["uri"])
        self.assertEqual((uri.scheme, uri.hostname, uri.port), ("ss", s.ip, s.port))
        self.assertEqual(base64.urlsafe_b64decode(uri.username+"==").decode(), "aes-128-gcm:" + s.secret)
        self.assertNotIn("private", str(s.status()))
        s.stop.set()
        self.assertEqual(s.status()["uri"], "")

    def test_missing_hop_fails_closed(self):
        with patch.object(m.cbox_clash, "nodes", return_value={}), self.assertRaises(ValueError):
            m._phone_config(self.route, 9999, "temporary")
        for route in [("offline", "", ()), (self.exit, "broken", ()), ("direct://test:80", "", ())]:
            with self.assertRaises(ValueError):
                m._phone_config(route, 9999, "temporary")
        cfg = m._phone_config((self.exit, "http://relay.example:80", ()), 9999, "temporary")
        self.assertEqual(cfg["proxies"][1]["dialer-proxy"], "ECC_RELAY")

    def test_no_unlisted_or_public_clients(self):
        s = m.PhoneShare("demo", "10.0.0.8", (self.exit, "", ("10.0.0.5",)))
        s.port = 13000
        for ip in ("10.0.0.6", "1.1.1.1", "127.0.0.1", "192.168.127.2"):
            writer = Mock()
            writer.get_extra_info.return_value = (ip, 10999)
            s.accept(None, writer)
            writer.close.assert_called_once()
        self.assertFalse(s.clients)

    def test_no_public_bind_or_offline_share(self):
        with patch.multiple(m, IS_WSL=False, _phones={}), patch.object(m, "env_names", return_value=["demo"]), \
                patch.object(m, "_phone_ips", return_value=[dict(ip="10.0.0.8")]), \
                patch.object(m, "_phone_route", return_value=("offline", "", ())):
            for ip in ["0.0.0.0", "1.1.1.1", "127.0.0.1", "10.0.0.8"]:
                self.assertFalse(m.phone_action("demo", dict(action="start", ip=ip))["ok"])
            self.assertFalse(m._phones)

    def test_damaged_ip_list_does_not_open_access(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(m, "BASE", tmp):
            Path(tmp, "demo").mkdir()
            Path(tmp, "demo/lan.json").write_text("{")
            with self.assertRaises(ValueError):
                m._phone_route("demo")

    def test_gate_and_pause(self):
        with patch.object(m, "active_job", return_value=None), patch.object(m, "env_admin") as status:
            for gate, ok in [({}, False), ({"open": False}, False), ({"open": True, "paused": True}, False),
                             ({"open": True, "paused": False}, True)]:
                status.return_value = gate
                self.assertEqual(m._phone_gate("demo"), ok)


class PhoneRevocation(unittest.IsolatedAsyncioTestCase):
    async def test_revoke_before_waiting_for_clients(self):
        route = ("socks5://exit.example:3000", "", ())
        share = m.PhoneShare("demo", "127.0.0.1", route)
        async def echo(r, w):
            try:
                while data := await r.read(20):
                    w.write(data)
                    await w.drain()
            finally:
                w.close()
        async with await asyncio.start_server(echo, "127.0.0.1", 0) as local:
            share.inner = local.sockets[0].getsockname()[1]
            with tempfile.TemporaryDirectory() as d, patch.object(m, "_phone_gate", return_value=True), \
                    patch.object(m, "_phone_route", return_value=route), patch.object(m, "_lan_ip", return_value=True):
                path = Path(d, "temp")
                path.touch()
                task = asyncio.create_task(share.serve(Mock(returncode=None), path))
                self.assertTrue(await asyncio.to_thread(share.ready.wait, 3))
                self.assertFalse(path.exists())
                port = share.port
                r, w = await asyncio.open_connection("127.0.0.1", port)
                w.write(b"data")
                self.assertEqual(await asyncio.wait_for(r.read(4), 2), b"data")
                share.stop.set()
                await asyncio.wait_for(task, 2)
                self.assertEqual(await asyncio.wait_for(r.read(1), 2), b"")
                self.assertEqual(share.port, 0)
                with self.assertRaises(OSError):
                    await asyncio.open_connection("127.0.0.1", port)
                w.close()
