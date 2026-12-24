import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "manager"))
import cbox_clash as clash
import cbox_manager as manager
import cbox_nic as nic


class IndependentRelayTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.file = self.root / "config.yaml"
        self.node = dict(type="vless", name="Example", server="node.invalid", port=443,
                         uuid="private-node-identifier", network="ws", tls=True)
        self.file.write_text(json.dumps({"proxies": [self.node, {"type":"direct", "name":"DIRECT"},
                                                     dict(self.node, **{"dialer-proxy":"another"})],
                                         "tun":{"enable":True}, "rules":["MATCH,DIRECT"]}))
        for ctx in (patch.object(clash, "config_path", return_value=self.file),
                    patch.object(clash, "core", return_value="/test/worker"),
                    patch.object(manager, "BASE", str(self.root))):
            ctx.start()
            self.addCleanup(ctx.stop)
        self.choice, = clash.options()["nodes"]

    def test_config_isolation(self):
        self.assertEqual(set(self.choice), {"id", "name", "type"})
        cfg = clash.config(self.node, 19191, "user", "ephemeral")
        self.assertFalse(cfg["allow-lan"])
        self.assertFalse(cfg["tun"]["enable"])
        self.assertEqual(cfg["rules"], ["MATCH,EASYCC_NODE"])
        self.assertEqual(len(cfg["proxies"]), 1)
        self.assertNotIn("external-controller", cfg)
        self.assertEqual(cfg["proxies"][0]["name"], "EASYCC_NODE")
        self.assertEqual(self.node["name"], "Example")

    def test_bind_change_and_disconnect(self):
        manager.add_proxies("socks5://exit.example:1080")
        exit_node, = manager.proxies()
        body = dict(id=exit_node["id"], relayId=self.choice["id"])
        env = self.root / "demo"
        (env / "conf").mkdir(parents=True)
        (env / "meta.env").touch()
        (env / "profile.json").write_text(json.dumps(dict(proxyId=exit_node["id"])))
        conf = env / "conf/config.env"
        conf.write_text("PROXY_URL='socks5://exit.example:1080'\n")
        with patch.object(manager, "check_proxy", return_value={"ok": True, "mbps": 1.2}), \
                patch.object(manager, "running_names", return_value=(set(), "")):
            result = manager.test_proxy_edit(body)
            self.assertTrue(result["ok"])
            ticket = dict(body, testToken=result["testToken"])
            original = self.file.read_text()
            self.file.write_text("{}")
            self.assertFalse(manager.update_proxy(ticket)["ok"])
            self.file.write_text(original)
            self.assertTrue(manager.update_proxy(ticket)["ok"])
            self.assertEqual(manager.proxies()[0]["relayName"], "Example")
            route = nic.route(conf)
            self.assertIn(clash.SUFFIX, route["Relay"])
            self.assertNotIn(self.node["uuid"], conf.read_text() + (self.root / "proxies.json").read_text())
            nic.prepare(env, self.root / "_files/demo", False)
            self.assertNotIn(clash.SUFFIX, (env / "guest/config.env").read_text())
            self.file.write_text(json.dumps({"proxies":[dict(self.node, port=444)]}))
            with self.assertRaises(ValueError), clash.gateway(route):
                self.fail("A changed node must not silently replace the selected one")
            self.assertIsNone(manager.clash_source("proxy", exit_node["id"]))
            self.assertTrue(manager.update_proxy(dict(id=body["id"], relayId="",
                testToken=manager.test_proxy_edit(dict(id=body["id"], relayId=""))["testToken"]))["ok"])
            self.assertFalse(nic.route(conf)["Relay"])

    def test_missing_node_never_dials_exit(self):
        ref = clash.reference(self.choice["id"])
        self.file.unlink()
        with patch.object(manager, "_tunnel") as dial:
            result = manager.check_proxy({"host":"exit.invalid", "port":1080, "relay":ref})
            self.assertFalse(result["ok"])
            dial.assert_not_called()
