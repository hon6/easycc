"""Project drive mapping on Mac, native Linux and WSL."""
import csv
import sys
from unittest.mock import patch
import os
from pathlib import Path
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "manager"))
import project_drive as drive

CLI = (ROOT / "easycc").read_text()
INIT = (ROOT / "vm/guest/easycc-vm-init").read_text()


class ProjectDrive(unittest.TestCase):
    def test_mounts_are_required_and_must_have_distinct_devices(self):
        mount = INIT[INIT.index("mount_shares()"):INIT.index("if ! mount_shares")]
        script = """
mkdir() { :; }
mount() { echo "$*"; [ "$3" != "$fail" ]; }
stat() { if [ "$3" = /mnt/easycc ]; then echo 10; else echo "$device"; fi; }
""" + mount + "\nmount_shares"
        for fail, dev, ok in (("", "11", True), ("", "10", False), ("users", "11", False), ("projects", "11", False)):
            with self.subTest(fail=fail, dev=dev):
                r = subprocess.run(["sh", "-c", script], env=dict(os.environ, fail=fail, device=dev),
                                   capture_output=True, text=True)
                self.assertEqual(r.returncode == 0, ok)
                if ok:
                    self.assertEqual(r.stdout.splitlines(), ["-t virtiofs users /mnt/easycc",
                                                           "-t virtiofs projects /mnt/easycc-projects"])

    def test_old_vm_cannot_be_reused(self):
        d = Path(self.enterContext(tempfile.TemporaryDirectory()))
        for file in ("vm.pid", "isolated"):
            (d / file).write_text("1")
        version = "isolated=1 projects=1 sha=abc"
        (d / "VERSION").write_text(version)
        script = "vm_running() { return 0; }; die() { exit 1; };\n" + CLI[CLI.index("vm_start()"):CLI.index("need_rt()")] + "\nvm_start"
        for value, code in [("isolated=1 sha=old", 1), (version, 0)]:
            (d / "disk.version").write_text(value)
            self.assertEqual(subprocess.run(["bash", "-c", script], env=dict(os.environ, APP_VM=str(d), VMDIR=str(d))).returncode, code)

    def test_vm_and_native_sources(self):
        paths = CLI[CLI.index('  if [ "$VM" = 1 ]; then\n    proj='):CLI.index('  # 旧环境镜像离线更新')]
        args = CLI[CLI.index("  local runner="):CLI.index("  local args=(-d")]
        script = 'uname() { echo Linux; }; configure() {\n' + paths + args + '  printf "%s\\n" "${runner[@]}" "${mounts[@]}"\n}\nconfigure'
        for vm in ("0", "1"):
            result = subprocess.check_output(["bash", "-c", script], text=True, env=dict(
                os.environ, VM=vm, ident="abc", RT="docker", ROOT="/app", py="python3", proj="/data/my project", home="/home", guest="/config"))
            if vm == "1":
                self.assertIn("type=bind,src=/mnt/easycc-projects/abc-projects,dst=/projects", result)
                self.assertIn("type=bind,src=/mnt/easycc/abc-home,dst=/home/dev", result)
                self.assertNotIn("-v\n", result)
            else:
                self.assertIn("/app/manager/project_drive.py\n/data/my project\n/home\n", result)
                self.assertNotIn(":/projects", result)

    def test_existing_desktop_only_adds_shortcut_once(self):
        home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        (home / ".config/tint2").mkdir(parents=True)
        (home / ".config/tint2/home.rc").touch()
        (home / ".config/desktop-initialized").touch()
        script = (ROOT / "image/rootfs/usr/local/bin/cbox-desktop").read_text()
        script = script[script.index("mkdir -p"):script.index("pcmanfm --desktop &")]
        def start():
            subprocess.run(["sh", "-ec", script], env=dict(os.environ, HOME=str(home)), check=True)
        start()
        shortcut = home / "Desktop/projects.desktop"
        self.assertIn("Exec=pcmanfm /projects", shortcut.read_text())
        shortcut.unlink()
        start()
        self.assertFalse(shortcut.exists())


