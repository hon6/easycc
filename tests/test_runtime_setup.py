"""First-run runtime setup, without installing packages or starting a VM on the test host."""
from pathlib import Path
import os
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "manager"))
import cbox_manager as manager


class RuntimeSetupTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.enterContext(patch.multiple(manager, BASE=tmp.name, FAKE=False, IS_WSL=False, IS_MAC=False,
                                         _jobs={}, _state_cache={"t": 0}))
        self.job = {"kind": "runtime-setup", "arg": "check", "lines": [], "env": ""}

    def test_first_run_and_success_marker(self):
        self.assertTrue(manager.runtime_intro()["first"])
        with patch.object(manager, "env_names", return_value=["existing"]):
            self.assertFalse(manager.runtime_intro()["first"])
        with patch.object(manager, "runtime", return_value="docker"), \
             patch.object(manager, "running_names", return_value=(set(), "")), \
             patch.object(manager, "_setup_command") as run:
            manager._run_job(self.job)
            run.assert_not_called()
        self.assertEqual(self.job["state"], "done")
        self.assertEqual(self.job["step"], 4)
        self.assertFalse(manager.runtime_intro()["first"])

    def test_windows_waits_for_service_before_completing(self):
        self.job["arg"] = "wsl"
        manager.IS_WSL = True
        down = (set(), "Cannot connect to the Docker daemon at unix:///var/run/docker.sock")
        with patch.object(manager, "runtime", return_value="docker"), \
             patch.object(manager, "running_names", side_effect=[down, down, (set(), "")]), \
             patch.object(manager.time, "sleep") as sleep, \
             patch.object(manager, "_setup_command", return_value=0) as run:
            self.assertEqual(manager.runtime_plan("docker", down[1])["command"], "")
            manager._run_job(self.job)
            run.assert_called_once_with(self.job, ["/sbin/easycc-wsl-boot"], 20)
            sleep.assert_called_once_with(1)
        self.assertEqual(self.job["state"], "done")

    def test_linux_install_needs_explicit_action_and_verification(self):
        def available(path, flags):
            return path in ("/usr/bin/apt-get", "/usr/bin/pkexec")

        with patch.object(os, "access", side_effect=available), \
             patch.object(manager, "runtime", return_value=""), \
             patch.object(manager, "running_names", return_value=(set(), "missing")), \
             patch.object(manager, "_setup_command", return_value=0) as run:
            self.assertEqual(manager.runtime_plan("", "missing")["action"], "install")
            self.assertEqual(manager._setup_runtime(self.job), 1)
            run.assert_not_called()
            self.job["arg"] = "install"
            manager._run_job(self.job)
            self.assertEqual(run.call_args.args[1], ["/usr/bin/pkexec", "/usr/bin/apt-get", "install",
                                                    "-y", "--no-remove", "podman"])
        self.assertEqual(self.job["state"], "failed")
        self.assertTrue(manager.runtime_intro()["first"])

    def test_linux_manual_fallback_and_permission_denied(self):
        with patch.object(os, "access", side_effect=lambda path, flags: path == "/usr/bin/dnf"):
            plan = manager.runtime_plan("", "missing")
            self.assertEqual(plan["action"], "check")
            self.assertEqual(plan["command"], "sudo dnf install -y podman")
        self.assertEqual(manager.runtime_plan("docker", "permission denied /var/run/docker.sock")["command"], "")

    def test_stopped_mac_vm_is_not_ready(self):
        manager.IS_MAC = True
        self.job["arg"] = "vm"
        with patch.object(manager, "runtime", return_value="vm"), \
             patch.object(manager, "vm_up", return_value=False), \
             patch.object(manager, "running_names", return_value=(set(), "")), \
             patch.object(manager, "_setup_command", return_value=0) as run:
            manager._run_job(self.job)
            self.assertEqual(run.call_args.args[1], ["bash", manager.CLI, "vm", "start"])
        self.assertEqual(self.job["state"], "failed")
        self.assertTrue(manager.runtime_intro()["first"])

    def test_resume_only_one_setup_job(self):
        with patch.object(manager.threading, "Thread") as thread:
            first = manager.start_job("runtime-setup", arg="check")
            self.assertEqual(first, manager.start_job("runtime-setup", arg="check"))
            self.assertEqual(first, manager.runtime_intro()["job"])
            thread.assert_called_once()

    def test_collect_output(self):
        code = manager._setup_command(self.job, [sys.executable, "-c", "print('progress'); exit(1)"], 5)
        self.assertEqual(code, 1)
        self.assertEqual(self.job["lines"], ["progress"])
