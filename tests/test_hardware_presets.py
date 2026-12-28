"""Hardware preset persistence and interaction with automatic scaling."""
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "manager"))
import cbox_manager as m


class HardwarePresets(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.multiple(m, BASE=str(self.home), FAKE=True, _fake_running=set(),
                                         _elastic={}, _imports={}))
        self.enterContext(patch.dict(os.environ, EASYCC_HOME=str(self.home), HOME=str(self.home)))
        self.body = dict(kind="desktop", offline=True, name="pc")

    def create(self, **kwargs):
        result = m.create_env(dict(self.body, **kwargs))
        self.assertTrue(result["ok"], result)

    def hardware(self, name="pc"):
        env = m.env_info(name)
        return tuple(env[k] for k in ("hardwarePreset", "cpus", "memory", "screen"))

    def test_presets_override_stale_fields_and_survive_reset(self):
        for key, cpu, mem, screen in (("entry", "2", "4G", "1366x768"),
                                      ("standard", "4", "8G", "1600x900"),
                                      ("office", "4", "8G", "1920x1080")):
            self.create(name=key, hardwarePreset=key, cpus="8", memory="12G", screen="1280x800")
            self.assertEqual(self.hardware(key), (key, cpu, mem, screen))
            m.persona_reset(key)
            self.assertEqual(self.hardware(key), (key, cpu, mem, screen))

    def test_edit_legacy_and_custom(self):
        self.create(cpus="6", memory="6G", screen="1280x800")
        self.assertEqual(self.hardware(), ("custom", "6", "6G", "1280x800"))
        for change in (dict(hardwarePreset="entry"), dict(cpus="8")):
            self.assertTrue(m.edit_env("pc", dict(self.body, **change))["ok"])
            self.assertEqual(self.hardware(), ("entry", "2", "4G", "1366x768"))
        self.assertTrue(m.edit_env("pc", dict(self.body, hardwarePreset="custom", cpus="4"))["ok"])
        self.assertEqual(self.hardware(), ("custom", "4", "4G", "1366x768"))

    def test_invalid_preset_does_not_write(self):
        self.assertFalse(m.create_env(dict(self.body, hardwarePreset="missing"))["ok"])
        self.create(hardwarePreset="office")
        for value in (None, [], "missing"):
            self.assertFalse(m.edit_env("pc", dict(self.body, hardwarePreset=value))["ok"])
            self.assertEqual(self.hardware(), ("office", "4", "8G", "1920x1080"))

    def test_clone_and_transfer(self):
        self.create(hardwarePreset="standard")
        self.assertTrue(m.clone_env("pc", {"name": "copy"})["ok"])
        self.assertEqual(self.hardware("copy"), self.hardware())
        archive = self.home / "test.cbox"
        m.cbox_transfer.export_env(m.env_info("pc"), {"PROXY_URL": "offline"},
                                   self.home / "pc/home", archive)
        m._imports["test"] = (archive, m.cbox_transfer.read_manifest(archive), 0)
        self.assertTrue(m.import_commit(dict(tmp="test", name="restored"))["ok"])
        self.assertEqual(self.hardware("restored"), self.hardware())

    def test_fixed_skips_live_resize_while_custom_can_grow(self):
        self.create(hardwarePreset="entry")
        self.create(name="auto", cpus="2", memory="4G")
        names = ["easycc-pc", "easycc-auto"]
        stats = {n: dict(cpu=2, mem=3800 << 20) for n in names}
        data = "\n".join(f"/{n} id 2000000000 {4 << 30}" for n in names)
        with patch.multiple(m, FAKE=False, runtime=lambda: "docker", settings=lambda: {"elastic": True},
                            running_names=lambda: (names, ""), _collect_stats=lambda: stats,
                            _rt_capacity=lambda _: (8, 16 << 30)), \
                patch.object(m.subprocess, "run", return_value=Mock(stdout=data, returncode=0)) as run:
            for _ in range(3):
                m._elastic_tick()
            updates = [c.args[0] for c in run.call_args_list if c.args[0][1] == "update"]
            self.assertTrue(updates)
            self.assertTrue(all(args[-1] == "easycc-auto" for args in updates))
            self.assertEqual(m._elastic["pc"]["cpus"], 2)
            self.assertGreater(m._elastic["auto"]["cpus"], 2)
            self.assertGreater(m._elastic["auto"]["mem"], 4 << 30)
