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


class WindowsClashTests(unittest.TestCase):
    def setUp(self):
        import os
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        env = {"HOME": t.name, "EASYCC_WSL": "1", "EASYCC_HOME": t.name + "/用户 A/.easycc",
               "EASYCC_WINDOWS_APPDATA": ""}
        self.enterContext(patch.dict(os.environ, env))
        self.enterContext(patch.object(clash, "WSL_CORE", t.name + "/missing"))
        self.directory = Path(t.name) / "用户 A/AppData/Roaming" / clash.VERGE_DIR
        self.directory.mkdir(parents=True)
        self.file = self.directory / "clash-verge.yaml"
        self.data = 'proxies:\n- {name: 节点, type: anytls, server: example.invalid, port: 443, password: secret}\n'

    def test_windows_discovery_without_core(self):
        self.file.write_text(self.data, encoding="utf-8-sig")
        result = clash.options()
        self.assertTrue(result["needsCore"])
        self.assertEqual(result["nodes"][0]["type"], "anytls")
        self.assertNotIn("secret", json.dumps(result))
        self.assertNotIn("example.invalid", json.dumps(result))

    def test_saved_choice_and_expiry_are_scoped_to_current_subscription(self):
        self.file.write_text(self.data)
        index = self.directory / "profiles.yaml"
        index.write_text("""current: active
items:
- uid: other
  selected: [{now: hidden}]
- uid: active
  url: https://private.invalid
  selected: [{name: private, now: 节点}, {now: unmatched}]
  extra: {expire: 1750000000}
""")
        result = clash.options()
        self.assertEqual(result["selected"], [result["nodes"][0]["id"]])
        self.assertEqual(result["expiredAt"], 1750000000)
        self.assertNotIn("private", str(result))
        self.assertNotIn("unmatched", str(result))
        index.write_text("current: active\nitems: [{uid: active, extra: {expire: 0}}]")
        self.assertNotIn("expiredAt", clash.options())
        self.assertFalse(clash.options()["selected"])

    def test_legacy_launcher_keeps_single_node_and_concurrent_tcp(self):
        import os
        import subprocess
        root = clash._component_dir()
        root.mkdir(parents=True)
        cfg = clash.config(dict(name="example"), 1080, "a", "b")
        self.assertTrue(cfg.pop("tcp-concurrent"))
        path = self.directory / "test.json"
        path.write_text(json.dumps(cfg))
        (root / "mihomo").write_text('#!/bin/sh\ntest "$QUIC_GO_DISABLE_GSO" = 1 && test "$QUIC_GO_DISABLE_ECN" = 1\n')
        os.chmod(root / "mihomo", 0o700)
        subprocess.run([clash._legacy_bin(root) / "mihomo", "-f", path], check=True)
        self.assertEqual(json.loads(path.read_text()), dict(cfg, **{"tcp-concurrent": True}))

    def test_windows_resolver_settings_only_for_node(self):
        self.file.write_text(self.data + """dns:
  enable: true
  listen: 0.0.0.0:53
  enhanced-mode: fake-ip
  nameserver: [8.8.8.8]
  proxy-server-nameserver: [https://dns.example.org/dns-query, 1.1.1.1, 127.0.0.1, 'tls://server.invalid#other', 'https://user:token@host/dns-query']
""")
        cfg = clash.config(next(iter(clash.nodes().values())), 1080, "a", "b")
        self.assertEqual(cfg["dns"]["proxy-server-nameserver"], ["https://dns.example.org/dns-query", "1.1.1.1"])
        self.assertNotIn("listen", cfg["dns"])
        self.assertEqual(cfg["dns"]["nameserver"], ["system"])
        self.assertEqual(cfg["rules"], ["MATCH,EASYCC_NODE"])
        self.assertNotIn("token", str(cfg))

    def test_active_subscription_policies_reach_gateway_and_manager(self):
        import subprocess
        self.file.write_text(self.data + "dns: {enable: false}\n")
        folder = self.directory / "profiles"
        folder.mkdir()
        index = self.directory / "profiles.yaml"
        index.write_text("current: one\nitems: [{uid: one, file: active.yaml}, {uid: two, file: other.yaml}]")
        (folder / "active.yaml").write_text(self.data + """dns:
  enable: true
  listen: 0.0.0.0:53
  enhanced-mode: fake-ip
  default-nameserver: [1.1.1.1, 127.0.0.1]
  nameserver: [9.9.9.9]
  nameserver-policy:
    '+.invalid,other.test': '8.8.8.8:5353'
    'example.invalid': 1.0.0.1
    'geosite:cn': 8.8.4.4
  proxy-server-nameserver-policy:
    'EXAMPLE.INVALID': [https://resolver.example/dns-query, 'tls://1.1.1.1:853']
""")
        (folder / "other.yaml").write_text("dns: {enable: true, nameserver: [8.8.4.4]}")
        node = next(iter(clash.nodes().values()))
        cfg = clash.config(node, 1080, "a", "b")
        dns = cfg.pop("dns")
        expected = {"+.invalid": ["8.8.8.8:5353"], "example.invalid": [
            "https://resolver.example/dns-query", "tls://1.1.1.1:853"]}
        self.assertEqual(dns["proxy-server-nameserver-policy"], expected)
        self.assertEqual(dns["default-nameserver"], ["1.1.1.1"])
        self.assertEqual(dns["nameserver"], ["system"])
        self.assertEqual(dns["proxy-server-nameserver"], ["9.9.9.9"])
        self.assertNotIn("listen", dns)
        self.assertNotIn("fake-ip", str(dns))
        self.assertNotIn("8.8.4.4", str(dns))
        self.assertNotIn("resolver.example", str(clash.options()))
        root = clash._component_dir()
        root.mkdir(parents=True, exist_ok=True)
        (root / "mihomo").write_text("#!/bin/sh\nexit 0\n")
        (root / "mihomo").chmod(0o700)
        path = self.directory / "legacy.json"
        path.write_text(json.dumps(cfg))
        subprocess.run([clash._legacy_bin(root) / "mihomo", "-f", path], check=True)
        legacy = json.loads(path.read_text())["dns"]
        for pattern, value in expected.items():
            self.assertEqual(legacy["proxy-server-nameserver-policy"][pattern], value)
        self.assertEqual(clash.config(node, 1080, "a", "b", node_doh=True)["dns"], clash._DOH)
        index.write_text("current: two\nitems: [{uid: two, file: other.yaml}]")
        self.assertNotIn("proxy-server-nameserver-policy", clash._node_dns(node["server"]))

    def test_dns_policy_matches_label_boundaries_and_rejects_untrusted_values(self):
        self.file.write_text(self.data + """dns:
  nameserver-policy:
    '+.example.org': 'tcp://1.1.1.1:5553'
    '*.example.org': ['tls://resolver.example', 'https://user:token@dns.example/dns-query']
    '.example.org': '8.8.8.8'
    'other.example.org': ['127.0.0.1', '10.0.0.1', '1.1.1.1:99999', 'https://x.invalid/dns-query#group']
""")
        def rules(host):
            return clash._node_dns(host).get("proxy-server-nameserver-policy", {})
        self.assertEqual(rules("example.org"), {"+.example.org": ["tcp://1.1.1.1:5553"]})
        self.assertEqual(rules("badexample.org"), {})
        self.assertEqual(set(rules("a.b.example.org")), {"+.example.org", ".example.org"})
        one = rules("OTHER.Example.org.")
        self.assertEqual(one["*.example.org"], ["tls://resolver.example"])
        self.assertNotIn("other.example.org", one)
        self.assertNotIn("token", str(one))
        self.assertEqual(clash._node_dns("one.example.org")["proxy-server-nameserver"], ["system"])

    def test_private_doh_ids_are_scoped_to_the_matched_rule(self):
        urls = ["https://%s:2096/dns-query/test-only-opaque-id#skip-cert-verify=true" % host
                for host in ("resolver.example", "1.1.1.1", "other.example", "8.8.8.8")]
        node = dict(name="Example", type="hysteria2", server="one.relay.test", port=443, password="test")
        self.file.write_text(json.dumps({"proxies": [node], "dns": {"nameserver-policy": {
            "+.relay.test": urls + ["https://invalid.example/dns-query#other"],
            "+.elsewhere.test": ["https://resolver.example/dns-query/different-id"]}}}))
        cfg = clash.config(node, 1080, "a", "b")
        self.assertEqual(cfg["dns"]["proxy-server-nameserver-policy"], {"+.relay.test": urls})
        self.assertNotIn("skip-cert-verify", cfg["proxies"][0])
        self.assertEqual(clash._resolvers(urls), [])
        self.assertNotIn("opaque-id", str(clash.options()))
        root = clash._component_dir()
        root.mkdir(parents=True, exist_ok=True)
        (root / "mihomo").touch(mode=0o700)
        launcher = clash._legacy_bin(root) / "mihomo"
        self.assertNotIn("opaque-id", launcher.read_text())
        self.assertFalse((launcher.parent / "dns.json").exists())
        key = next(iter(clash.nodes()))
        def launch():
            with patch.object(clash, "ready", return_value=True), patch.object(clash.subprocess, "Popen") as popen:
                popen.return_value.poll.return_value = None
                with clash.activate(clash.reference(key)["host"]):
                    return {"ok": True}
        lines = str(clash.traced("9"*32, launch, "test")["trace"])
        self.assertIn("4 个解析器", lines)
        self.assertIn("跳过证书校验", lines)
        for private in ("opaque-id", "relay.test", "resolver.example", "1.1.1.1"):
            self.assertNotIn(private, lines)

    def test_node_doh_requires_matching_full_test_and_is_used_by_legacy_launcher(self):
        import subprocess
        self.file.write_text(self.data)
        node_id, = clash.nodes()
        node = clash.nodes()[node_id]
        root = clash._component_dir()
        root.mkdir(parents=True)
        (root / "mihomo").write_text("#!/bin/sh\nexit 0\n")
        (root / "mihomo").chmod(0o700)
        self.assertFalse(clash.options()["nodes"][0]["nodeDoh"])
        self.assertFalse(clash.can_set_dns(dict(node, server="127.0.0.1")))
        cfg = clash.config(node, 1080, "user", "pass", node_doh=True)
        self.assertEqual(cfg["dns"]["proxy-server-nameserver"], ["https://223.5.5.5/dns-query"])
        self.assertEqual(cfg["dns"]["nameserver"], ["system"])
        self.assertNotIn("listen", cfg["dns"])
        self.assertFalse(clash.dns_marker(node).exists())
        with patch.object(manager, "BASE", str(self.directory)), patch.object(manager, "check_proxy",
                return_value={"ok": True, "mbps": 2}) as check:
            manager.add_proxies("socks5://exit.example:1080")
            body = dict(id=manager.proxies()[0]["id"], relayId=node_id, nodeDoh=True)
            ticket = manager.test_proxy_edit(body)["testToken"]
            self.assertTrue(check.call_args.args[0]["nodeDoh"])
            self.assertFalse(manager.update_proxy(dict(body, testToken=ticket, nodeDoh=False))["ok"])
            self.assertFalse(clash.dns_marker(node).exists())
            ticket = manager.test_proxy_edit(body)["testToken"]
            self.assertTrue(manager.update_proxy(dict(body, testToken=ticket))["ok"])
            self.assertTrue(clash.options()["nodes"][0]["nodeDoh"])
            self.assertFalse(clash.dns_marker(dict(node, port=444)).exists())
            path = self.directory / "test.json"
            legacy = dict(cfg)
            del legacy["dns"]
            path.write_text(json.dumps(legacy))
            subprocess.run([clash._legacy_bin(root) / "mihomo", "-f", path], check=True)
            self.assertEqual(json.loads(path.read_text())["dns"], cfg["dns"])
            body["nodeDoh"] = False
            path.write_text(json.dumps(clash.config(node, 1080, "user", "pass", node_doh=False)))
            subprocess.run([clash._legacy_bin(root) / "mihomo", "-f", path], check=True)
            self.assertFalse(json.loads(path.read_text())["dns"]["enable"])
            ticket = manager.test_proxy_edit(body)["testToken"]
            self.assertTrue(manager.update_proxy(dict(body, testToken=ticket))["changed"])
            self.assertFalse(clash.dns_marker(node).exists())

    def test_only_selected_profile(self):
        profiles = self.directory / "profiles"
        profiles.mkdir()
        (profiles / "other.yaml").write_text(self.data)
        index = self.directory / "profiles.yaml"
        index.write_text("current: one\nitems:\n- {uid: one, file: R123.yaml}\n- {uid: two, file: other.yaml}")
        self.assertEqual(clash.nodes(), {})
        (profiles / "R123.yaml").write_text(self.data)
        self.file.write_text("proxies: []")
        self.assertEqual(len(clash.nodes()), 1)
        index.write_text("current: one\nitems:\n- {uid: one, file: ../other.yaml}")
        self.assertEqual(clash.nodes(), {})

    def test_bad_component_is_not_installed(self):
        import io
        self.file.write_text(self.data)
        with patch.object(clash.http.client, "HTTPSConnection") as connection:
            data = io.BytesIO(b"unexpected")
            data.status = 200
            connection.return_value.getresponse.return_value = data
            self.assertFalse(clash.install_component()["ok"])
        self.assertIsNone(clash.core())

    def test_existing_configuration_not_overwritten(self):
        self.file.write_text(self.data)
        path = Path.home() / ".local/share" / clash.VERGE_DIR / "clash-verge.yaml"
        path.parent.mkdir(parents=True)
        path.write_text("original")
        with self.assertRaises(ValueError):
            clash._legacy_link()
        self.assertEqual(path.read_text(), "original")