class NativeDrive(unittest.TestCase):
    def setUp(self):
        self.base = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.src = self.base / 'project, 示例'
        self.home = self.base / 'home'
        self.src.mkdir()
        self.home.mkdir()

    def test_missing_dependency_and_strict_mode(self):
        with patch.object(drive.shutil, "which", return_value=None), patch.object(drive.subprocess, "call") as runtime:
            with self.assertRaises(OSError):
                drive.launch(self.src, self.home, "required", "docker", ["-d", "image"])
            runtime.assert_not_called()
            drive.launch(self.src, self.home, "auto", "podman", ["-d", "image"])
            argv = runtime.call_args.args[0]
            self.assertEqual(argv[:3], ["podman", "run", "--mount"])
            self.assertEqual(next(csv.reader([argv[3]])), ["type=bind", "src=" + str(self.src), "dst=/projects"])
            self.assertEqual(argv[4:], ["-d", "image"])

    def test_direct_and_existing_devices(self):
        with patch.object(drive, "attach") as attach:
            with drive.project_source(self.src, self.home, "direct", False) as result:
                self.assertEqual(result, (self.src, False))
            if Path("/dev/shm").is_dir() and self.src.stat().st_dev != Path("/dev/shm").stat().st_dev:
                with drive.project_source(self.src, "/dev/shm", "required", False) as result:
                    self.assertEqual(result, (self.src, True))
            attach.assert_not_called()

    def test_wsl_only_exposes_selected_subfolder(self):
        target = self.base / "volume"
        target.mkdir()
        expected = target / "work/my project"
        expected.mkdir(parents=True)
        with patch.object(drive, "command") as run, patch.object(os.path, "ismount", return_value=True), \
                patch.object(Path, "stat", return_value=expected.stat()):
            self.assertEqual(drive.attach(Path("/mnt/d/work/my project"), target, True), expected)
            run.assert_called_once_with(["mount", "-t", "drvfs", "D:", str(target), "-o", "metadata"])
            with self.assertRaises(OSError):
                drive.attach(Path("/root/project"), target, True)
            drive.detach(target, True)
            run.assert_called_with(["umount", "-l", str(target)])

    def test_runtime_error_never_retries_or_deletes_source(self):
        (self.src / "keep").write_text("unchanged")
        with patch.object(drive, "attach", return_value=Path("/dev/shm")), \
                patch.object(Path, "is_mount", return_value=True), patch.object(drive, "detach") as detach, \
                patch.object(drive.subprocess, "call", side_effect=OSError("runtime failed")) as run:
            if not Path("/dev/shm").is_dir() or self.src.stat().st_dev == Path("/dev/shm").stat().st_dev:
                self.skipTest("requires a second device")
            with self.assertRaisesRegex(OSError, "runtime failed"):
                drive.launch(self.src, self.home, "auto", "docker", ["-d", "image"])
            self.assertEqual(run.call_count, 1)
            self.assertIn("EASYCC_CHECK_PROJECT_DRIVE=1", run.call_args.args[0])
            detach.assert_called_once()
            self.assertFalse(detach.call_args.args[0].parent.exists())
            self.assertEqual((self.src / "keep").read_text(), "unchanged")

    def test_identical_device_is_not_reported_as_independent(self):
        with patch.object(drive, "attach", return_value=self.src), \
                patch.object(Path, "is_mount", return_value=True), patch.object(drive, "detach") as detach:
            with self.assertRaisesRegex(OSError, "设备号"):
                with drive.project_source(self.src, self.home, "required", False):
                    self.fail("unexpected success")
            detach.assert_called_once()

    def test_drive_policy_survives_linux_rebuild(self):
        snippet = CLI[CLI.index("  local settings_tmp"):CLI.index('  py="', CLI.index('  local settings_tmp'))]
        config = self.base / "settings.env"
        config.write_text("ARCH=arm64\nEASYCC_PROJECT_DRIVE=required")
        subprocess.run(["bash", "-ec", "save() {\n" + snippet + "\n}\nsave"],
                       env=dict(os.environ, BASE=str(self.base), ARCH="amd64"), check=True)
        self.assertEqual(config.read_text(), "EASYCC_PROJECT_DRIVE=required\nARCH=amd64\n")
