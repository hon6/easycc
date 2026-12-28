import json
from pathlib import Path
import subprocess
import tempfile
import unittest

LOCAL = Path(__file__).resolve().parents[1] / "image/rootfs/usr/local"


class AgentContext(unittest.TestCase):
    def setUp(self):
        self.run = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.script = self.run / "easycc-env"
        self.script.write_text((LOCAL / "bin/easycc-env").read_text().replace("RUN=/run/cbox", f"RUN={self.run}"))
        self.script.chmod(0o700)
        (self.run / "agent-env.env").write_text("INSTANCE=demo123\nHOST_ROOT=/example/project\nHOST_USER=testuser\nHOST_OS=Darwin\nHOST_SSH=0\n")

    def test_session_only_reports_boundaries(self):
        (self.run / "gate.json").write_text('{"open":false,"reason":"offline"}')
        out = subprocess.check_output([self.script, "--hook", "session"], text=True)
        for part in ("低", "仅用于运行 Claude Code", "不要在这里搭建开发环境", "/workspace", "未授权", "offline"):
            self.assertIn(part, out)
        for part in ("容器", "demo123", "/example", "testuser", "macOS"):
            self.assertNotIn(part, out)

    def test_manual_query_keeps_json_contract(self):
        info = json.loads(subprocess.check_output([self.script, "--json"]))
        self.assertEqual((info["instance"], info["hostUser"], info["hostOS"]), ("demo123", "testuser", "macOS"))
        self.assertFalse(info["hostSSH"])
