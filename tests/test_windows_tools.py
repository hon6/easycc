"""Windows host launchers and isolated desktop sessions."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "manager"))
import cbox_manager as m
import cbox_vscode as vs


class WindowsTools(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())) / "Windows User"
        self.base = root / ".easycc"
        self.d = self.base / "demo"
        self.d.mkdir(parents=True)
        (self.d / "meta.env").write_text("SSH_PORT=2222\n")
        self.enterContext(patch.multiple(m, IS_WSL=True, IS_MAC=False, FAKE=False, BASE=str(self.base)))
        self.enterContext(patch.object(m, "running_names", return_value=({"easycc-demo"}, "")))

    def test_windows_terminal_passes_argv_not_a_shell_program(self):
        with patch.object(m.subprocess, "run") as run:
            for kind, exe in (("shell", "bash"), ("claude", "tmux")):
                self.assertTrue(m.open_terminal("demo", kind)["ok"])
                args = run.call_args.args[0]
                self.assertNotIn(";", " ".join(args))
                self.assertNotIn("wt.exe", args)
                self.assertIn("wsl.exe", args)
                self.assertEqual(args[args.index("-it")+1:][:6], ["-u", "dev", "-w", "/workspace", "easycc-demo", exe])
            self.assertFalse(m.open_terminal("demo & dir", "shell")["ok"])
            self.assertEqual(run.call_count, 2)
            run.side_effect = OSError
            self.assertFalse(m.open_terminal("demo", "shell")["ok"])

    def test_desktop_only_prepares_windows_dev_as_unprivileged_user(self):
        with patch.object(m, "rt_exec", return_value=(0, "")) as execute:
            self.assertTrue(m.prepare_dev_desktop("demo")["ok"])
            self.assertEqual(execute.call_args.args[1][:4], ["runuser", "-u", "dev", "--"])
            (self.d / "profile.json").write_text('{"kind":"desktop"}')
            self.assertFalse(m.prepare_dev_desktop("demo")["ok"])
            execute.assert_called_once()
            (self.d / "profile.json").unlink()
            execute.return_value = (20, "sensitive")
            result = m.prepare_dev_desktop("demo")
            self.assertFalse(result["ok"])
            self.assertNotIn("sensitive", str(result))

    def test_windows_ssh_preserves_previous_hosts_and_tracks_port(self):
        folder = self.base.parent / ".ssh"
        folder.mkdir()
        config = folder / "config"
        raw = b"Host prior\r\n  User original\r\n"
        config.write_bytes(raw)
        (self.base / "id_ed25519").touch()
        for port in (2222, 2222, 2223):
            vs._windows_ssh(self.base, "easycc-demo", port)
        self.assertTrue(config.read_bytes().endswith(raw))
        self.assertEqual(config.read_bytes().count(b"Include "), 1)
        self.assertEqual((folder / "config.easycc-backup").read_bytes(), raw)
        body = (self.base / "ssh_config_windows").read_text()
        self.assertEqual(body.count("Host easycc-demo"), 1)
        self.assertIn("Port 2223", body)
        self.assertNotIn("Port 2222", body)
        self.assertNotIn("/mnt/", body)
        self.assertNotIn("Match exec", body)
        config.write_bytes(b"Host easycc-demo\n  User guest\n")
        with self.assertRaises(ValueError):
            vs._windows_ssh(self.base, "easycc-demo", 1234)
        self.assertIn(b"User guest", config.read_bytes())

    def test_windows_vscode_distinguishes_extension_and_validates_alias(self):
        with patch.object(vs.subprocess, "run") as run:
            run.return_value = subprocess.CompletedProcess([], 0, b"code-extension\r\n")
            self.assertIn("Remote - SSH", m.open_vscode("demo")["message"])
            self.assertFalse((self.base / "ssh_config_windows").exists())
            self.assertFalse(vs.windows_open("bad;name", str(self.base), 2222)["ok"])
            run.assert_called_once()
            (self.base / "id_ed25519").touch()
            run.side_effect = [subprocess.CompletedProcess([], 0, x) for x in (b"ready-code", b"ready-code\ncode")]
            self.assertTrue(m.open_vscode("demo")["ok"])
            self.assertEqual(run.call_args.kwargs["input"], b"easycc-demo\nopen\n")

    def test_browser_probe_and_missing_chrome_do_not_fake_success(self):
        with patch.object(m, "rt_exec", return_value=(0, "firefox\nmissing")) as execute:
            self.assertEqual(m.windows_browsers("demo"), {"chrome":False, "current":"firefox"})
            (self.d / "conf").mkdir()
            cfg = self.d / "conf/config.env"
            cfg.write_text("PROXY_URL=offline\nBROWSER=firefox\n")
            result = m.edit_env("demo", {"offline":True, "browser":"chrome"})
            self.assertFalse(result["ok"])
            self.assertEqual(result["field"], "browser")
            self.assertIn("BROWSER=firefox", cfg.read_text())
            execute.return_value = (0, "firefox\ninstalled")
            self.assertTrue(m.windows_browsers("demo")["chrome"])
            self.assertTrue(m._apply_windows_browser("demo", "chrome", "0"))
            self.assertEqual(execute.call_args.args[1][-2:], ["chrome", "0"])
            self.assertFalse(m._apply_windows_browser("demo", "other", "1"))
