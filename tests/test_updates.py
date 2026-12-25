"""Exercise the signed update path and same-process socket handover on loopback."""
import base64
import hashlib
import http.cookiejar
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch
import urllib.request
import zipfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "manager"))
import cbox_updates as updates


class UpdateTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls.key = Path(tmp.name) / "private"
        cls.pub = Path(tmp.name) / "public"
        subprocess.run(["openssl", "genrsa", "-out", str(cls.key), "2048"], stderr=subprocess.PIPE, check=True)
        subprocess.run(["openssl", "rsa", "-in", str(cls.key), "-pubout", "-out", str(cls.pub)],
                       stderr=subprocess.PIPE, check=True)

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.d = Path(tmp.name)
        self.store = self.d / "updates"
        self.enterContext(patch.object(updates, "PUBLIC_KEY", self.pub))
        self.enterContext(patch.object(updates, "STORE", self.store))
        self.enterContext(patch.object(updates, "fetch", side_effect=lambda name, _: (self.d / name).read_bytes()))

    def sign(self, broken=False, **overrides):
        data = io.BytesIO()
        with zipfile.ZipFile(data, "w", zipfile.ZIP_DEFLATED) as z:
            for name in sorted(updates.FILES):
                raw = (ROOT / "manager" / name).read_bytes()
                if name == "web/index.html":
                    raw += b"<!--test revision-->"
                if name == "cbox_manager.py":
                    raw = raw.replace(b'"cbox-manager"', b'"patched-manager"')
                    if broken:
                        raw += b'\ndef main():\n    raise RuntimeError("test failure")\n'
                z.writestr(name, raw)
        digest = hashlib.sha256(data.getvalue()).hexdigest()
        package = self.d / (digest + ".zip")
        package.write_bytes(data.getvalue())
        meta = dict(base=updates.BASE_VERSION, revision=1, format=1, sha256=digest, notes="demo",
                    expires=int(time.time()) + 1000)
        meta.update(overrides)
        payload = json.dumps(meta).encode()
        sig = subprocess.run(["openssl", "dgst", "-sha256", "-sign", str(self.key)],
                             input=payload, stdout=subprocess.PIPE, check=True).stdout
        self.envelope = {"signature": base64.b64encode(sig).decode(),
                         "payload": base64.b64encode(payload).decode()}
        (self.d / "latest.json").write_text(json.dumps(self.envelope))
        return package

    def test_invalid_signature_expiry_base_and_digest(self):
        package = self.sign()
        self.envelope["payload"] = base64.b64encode(b"{}").decode()
        with self.assertRaises(updates.UpdateError):
            updates.verify(self.envelope)
        package.write_bytes(b"invalid")
        with self.assertRaises(updates.UpdateError):
            updates.prepare("apply", 1)
        for args in (dict(expires=0), dict(base="1.1.1"), dict(revision=-1)):
            self.sign(**args)
            with self.assertRaises(updates.UpdateError):
                updates.prepare("check")
        self.assertFalse(self.store.exists())

    def test_no_downgrade_or_mismatched_offer(self):
        self.sign()
        updates.save({"highest": 3})
        self.assertFalse(updates.prepare("check")["available"])
        with self.assertRaises(updates.UpdateError):
            updates.prepare("apply", 1)
        self.sign(revision=4)
        with self.assertRaises(updates.UpdateError):
            updates.prepare("apply", 3)

    def test_tampered_install_reverts_to_builtin(self):
        self.sign()
        s = updates.prepare("apply", 1)
        updates.save(s)
        updates.package(updates.verify(s["active"])).write_bytes(b"damaged")
        with patch.object(updates, "reload_manager", side_effect=SystemExit) as reload:
            with self.assertRaises(SystemExit):
                updates.boot()
            reload.assert_called_once()
        self.assertIsNone(updates.state()["active"])
        self.assertIn("自动回退", updates.status()["notice"])

    def test_withdrawn_release(self):
        with patch.object(updates, "fetch", return_value=None):
            self.assertFalse(updates.prepare("check")["available"])
            with self.assertRaises(updates.UpdateError):
                updates.prepare("apply", 1)

    def test_unsafe_members(self):
        data = io.BytesIO()
        with zipfile.ZipFile(data, "w") as archive:
            archive.writestr("../unsafe", "test")
        body = data.getvalue()
        with self.assertRaises(updates.UpdateError):
            updates.inspect_bundle(body, {"sha256": hashlib.sha256(body).hexdigest()})

    def test_live_reload_and_rollback(self):
        self.sign()
        app = self.d / "app"
        shutil.copytree(ROOT / "manager", app / "manager", ignore=shutil.ignore_patterns("macos","linux","__pycache__"))
        shutil.copy(ROOT / "VERSION", app)
        shutil.copy(self.pub, app / "manager/hotfix-public.pem")
        # Test-only offline transport. Production clients have no URL or key override.
        with (app / "manager/cbox_updates.py").open("a") as f:
            f.write("\ndef fetch(name, limit):\n    return (HERE.parent.parent / name).read_bytes()\n")
        env = dict(os.environ, HOME=str(self.d), EASYCC_HOME=str(self.d / "data"), CBOX_MANAGER_FAKE="1")
        env.pop("CBOX_MANAGER_PORT", None)
        proc = subprocess.Popen([sys.executable, "-I", "-B", str(app / "manager/cbox_manager.py"), "--no-open"],
                                env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        try:
            def wait_for(fn):
                end = time.monotonic() + 15
                while time.monotonic() < end:
                    if proc.poll() is not None:
                        self.fail(proc.stderr.read().decode())
                    try:
                        if fn():
                            return
                    except (OSError, ValueError):
                        pass
                    time.sleep(.1)
                self.fail("Timed out during manager handover")
            urlfile = self.d / "data/manager.url"
            wait_for(urlfile.exists)
            url = urlfile.read_text().strip()
            op = urllib.request.build_opener(urllib.request.ProxyHandler({}),
                urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
            op.open(url, timeout=5).close()
            def api(action="", body=None):
                req = urllib.request.Request(urllib.parse.urljoin(url, "/api/updates" + action),
                    data=json.dumps(body).encode() if body is not None else None, headers={"X-CBox":"1"})
                with op.open(req, timeout=8) as r:
                    return json.load(r)
            self.assertTrue(api("/check", {})["available"])
            self.assertTrue(api("/apply", {"revision":1})["ok"])
            wait_for(lambda: api()["revision"] == 1)
            with op.open(urllib.parse.urljoin(url, "/"), timeout=5) as r:
                self.assertIn(b"test revision", r.read())
                self.assertIn("patched-manager", r.headers["Server"])
            self.assertTrue(api("/rollback", {})["ok"])
            wait_for(lambda: api()["revision"] == 0)
            with op.open(urllib.parse.urljoin(url, "/"), timeout=5) as r:
                self.assertNotIn(b"test revision", r.read())
            self.assertTrue(api("/apply", {"revision":1})["ok"])
            wait_for(lambda: api()["revision"] == 1)
            self.sign(revision=2, broken=True)
            self.assertTrue(api("/apply", {"revision":2})["ok"])
            wait_for(lambda: "自动回退" in api()["notice"])
            self.assertEqual(api()["revision"], 1)
            # A failed activation consumes its saved fallback. Try the next good patch.
            self.sign(revision=3)
            self.assertTrue(api("/apply", {"revision":3})["ok"])
            wait_for(lambda: api()["revision"] == 3)
            self.assertTrue(api("/rollback", {})["ok"])
            wait_for(lambda: api()["revision"] == 1)
            self.assertFalse(api()["rollback"])
            self.assertEqual(urlfile.read_text().strip(), url)
            self.assertIsNone(proc.poll())
        finally:
            if proc.poll() is None:
                proc.terminate()
            proc.communicate(timeout=5)
