"""Per-environment LAN policy, authenticated forwarding and revocation."""
import asyncio
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import AsyncMock, Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "manager"))
import cbox_manager as m


class LanDiscovery(unittest.TestCase):
    def devices(self, output, *, mac=False, windows=False, bonjour=()):
        addresses = [{"iface": "en0", "ip": "10.1.3.8"}, {"iface": "bridge0", "ip": "10.2.3.1"}]
        with patch.multiple(m, IS_MAC=mac, IS_WSL=windows), patch.object(m, "lan_ips", return_value=addresses), \
                patch.object(m, "_bonjour_peers", return_value=set(bonjour)) as discover, \
                patch.object(m.subprocess, "run", return_value=Mock(stdout=output)) as command:
            result = m.lan_devices()
            if windows:
                discover.assert_not_called()
                self.assertEqual(command.call_args.args[0][0], m._LAN_PS)
            else:
                discover.assert_called_once_with({"10.1.3.8"})
            return result["devices"]

    def test_mac_filtered_sorted_merged(self):
        rows = """? (10.1.3.10) at a:b:c:d:e:f on en0 ifscope [ethernet]
? (10.1.3.10) at a:b:c:d:e:f on en0 ifscope [ethernet]
? (10.1.3.11) at (incomplete) on en0 ifscope [ethernet]
? (10.1.3.12) at a:b:c:d:e:f on utun0 ifscope [ethernet]
? (10.1.3.13) at a:b:c:d:e:f on bridge0 ifscope [ethernet]
? (10.1.3.8) at a:b:c:d:e:f on en0 ifscope [ethernet]
? (10.1.3.255) at ff:ff:ff:ff:ff:ff on en0 ifscope [ethernet]"""
        self.assertEqual(self.devices(rows, mac=True, bonjour=["10.1.3.2", "10.1.3.8", "10.1.3.10"]),
                         [{"ip": "10.1.3.2", "mac": ""}, {"ip": "10.1.3.10", "mac": "0A:0B:0C:0D:0E:0F"}])

    def test_windows_physical_adapter(self):
        rows = """local 7 10.1.3.8
peer 7 10.1.3.8 10-10-10-11-11-11
peer 8 10.1.3.2 10-10-10-11-11-11
peer 7 10.1.3.1 10-10-10-11-11-11
peer 7 10.1.3.3 00-00-00-00-00-00"""
        self.assertEqual(self.devices(rows, windows=True), [{"ip": "10.1.3.1", "mac": "10:10:10:11:11:11"}])

    def test_linux_neighbors(self):
        rows = """10.1.3.1 dev en0 lladdr 00:01:02:03:04:05 STALE
10.1.3.2 dev en0 lladdr 00:01:02:03:04:05 FAILED
10.1.3.3 dev docker0 lladdr 00:01:02:03:04:05 REACHABLE
1.1.1.1 dev en0 lladdr 00:01:02:03:04:05 REACHABLE
192.168.127.1 dev en0 lladdr 00:01:02:03:04:05 REACHABLE"""
        self.assertEqual(self.devices(rows), [{"ip": "10.1.3.1", "mac": "00:01:02:03:04:05"}])

    def test_bonjour_only_accepts_matching_local_replies(self):
        sock = Mock()
        answer = b"ab" + bytes.fromhex("8400 0000 0001 0000 0000")
        sock.recvfrom.side_effect = [(answer, ("10.0.0.1", 5353)), (answer, ("8.8.8.8", 5353)),
                                     (answer, ("10.0.0.2", 8000)), (b"cc"+answer[2:], ("10.0.0.3", 5353)),
                                     TimeoutError()]
        with patch.object(m.socket, "socket") as factory, patch.object(m.secrets, "token_bytes", return_value=b"ab"):
            factory.return_value.__enter__.return_value = sock
            self.assertEqual(m._bonjour_peers({"10.0.0.10"}), {"10.0.0.1"})
            self.assertEqual(sock.sendto.call_args.args[1], ("224.0.0.251", 5353))

    def test_unavailable_discovery_keeps_manual_entry(self):
        with patch.object(m, "IS_WSL", False), patch.object(m, "lan_ips", return_value=[]), \
                patch.object(m.subprocess, "run", side_effect=OSError):
            self.assertFalse(m.lan_devices()["ok"])
            self.assertEqual(m.lan_policy({"ips": "10.1.3.5"})["ips"], ["10.1.3.5"])


