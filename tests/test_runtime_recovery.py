"""Exercise stale macOS launcher state and Windows Docker recovery without host changes."""
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "manager"))
import cbox_manager as m


class RuntimeRecovery(unittest.TestCase):
    def setUp(self):
        self.d = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.multiple(m, BASE=str(self.d), VM_DIR=str(self.d), FAKE=False, _jobs={},
                                         _state_cache={"t": 9}, _vm_idle_since=[1]))
        self.job = {"id": "demo", "lines": [], "kind": "start", "state": "running", "env": "demo"}

    def test_stale_pid_socket_and_crash(self):
        sock = self.enterContext(socket.socket(socket.AF_UNIX))
        sock.bind(str(self.d / "docker.sock"))
        pid = self.d / "vm.pid"
        pid.write_text(str(os.getpid()))
        self.assertTrue(m.vm_up())
        (self.d / "vm.log").write_text("Error(24) 'Too many open files'")
        with patch.object(m.os, "kill", side_effect=ProcessLookupError):
            self.assertFalse(m.vm_up())
            self.assertIn("文件描述符", m._vm_stopped_reason())
            with patch.object(m, "_setup_command", return_value=1) as launch, patch.object(m, "cli_env", return_value={}):
                self.assertFalse(m.vm_ensure_image(self.job))
                launch.assert_called_once()
        for invalid in ("", "0", "-1", "bad"):
            pid.write_text(invalid)
            self.assertFalse(m.vm_up())

    def test_launcher_soft_limit_and_quoted_cli_path(self):
        script = self.d / "test cli"
        script.write_text('echo "$* $(ulimit -Sn)"')
        with patch.object(m, "CLI", str(script)):
            for low, hard, want in [(256, 4096, 4096), (256, 8192, 8192), (9000, 9000, 9000)]:
                cmd = m._vm_start_args()
                cmd[2] = "ulimit -Sn %d; ulimit -Hn %d; " % (low, hard) + cmd[2]
                self.assertIn("vm start %d" % want, subprocess.check_output(cmd, text=True))

    def test_daemon_error_is_not_empty_vm(self):
        with patch.object(m, "runtime", return_value="vm"), patch.object(m, "vm_up", return_value=True), \
                patch.object(m, "running_names", return_value=(set(), "timeout")), patch.object(m.subprocess, "run") as run:
            m._vm_sleep_tick()
            run.assert_not_called()
            self.assertEqual(m._vm_idle_since[0], 0)

    def test_windows_recovers_then_reuses_image(self):
        up = subprocess.CompletedProcess([], 0)
        down = subprocess.CompletedProcess([], 1)
        with patch.object(m, "rt_bin", return_value="docker"), patch.object(m, "_setup_command", return_value=0) as boot, \
                patch.object(m.subprocess, "run", side_effect=[subprocess.TimeoutExpired([], 5), down, up, up]), \
                patch.object(m, "_download_for_import") as download, patch.object(m.time, "sleep"):
            m._wsl_image(self.job)
            boot.assert_called_once_with(self.job, ["/sbin/easycc-wsl-boot"], 20)
            download.assert_not_called()
            self.assertEqual(m._state_cache["t"], 0)
            self.assertFalse(self.job["waitingDocker"])

    def test_windows_timeout_and_unavailable_inspect_never_reimport(self):
        down = subprocess.CompletedProcess([], 1, stderr=b"daemon shutting down")
        with patch.object(m, "rt_bin", return_value="docker"), patch.object(m, "_setup_command", return_value=0), \
                patch.object(m.subprocess, "run", return_value=down) as probe, patch.object(m, "_wsl_log_tail") as log, \
                patch.object(m, "_download_for_import") as download:
            with patch.object(m.time, "monotonic", side_effect=[0,61]), self.assertRaisesRegex(RuntimeError, "超时"):
                m._wsl_image(self.job)
            log.assert_called_once()
            probe.side_effect = [subprocess.CompletedProcess([], 0), down]
            with self.assertRaisesRegex(RuntimeError, "状态无法确认"):
                m._wsl_image(self.job)
            download.assert_not_called()

    def test_cancel_during_docker_wait(self):
        m._jobs["demo"] = self.job
        def cancel(seconds):
            self.assertTrue(m.cancel_job("demo")["ok"])
        with patch.object(m, "_setup_command", return_value=0), patch.object(m.time, "sleep", side_effect=cancel), \
                patch.object(m.subprocess, "run", return_value=subprocess.CompletedProcess([], 1)), \
                self.assertRaises(m._DownloadCancelled):
            m._wsl_ready(self.job, "docker")
        self.assertFalse(self.job["waitingDocker"])

    def test_same_environment_start_once(self):
        with patch.object(m.threading.Thread, "start") as start:
            first = m.start_job("start", "demo")
            self.assertEqual(first, m.start_job("start", "demo"))
            start.assert_called_once()
            self.assertNotEqual(first, m.start_job("start", "other"))
