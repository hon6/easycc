"""Browser and desktop use the same guest display with distinct entry points."""
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "manager"))
import cbox_manager as m


class BrowserView(unittest.TestCase):
    def test_old_guest_gets_the_packaged_view_once(self):
        current = (ROOT / "image/rootfs/usr/share/novnc/easycc.html").read_text()
        self.assertIn(m._BROWSER_VIEW, current)
        with tempfile.TemporaryDirectory() as tmp:
            page = Path(tmp, "easycc.html")
            script = m._PREPARE_VIEW.replace("/usr/share/novnc/easycc.html", str(page))
            for label in ("桌面", "浏览器"):
                title = "document.title = (name ? name + ' ' : '') + '%s';" % label
                old = current.replace(m._BROWSER_VIEW, title).replace("<title>easyCC", "<title>" + label)
                page.write_text(old.replace("正在连接…", "正在打开" + label + "…"))
                cmd = [sys.executable, "-I", "-B", "-c", script, m._BROWSER_VIEW]
                subprocess.run(cmd, check=True)
                self.assertEqual(page.read_text(), current)
                stat = page.stat()
                subprocess.run(cmd, check=True)
                self.assertEqual(stat.st_ino, page.stat().st_ino)

    def test_window_preparation_is_confined_to_guest(self):
        with patch.object(m, "FAKE", False), patch.object(m, "rt_exec", return_value=(0, "50 21")) as execute:
            self.assertEqual(m.prepare_browser("demo"), {"ok": True, "panel": 50, "frame": 21})
            name, args = execute.call_args.args
            self.assertEqual(name, "demo")
            self.assertIn("runuser -u dev", args[2])
            self.assertIn("cbox_engine", args[2])
            self.assertNotIn("restart-browser", args[2])
            self.assertEqual(args[-1], m._FOCUS_BROWSER)
            compile(args[-1], "guest", "exec")
            subprocess.run(["bash", "-n", "-c", args[2]], check=True)
            for code in (1, 20, 21, 22, 25):
                execute.return_value = code, "sensitive"
                result = m.prepare_browser("demo")
                self.assertFalse(result["ok"])
                self.assertNotIn("sensitive", str(result))

    def test_globe_and_monitor_are_distinct(self):
        html = (ROOT / "manager/web/index.html").read_text()
        for icon, action in (("globe", "browser"), ("monitor", "desktop")):
            button = html.split('>${ICON.' + icon + '}', 1)[0].rsplit("<button ", 1)[-1]
            self.assertIn('data-a="' + action + '"', button)
        self.assertIn('e.kind==="browser"?"browser":e.kind==="desktop"?"desktop":"admin"', html)
