"""Windows first-run image download, queue cancellation and cache integrity."""
import hashlib
import io
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "manager"))
import cbox_manager as m


class WindowsImageTest(unittest.TestCase):
    def setUp(self):
        tmp = self.enterContext(tempfile.TemporaryDirectory())
        self.data = b"test-image-data"
        self.enterContext(patch.multiple(m, BASE=tmp, _jobs={}, IS_WSL=True, FAKE=False,
                                         _BASE_SIZE=len(self.data), _queue_lock=threading.Lock(),
                                         _BASE_SHA=hashlib.sha256(self.data).hexdigest()))
        self.urlopen = self.enterContext(patch("urllib.request.urlopen"))
        self.job = {"id": "demo", "kind": "start", "env": "test", "lines": [], "state": "running",
                    "title": "启动", "heavy": True, "createdAt": 1}
        self.dest = Path(tmp) / "_cache" / m._BASE_FILE
        self.dest.parent.mkdir()
        self.part = self.dest.with_suffix(".part")

    def response(self, start=0):
        r = io.BytesIO(self.data[start:])
        r.status = 206 if start else 200
        r.headers = {"Content-Range": "bytes %d-14/15" % start}
        return r

    def test_resume_and_cache(self):
        self.part.write_bytes(self.data[:5])
        self.urlopen.return_value = self.response(5)
        self.assertEqual(m._base_download(self.job).read_bytes(), self.data)
        self.assertEqual(self.urlopen.call_args.args[0].get_header("Range"), "bytes=5-")
        self.assertEqual(self.job["progress"], 100)
        self.assertFalse(self.part.exists())
        m._base_download(self.job)
        self.urlopen.assert_called_once()

    def test_full_response_replaces_partial_and_malformed_range_rejected(self):
        self.part.write_bytes(b"old")
        self.urlopen.return_value = self.response(2)
        with self.assertRaises(ValueError):
            m._base_download(self.job)
        self.assertFalse(self.dest.exists())
        self.urlopen.return_value = self.response()
        self.assertEqual(m._base_download(self.job).read_bytes(), self.data)

    def test_bad_digest_never_imported(self):
        self.urlopen.side_effect = [self.response() for _ in range(3)]
        with patch.object(m, "_BASE_SHA", "0"*64), self.assertRaises(ValueError):
            m._base_download(self.job)
        self.assertFalse(self.dest.exists())
        self.assertFalse(self.part.exists())

    def test_cancel_running_preserves_partial(self):
        self.part.write_bytes(self.data[:4])
        m._jobs["demo"] = self.job
        self.job.update(downloading=True, preparingImage=True)
        self.assertEqual(m.start_job("build"), "demo")
        self.assertTrue(m.cancel_job("demo")["ok"])
        with self.assertRaises(m._DownloadCancelled):
            m._base_download(self.job)
        self.assertEqual(self.part.read_bytes(), self.data[:4])
        self.urlopen.assert_not_called()

    def test_queued_cancel_never_runs_or_releases_early(self):
        m._jobs["demo"] = self.job
        with patch.object(m.threading.Thread, "start"):
            jid = m.start_job("build")
            self.assertEqual(jid, m.start_job("build"))
        self.assertIn("启动", m.job_detail(jid)["lines"][0])
        self.assertTrue(m.cancel_job(jid)["ok"])
        with patch.object(m, "_wsl_image") as prepare, patch.object(m.subprocess, "Popen") as cli:
            m._run_job(m._jobs[jid])
            prepare.assert_not_called()
            cli.assert_not_called()
        self.assertFalse(m._queue_lock.locked())
        self.assertEqual(m.job_detail(jid)["state"], "cancelled")
        self.assertFalse(m.cancel_job("demo")["ok"])
        self.assertEqual(self.job["state"], "running")

    def test_import_phase_not_cancellable(self):
        m._jobs["demo"] = self.job
        self.job["kind"] = "build"
        self.urlopen.return_value = self.response()
        with patch.object(m, "rt_bin", return_value="docker"), patch.object(m.subprocess, "run") as info, \
                patch.object(m, "_setup_command", return_value=0) as setup:
            info.return_value.returncode = 0
            m._wsl_image(self.job)
            self.assertFalse(m.cancel_job("demo")["ok"])
            self.assertEqual(setup.call_args.args[1][-2:], [str(self.dest), "easycc:latest"])