class LanPolicy(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.multiple(m, BASE=str(self.home), FAKE=True, _fake_running=set()))
        self.enterContext(patch.dict(os.environ, EASYCC_HOME=str(self.home), HOME=str(self.home)))
        self.data = {"kind": "desktop", "name": "demo", "offline": True, "autostartBrowser": False}
        self.policy = {"ips": ["10.1.3.102", "172.16.3.1"], "inbound": True, "outbound": False}

    def test_private_literal_only(self):
        for ip in ("1.1.1.1", "0.0.0.0", "::1", "127.0.0.1", "100.64.0.1", "192.168.127.1",
                   "192.168.1.0/24", "172.32.1.1", "10.1.3.5:1234", "169.254.169.254",
                   "example.org", "10.0.0.1;rejected", "10.0.00.1", "10.1.3.*", ""):
            with self.subTest(ip=ip), self.assertRaises(ValueError):
                m.lan_policy({"ips": ip, "outbound": True})
        self.assertEqual(m.lan_policy(dict(self.policy, ips="10.1.3.102，172.16.3.1\n10.1.3.102")), self.policy)
        with self.assertRaises(ValueError):
            m.lan_policy({"ips": ["10.0.0.%d" % i for i in range(1, 66)]})

    def test_off_by_default_and_invalid_edit_keeps_old_config(self):
        self.assertTrue(m.create_env(self.data)["ok"])
        self.assertEqual(m.env_info("demo")["lan"], {"inbound": False, "outbound": False, "ips": []})
        self.assertTrue(m.edit_env("demo", dict(self.data, lan=self.policy))["ok"])
        self.assertIsNone(m._lan_settings("demo"))
        result = m.edit_env("demo", dict(self.data, lan={"inbound": True, "ips": "8.8.8.8"}))
        self.assertFalse(result["ok"])
        self.assertEqual(m.ports_info("demo")["lan"], self.policy)
        self.assertTrue(m.clone_env("demo", {"name": "copy"})["ok"])
        self.assertFalse(m.env_info("copy")["lan"]["inbound"])

    def test_only_explicit_services(self):
        self.assertTrue(m.create_env(dict(self.data, lan=self.policy))["ok"])
        conf = str(self.home / "demo/conf/config.env")
        m.update_env(conf, {"PROXY_URL": "socks5://localhost:8000", "ADMIN_TOKEN": "dummy",
                            "FORWARD_LOCALHOST": "1", "FORWARD_PORTS": "22,5901,6080,8000:7681,8123:38123"})
        self.assertEqual(m._lan_settings("demo")[2], {8123: 38123})
        m.lan_save("demo", dict(self.policy, inbound=False, outbound=True))
        self.assertFalse(m._lan_settings("demo")[2])
        m.lan_save("demo", {})
        self.assertIsNone(m._lan_settings("demo"))

    def test_guest_worker_compiles(self):
        compile(m._LAN_GUEST, "lan_guest", "exec")


class LanAccess(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.ip = "10.0.0.12"
        self.policy = m.lan_policy({"outbound": True, "ips": self.ip})
        with patch.object(m, "runtime", return_value="vm"):
            self.session = m.LanSession("demo", self.policy, "test", {8000: 8000}, ())

    async def test_never_dial_unlisted_ip_or_dns(self):
        with patch.object(asyncio, "open_connection", new_callable=AsyncMock) as dial:
            await self.session.bridge(40000, dest=("key", self.ip, 80))
            self.session.ready = True
            for ip, port in [("8.8.8.8", 443), ("10.0.0.120", 80), ("127.0.0.1", 8080), (self.ip, 53)]:
                await self.session.bridge(40000, dest=("key", ip, port))
            dial.assert_not_called()
            dial.side_effect = ConnectionRefusedError()
            await self.session.bridge(40000, dest=("key", self.ip, 443))
            dial.assert_awaited_once()
            self.assertEqual(dial.await_args.args, (self.ip, 443))

    async def test_inbound_separate_switch_and_exact_source(self):
        self.session.ready = True
        self.session.bridge = AsyncMock()
        for enabled, ip, port in [(False, self.ip, 8000), (True, self.ip, 22),
                                  (True, self.ip, 9000), (True, "10.0.0.120", 8000)]:
            self.policy["inbound"] = enabled
            writer = Mock()
            writer.get_extra_info.return_value = (ip, 9999)
            self.session.incoming(None, writer, port)
            writer.close.assert_called_once()
        self.session.bridge.assert_not_called()
        writer = Mock()
        writer.get_extra_info.return_value = (self.ip, 9999)
        self.session.incoming(None, writer, 8000)
        await asyncio.sleep(0)
        self.session.bridge.assert_awaited_once_with(8000, None, writer)

    async def test_revocation_cancels_active_task(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(m, "BASE", tmp):
            Path(tmp, "demo").mkdir()
            m.lan_save("demo", self.policy)
            task = asyncio.create_task(asyncio.sleep(20))
            with patch.object(m, "_lan_tasks", {"demo": task}):
                m.lan_save("demo", {})
                with self.assertRaises(asyncio.CancelledError):
                    await asyncio.wait_for(task, 1)
