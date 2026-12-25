"""Chrome preparation and refusal to silently substitute Firefox."""
import hashlib
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "manager"))
import cbox_manager as m


class VMChrome(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.conf = self.root / "demo/conf/config.env"
        self.conf.parent.mkdir(parents=True)
        self.conf.write_text("BROWSER='chrome'\nAUTOSTART_BROWSER=0\n")
        self.job = {"env": "demo", "kind": "restart", "state": "queued", "lines": [], "code": None}
        self.enterContext(patch.multiple(m, BASE=str(self.root), FAKE=False, IS_WSL=False))
        self.enterContext(patch.object(m, "runtime", return_value="vm"))
        self.enterContext(patch.object(m, "rt_bin", return_value="docker"))
        self.inspect = self.enterContext(patch.object(m.subprocess, "run"))
        self.inspect.return_value = subprocess.CompletedProcess([], 1, stderr=b"No such image")
        self.base = self.enterContext(patch.object(m.subprocess, "check_output",
            return_value="amd64 [sha256:60ab113891fd9625c2b87987e531b318df88592c0c26a84bee2f7122445e61f1]"))
        self.policy = ROOT / "tools" / m._CHROME_PROFILE[0]
        self.download = self.enterContext(patch.object(m, "_verified_download", return_value=self.policy))
        self.layer = self.enterContext(patch.object(m, "_chrome_layer"))

    def test_mismatch_prompts_before_restart(self):
        with patch.object(m, "rt_exec", return_value=(26, "private")) as execute:
            result = m.prepare_browser("demo")
            self.assertFalse(result["ok"])
            self.assertTrue(result["installChrome"])
            self.assertNotIn("private", str(result))
            self.assertEqual(execute.call_args.args[1][3], "chrome")
        self.inspect.assert_not_called()
        self.download.assert_not_called()

    def test_official_layer_and_reuse(self):
        self.assertEqual(len(self.policy.read_bytes()), m._CHROME_PROFILE[1])
        self.assertEqual(hashlib.sha256(self.policy.read_bytes()).hexdigest(), m._CHROME_PROFILE[2])
        m.ensure_vm_chrome(self.job)
        self.assertIn("{{.RootFS.Layers}}", self.base.call_args.args[0][-2])
        self.assertEqual(self.download.call_count, 5)
        self.assertEqual((self.root / "_chrome/demo.json").read_bytes(), self.policy.read_bytes())
        self.inspect.return_value = subprocess.CompletedProcess([], 0)
        m.ensure_vm_chrome(self.job)
        self.layer.assert_called_once()
        self.assertEqual(self.download.call_count, 5)

    def test_firefox_never_installs_chrome(self):
        self.conf.write_text("BROWSER=firefox\n")
        m.ensure_vm_chrome(self.job)
        self.inspect.assert_not_called()
        self.download.assert_not_called()

    def test_failed_verification_does_not_restart_guest(self):
        self.layer.side_effect = RuntimeError("failed")
        with patch.object(m, "vm_ensure_image", return_value=True), patch.object(m.subprocess, "Popen") as restart:
            m._run_job(self.job)
            restart.assert_not_called()
        self.assertEqual(self.job["state"], "failed")
        self.assertFalse((self.root / "_chrome/demo.json").exists())

    def test_cancel_before_install(self):
        self.job["cancelRequested"] = True
        with self.assertRaises(m._DownloadCancelled):
            m.ensure_vm_chrome(self.job)
        self.assertFalse(self.job["downloading"])
        self.layer.assert_not_called()

    def test_custom_image_untouched(self):
        self.base.return_value = "amd64 [sha256:custom]"
        with self.assertRaisesRegex(RuntimeError, "自定义镜像"):
            m.ensure_vm_chrome(self.job)
        self.download.assert_not_called()
