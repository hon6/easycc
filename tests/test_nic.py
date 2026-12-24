"""Run with python3 -m unittest discover -s tests."""
import os
import sys
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "manager"))
import cbox_manager as manager
import cbox_nic as nic


class NetworkTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        for ctx in (patch.object(manager, "BASE", tmp.name), patch.object(manager, "FAKE", True),
                    patch.dict(os.environ, HOME=tmp.name, EASYCC_HOME=tmp.name)):
            ctx.start()
            self.addCleanup(ctx.stop)
        self.assertEqual(manager.add_proxies("socks5://u:secret@127.0.0.1:9900\nhttp://a:pass@proxy.example:3128")["added"], 2)
        self.one, self.two = manager.proxies()

    def test_library(self):
        b = {"name": "demo", "kind": "browser", "proxyId": self.one["id"], "udp": True}
        self.assertTrue(manager.create_env(b)["ok"])
        d = self.base / "demo"
        project = self.base / "_files/demo"
        source = d / "conf/config.env"
        self.assertEqual(nic.route(source)["Proxy"], "socks5://u:secret@127.0.0.1:9900")
        self.assertTrue(nic.route(source)["UDP"])
        self.assertNotIn("pass", manager.proxy_public(self.one))
        nic.prepare(d, project, False)
        guest = (d / "guest/config.env").read_text()
        self.assertNotIn("secret", guest)
        self.assertNotIn("PROXY", guest)
        self.assertNotIn("SOCKS", guest)
        self.assertNotIn("127.0.0.1", guest)
        b["proxyId"] = self.two["id"]
        self.assertFalse(manager.edit_env("demo", b)["ok"])
        b["udp"] = False
        self.assertTrue(manager.edit_env("demo", b)["ok"])
        self.assertEqual(nic.route(source)["Proxy"], "http://a:pass@proxy.example:3128")
        nic.prepare(d, project, False)
        self.assertNotEqual((d / "guest/config.env").read_text(), guest)
        with self.assertRaises(ValueError):
            nic.prepare(d, self.base.parent, False)

    def test_no_implicit_direct(self):
        self.assertFalse(manager.add_proxies("https://a:443\ndirect://host:80\nsocks5://x:0")["ok"])
        c = self.base / "config.env"
        for v in ["", "http://a:0", "direct://x:1", "socks5://missing"]:
            c.write_text("PROXY_URL=" + v)
            with self.assertRaises(ValueError):
                nic.route(c)

    def test_speed(self):
        with patch.object(manager, "FAKE", False), patch.object(manager, "download_speed", return_value=(17, 42.2)), \
                patch.object(manager, "_tunnel", side_effect=TimeoutError):
            result = manager.check_proxy(self.one)
            self.assertTrue(result["ok"])
            self.assertEqual(result["mbps"], 42.2)
            self.assertEqual(result["latency"], 17)

    def test_offline_desktop(self):
        data = {"kind": "desktop", "name": "home", "offline": True, "autostartBrowser": False}
        self.assertTrue(manager.create_env(data)["ok"])
        d = self.base / "home"
        cfg = d / "conf/config.env"
        self.assertIsNone(nic.route(cfg))
        nic.prepare(d, self.base / "_files/home", False)
        self.assertEqual(nic.settings(d / "guest/config.env")["NIC_OFFLINE"], "1")
        self.assertEqual(nic.settings(d / "guest/config.env")["HOME_DESKTOP"], "1")
        self.assertTrue(manager.edit_env("home", dict(data, offline=False, proxyId=self.one["id"]))["ok"])
        self.assertIsNotNone(nic.route(cfg))
        self.assertTrue(manager.edit_env("home", data)["ok"])
        self.assertIsNone(nic.route(cfg))
        self.assertNotIn("secret", cfg.read_text())

    def test_edit_bound_proxy(self):
        one = self.one["id"]
        self.assertTrue(manager.create_env({"kind":"desktop", "name":"home", "proxyId":one})["ok"])
        cfg = self.base / "home/conf/config.env"
        before = cfg.read_bytes()
        with patch.object(manager, "running_names", return_value=({"easycc-home"}, "")), patch.object(manager, "start_job") as start:
            self.assertTrue(manager.update_proxy({"id":one,"name":"Europe"})["ok"])
            self.assertFalse(manager.update_proxy({"id":one,"host":"proxy.invalid"})["ok"])
            self.assertFalse(manager.update_proxy({"id":one,"port":65536})["ok"])
            self.assertEqual(cfg.read_bytes(), before)
            start.assert_not_called()
            self.assertTrue(manager.update_proxy({"id":one,"type":"http","host":"proxy.invalid","port":8080,"pass":"change"})["ok"])
            start.assert_called_once_with("restart","home")
            self.assertEqual(nic.route(cfg)["Proxy"], "http://u:change@proxy.invalid:8080")
            self.assertNotIn("pass",manager.proxy_public(manager.proxies()[0]))
            self.assertTrue(manager.update_proxy({"id":one, "user":"", "clearPassword":True})["ok"])
            self.assertEqual(nic.route(cfg)["Proxy"], "http://proxy.invalid:8080")

    def test_chain(self):
        first, last = self.one["id"], self.two["id"]
        self.assertTrue(manager.update_proxy({"id":last, "relayId":first})["ok"])
        self.assertFalse(manager.update_proxy({"id":first, "relayId":last})["ok"])
        self.assertFalse(manager.update_proxy({"id":last, "relayId":last})["ok"])
        env = dict(name="chain", kind="desktop", proxyId=last)
        self.assertTrue(manager.create_env(env.copy())["ok"])
        cfg = self.base/"chain/conf/config.env"
        self.assertEqual(nic.route(cfg)["Relay"], manager.build_proxy(self.one))
        with patch.object(manager, "check_proxy", return_value={}) as test:
            manager.test_route(env)
            self.assertEqual(test.call_args.args[0]["relay"]["host"], self.one["host"])
        manager.update_proxy({"id":first,"pass":"new"})
        self.assertIn("new", nic.route(cfg)["Relay"])
        self.assertTrue(manager.update_proxy({"id":last,"relayId":""})["ok"])
        self.assertFalse(nic.route(cfg)["Relay"])

    def test_import(self):
        import base64
        y = "proxies: [{name: relay, type: socks5, server: example.org, port: 8081}, {type: vmess}, {type: http, tls: true}]"
        self.assertEqual(manager.import_proxies({"source":"file","text":y})["added"],1)
        self.assertEqual(manager.import_proxies({"source":"file","text":y})["added"],0)
        content = base64.b64encode(b"http://a:b@proxy.invalid:8123#exit").decode()
        with patch("cbox_import.download",return_value=content):
            self.assertEqual(manager.import_proxies({"source":"url","url":"https://example.org/test"})["added"],1)
        self.assertFalse(manager.import_proxies({"source":"file","text":"proxies: !!python/object:foo {}"})["ok"])
