"""Mirror state across a bundled Mac VM's imports and idle shutdowns."""
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "manager"))
import cbox_manager as m


class MacImageTest(unittest.TestCase):
    def setUp(self):
        d = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.multiple(m, BASE=str(d), VM_DIR=str(d), FAKE=False, IS_WSL=False, _jobs={}))
        self.enterContext(patch.object(m, "runtime", return_value="vm"))
        self.enterContext(patch.object(m, "rt_bin", return_value="docker"))
        self.enterContext(patch.object(m, "running_names", return_value=(set(), "")))
        self.up = self.enterContext(patch.object(m, "vm_up", return_value=True))
        self.enterContext(patch.object(m.platform, "platform", return_value="macOS"))
        self.inspect = self.enterContext(patch.object(m.subprocess, "run"))
        self.download = self.enterContext(patch.object(m, "_base_download"))
        self.command = self.enterContext(patch.object(m, "_setup_command", return_value=0))
        self.ok = subprocess.CompletedProcess([], 0, stderr=b"")
        self.missing = subprocess.CompletedProcess([], 1, stderr=b"Error: No such image: easycc:latest")
        self.disk = d / "data.img"
        self.disk.touch()
        self.job = dict(id="demo", kind="build", env="", state="queued", lines=[], arg="", code=None)

    def test_old_disk_unknown_until_verified_and_survives_sleep(self):
        self.up.return_value = False
        self.assertIsNone(m.system_info()["image"])
        self.inspect.assert_not_called()
        self.up.return_value = True
        self.inspect.return_value = self.ok
        m._run_job(self.job)
        self.assertEqual(self.job["state"], "done")
        self.download.assert_not_called()
        self.command.assert_not_called()
        self.up.return_value = False
        self.assertIs(m.system_info()["image"], True)
        self.disk.rename(self.disk.with_suffix(".old"))
        self.assertIs(m.system_info()["image"], False)
        self.disk.touch()
        self.assertIsNone(m.system_info()["image"])

    def test_no_green_check_until_import_tag_is_confirmed(self):
        self.inspect.return_value = self.missing
        m._run_job(self.job)
        self.assertEqual(self.job["state"], "failed")
        self.download.assert_called_once()
        self.command.assert_called_once()
        self.assertIn("easycc:latest", self.job["lines"][-1])
        self.up.return_value = False
        self.assertIsNone(m.system_info()["image"])

    def test_successful_import_rechecked_and_stale_marker_invalidated(self):
        self.inspect.side_effect = [self.missing, self.ok, self.missing]
        m._run_job(self.job)
        self.assertEqual(self.job["state"], "done")
        self.up.return_value = False
        self.assertIs(m.system_info()["image"], True)
        self.up.return_value = True
        self.assertIs(m.system_info()["image"], False)
        self.up.return_value = False
        self.assertIsNone(m.system_info()["image"])

    def test_unavailable_daemon_does_not_trigger_import(self):
        self.inspect.side_effect = [subprocess.TimeoutExpired([], 10),
                                    subprocess.CompletedProcess([], 1, stderr=b"Cannot connect")]
        self.assertIsNone(m.system_info()["image"])
        m._run_job(self.job)
        self.assertEqual(self.job["state"], "failed")
        self.download.assert_not_called()
        self.command.assert_not_called()

    def test_first_start_download_is_shared_and_cancellable(self):
        self.job["kind"] = "start"
        m._jobs["demo"] = self.job
        self.inspect.return_value = self.missing

        def cancel(job):
            self.assertEqual(m.start_job("build"), "demo")
            self.assertTrue(m.cancel_job("demo")["ok"])

        self.download.side_effect = cancel
        m._run_job(self.job)
        self.assertEqual(self.job["state"], "cancelled")
        self.command.assert_not_called()
