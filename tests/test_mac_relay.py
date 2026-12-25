"""macOS subscription rules, inline providers, and compatibility with the bundled CLI."""
from pathlib import Path
import json
import os
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "manager"))
import cbox_clash as clash
import cbox_manager as manager


class MacRelay(unittest.TestCase):
    def setUp(self):
        tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.root = tmp / "Mac user's files"
        self.root.mkdir()
        self.enterContext(patch.dict(os.environ, HOME=str(tmp), EASYCC_WSL="0"))
        self.enterContext(patch.object(clash, "clash_dirs", return_value=[self.root]))
        self.enterContext(patch.object(sys, "platform", "darwin"))
        self.node = {"name": "Washington", "type": "anytls", "server": "w.relay.test",
                     "port": 443, "password": "private"}
        self.cfg = self.root / "clash-verge.yaml"
        self.policy = {"+.relay.test": ["https://resolver.example/dns-query/personal#skip-cert-verify=true"]}

    def test_verge_dns_only_matches_selected_domain_and_active_profile(self):
        self.cfg.write_text(json.dumps({"proxies":[self.node]}))
        (self.root / "profiles").mkdir()
        (self.root / "profiles.yaml").write_text("current: one\nitems: [{uid: one, file: a.yaml}, {uid: two, file: b.yaml}]")
        (self.root / "profiles/a.yaml").write_text(json.dumps({"dns":{
            "nameserver-policy":dict(self.policy, **{"other.example":["9.9.9.9"]}), "listen":"0.0.0.0:53"}}))
        (self.root / "profiles/b.yaml").write_text('dns: {nameserver: [1.1.1.1]}')
        cfg = clash.config(self.node, 9000, "u","p")
        self.assertEqual(cfg["dns"]["proxy-server-nameserver-policy"],self.policy)
        self.assertNotIn("listen", cfg["dns"])
        self.assertNotIn("dns",clash.config(dict(self.node,server="notrelay.test"),9000,"u","p"))
        self.assertNotIn("dns",clash.config(dict(self.node,server="8.8.8.8"),9000,"u","p"))
        self.assertNotIn("personal",str(clash.options()))

    def test_local_inline_group_proxies_use_same_policy(self):
        self.cfg.write_text(json.dumps({"proxy-providers":{
            "group":{"type":"inline","payload":[self.node,dict(self.node,type="mieru",name="Second")]},
            "external":{"type":"http","payload":[dict(self.node,name="skip")]},
            "file":{"type":"file","path":"other.yaml"},
            "overridden":{"type":"inline","override":{"udp":False},"payload":[dict(self.node,name="skip")]}},
            "dns":{"proxy-server-nameserver-policy":self.policy, "nameserver":["system"]}}))
        self.assertEqual([n["name"] for n in clash.nodes().values()],["Washington","Second"])
        self.assertEqual(clash.config(self.node,1234,"u","p")["dns"]["proxy-server-nameserver-policy"],self.policy)

    def test_forwarder_requires_verified_patch_and_other_cli_calls_pass_through(self):
        with patch.object(manager.updates,"STORE",self.root),patch.object(manager,"HERE",str(self.root)):
            path=manager._mac_forwarder_python()
        fwd=self.root / "cbox_portfwd.py"
        fwd.write_text('raise AssertionError("must not run")')
        (self.root / "cbox_updates.py").write_text('def state(): return {"active":1}\ndef validate_saved(s): raise ValueError("invalid signature")')
        r=subprocess.run([path,"-I","-B",str(fwd)],capture_output=True)
        self.assertNotEqual(r.returncode,0)
        self.assertIn(b"invalid signature",r.stderr)
        self.assertNotIn(b"must not run",r.stderr)
        self.assertEqual(subprocess.check_output([path,"-I","-B","-c","print(42)"]),b"42\n")