class RelayHandshakeTests(unittest.TestCase):
    def test_standalone_relay_test_never_issues_save_ticket(self):
        relay = {"host":"127.0.0.1","type":"socks5","port":1090}
        key = "clash:" + "f" * 32
        with patch.object(clash, "activate") as activate, patch.object(manager, "_verify_https") as tls:
            self.assertFalse(manager.test_relay("")["ok"])
            self.assertFalse(manager.test_relay(None)["ok"])
            activate.assert_not_called()
            activate.return_value.__enter__.return_value = (None, None)
            self.assertFalse(manager.test_relay(key)["ok"])
            tls.assert_not_called()
            activate.return_value.__enter__.return_value = (relay, unittest.mock.Mock(relay_error=""))
            result = manager.test_relay(key)
            self.assertTrue(result["ok"])
            self.assertNotIn("testToken", result)
            tls.assert_called_once_with(relay, activate.return_value.__enter__.return_value[1])
            tls.side_effect = TimeoutError("sensitive")
            result = manager.test_relay(key)
            self.assertFalse(result["ok"])
            self.assertNotIn("sensitive", str(result))

    def test_tls_retries_only_through_same_tunnel(self):
        import ssl
        route = {"host":"exit.invalid", "relay":{"host":"relay.invalid"}}
        with patch.object(manager, "_tunnel") as tunnel, patch.object(ssl, "create_default_context") as tls:
            tunnel.side_effect = [TimeoutError(), (unittest.mock.MagicMock(), 1)]
            manager._verify_https(route)
            self.assertEqual(tunnel.call_args_list, [
                unittest.mock.call(route, host, 443, timeout=7) for host in ("www.gstatic.com", "1.1.1.1")])
            self.assertEqual(tls.return_value.wrap_socket.call_args.kwargs["server_hostname"], "1.1.1.1")
            tunnel.reset_mock()
            tunnel.side_effect = None
            tunnel.return_value = (unittest.mock.MagicMock(), 1)
            tls.return_value.wrap_socket.side_effect = ssl.SSLCertVerificationError()
            with self.assertRaises(ssl.SSLCertVerificationError):
                manager._verify_https(route)
            tunnel.assert_called_once()

    def test_kernel_dial_timeout_stops_speed_and_tls_retries(self):
        worker = unittest.mock.Mock(relay_error=clash._diagnosis(
            "dial EASYCC_NODE error: dial tcp private:1234: i/o timeout", "anytls"))
        self.assertIn("TCP 拨号超时", worker.relay_error)
        with patch.object(manager, "FAKE", False), patch.object(manager, "_tunnel", side_effect=TimeoutError) as dial:
            result = manager._check_proxy({}, worker)
            self.assertEqual(result["error"], worker.relay_error)
            self.assertFalse(result["ok"])
            dial.assert_called_once()
            dial.reset_mock()
            with self.assertRaises(TimeoutError):
                manager._verify_https({}, worker)
            dial.assert_called_once()

    def test_literal_address_matches_gateway(self):
        self.assertEqual(manager._socks_address("192.0.2.8"), bytes([1, 192, 0, 2, 8]))
        self.assertEqual(manager._socks_address("::1"), bytes([4]) + bytes(15) + bytes([1]))
        self.assertEqual(manager._socks_address("example.org"), b"\x03\x0bexample.org")

    def test_redact_relay_errors(self):
        for code, hint in [("authentication failed", "认证失败"), ("dns resolve failed", "域名解析"),
                           ("context deadline exceeded", "超时"), ("x509: invalid", "证书")]:
            reason = clash._diagnosis("dial EASYCC_NODE secret error: " + code, "hysteria2")
            self.assertIn(hint, reason)
            self.assertNotIn("secret", reason)

    def test_broken_exit_does_not_dial_direct(self):
        px = {"host":"192.0.2.8","port":3000,"relay":{"host":"127.0.0.1","port":1090}}
        with patch.object(manager.socket, "create_connection") as connect:
            conn = connect.return_value
            conn.recv.side_effect = [bytes([5, 0]), bytes([5, 0, 0, 1]), bytes(6), b""]
            with self.assertRaisesRegex(ConnectionError, "中转到落地"):
                manager._tunnel(px, "example.org", 443)
            connect.assert_called_once_with(("127.0.0.1", 1090), timeout=10)
            conn.close.assert_called_once()


