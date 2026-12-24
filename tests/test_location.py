import json
from pathlib import Path
import runpy
import tempfile
import time
import unittest
from unittest.mock import Mock, patch


SCRIPT = (Path(__file__).resolve().parents[1] / "image/rootfs/usr/local/share/easycc"
          / "skills/easycc-location/scripts/easycc-location")


class LocationTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.run_dir = Path(tmp.name)
        (self.run_dir / "state").write_text("running")
        self.gate = dict(open=True, checkedTs=int(time.time()), exitIP="192.0.2.1")
        self.write_gate()
        self.data = dict(ip=self.gate["exitIP"], loc="40.3666,-74.6408", country="US",
                         region="New Jersey", city="Princeton", timezone="America/New_York")
        self.lookup = Mock(return_value=self.data)
        self.location = runpy.run_path(str(SCRIPT))["location"]
        mock = patch.dict(self.location.__globals__, lookup=self.lookup)
        mock.start()
        self.addCleanup(mock.stop)

    def write_gate(self):
        (self.run_dir / "gate.json").write_text(json.dumps(self.gate))

    def test_city_only(self):
        result = self.location(self.run_dir)
        self.assertTrue(result["simulated"])
        self.assertEqual(result["precision"], "city")
        self.assertEqual((result["latitude"], result["longitude"]), (40.37, -74.64))
        self.assertNotIn(self.data["ip"], json.dumps(result))

    def test_offline_or_stale_skips_request(self):
        for marker in ("paused", "killswitch"):
            path = self.run_dir / marker
            path.touch()
            with self.assertRaises(ValueError):
                self.location(self.run_dir)
            path.unlink()
        for changes in (dict(open=False), dict(open=True, checkedTs=time.time() - 601)):
            self.gate.update(changes)
            self.write_gate()
            with self.assertRaises(ValueError):
                self.location(self.run_dir)
        self.lookup.assert_not_called()

    def test_ip_mismatch(self):
        self.data["ip"] = "192.0.2.2"
        with self.assertRaises(ValueError):
            self.location(self.run_dir)

    def test_switch_during_request(self):
        def switch():
            self.gate["exitIP"] = "192.0.2.2"
            self.write_gate()
            return self.data

        self.lookup.side_effect = switch
        with self.assertRaises(ValueError):
            self.location(self.run_dir)

    def test_bad_coordinates(self):
        for loc in ("NaN,1", "-90,181", "91,0", "0", ""):
            self.data["loc"] = loc
            with self.assertRaises(ValueError):
                self.location(self.run_dir)