class ConnectionLogTests(unittest.TestCase):
    def test_warning_is_reduced_to_stage_and_error(self):
        line = ("[TCP] dial EASYCC_NODE (match Match/) 127.0.0.1:3000 --> private.example "
                "error: dial tcp 198.18.4.3:8080: secret123: i/o timeout")
        tag = clash._kernel_tag(line)
        self.assertIn("i/o timeout", tag)
        self.assertIn("Fake-IP", tag)
        for private in ("127.0.0.1", "198.18.4.3", "8080", "secret", "private.example"):
            self.assertNotIn(private, tag)
        self.assertEqual(clash._kernel_tag("private message"), "")

    def test_trace_can_be_polled_and_expires(self):
        key = "5" * 32
        def action():
            clash.trace("等待握手")
            self.assertIn("等待握手", clash.trace_lines(key)[-1])
            self.assertFalse(clash.trace_lines("6" * 32))
            return {"ok": False, "message": "secret"}
        result = clash.traced(key, action, "test")
        self.assertEqual(result["trace"], clash.trace_lines(key))
        self.assertNotIn("secret", str(result["trace"]))
        with patch.object(clash.time, "monotonic", return_value=float("inf")):
            self.assertEqual(clash.trace_lines(key), [])

    def test_landing_general_failure_is_not_a_relay_or_auth_error(self):
        route = {"host":"private.example","port":1080,"user":"account","pass":"secret",
                 "relay":{"host":"127.0.0.1","port":12222}}
        def action():
            with patch.object(manager.socket, "create_connection") as dial:
                dial.return_value.recv.side_effect = [b"\x05\x00", b"\x05\x00\x00\x01", bytes(6),
                                                       b"\x05\x02", b"\x01\x00", b"\x05\x01\x00\x01"]
                with self.assertRaisesRegex(ValueError, "落地到目标.*错误码 1"):
                    manager._tunnel(route, "target.example", 443)
                dial.assert_called_once()
            return {"ok":False}
        logs = str(clash.traced("3"*32, action, "test")["trace"])
        self.assertIn("落地到目标 · SOCKS5 服务器通用故障（错误码 1）", logs)
        self.assertNotIn("secret", logs)

    def test_trace_separates_relay_and_landing_and_redacts_password(self):
        route = {"host":"private.example","port":1080,"user":"account","pass":"secret",
                 "relay":{"host":"127.0.0.1","port":12222}}
        def action():
            with patch.object(manager.socket, "create_connection") as dial:
                dial.return_value.recv.side_effect = [b"\x05\x00", b"\x05\x00\x00\x01", bytes(6),
                                                       b"\x05\x02", b"\x01\x01"]
                with self.assertRaises(ValueError):
                    manager._tunnel(route, "target.example", 443)
                dial.assert_called_once()
            return {"ok": False}
        log = "\n".join(clash.traced("7"*32, action, "test")["trace"])
        self.assertIn("中转入口", log)
        self.assertIn("中转到落地 · 用户名或密码错误", log)
        for word in ("account", "secret", "127.0.0.1", "private.example", "target.example"):
            self.assertNotIn(word, log)


class NativeRelayTests(unittest.TestCase):
    def setUp(self):
        import os
        d = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.dict(os.environ, {"EASYCC_WSL":"1","EASYCC_HOME":d+"/.easycc","HOME":d}))
        self.enterContext(patch.object(clash, "_legacy_link"))
        self.enterContext(patch.object(clash, "_native_ready", return_value=True))

    def test_activation_requires_probe(self):
        with patch.object(clash, "_probe_windows", return_value=False):
            self.assertFalse(clash.switch_native(True)["ok"])
            self.assertFalse(clash.native_enabled())

    def test_windows_mode_is_shared_with_forwarder(self):
        with patch.object(clash, "_probe_windows", return_value=True):
            self.assertTrue(clash.switch_native(True)["ok"])
        env = {}
        clash.forwarder_env(env)
        launcher = Path(clash.core())
        self.assertEqual(launcher.parent, Path(env["PATH"].split(":")[0]))
        self.assertIn("bridge.exe", launcher.read_text())
        self.assertNotIn('os.execv(root / "mihomo"', launcher.read_text())
        self.assertTrue(clash.switch_native(False)["ok"])
        self.assertFalse(clash.native_enabled())
