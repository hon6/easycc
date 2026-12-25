"""Package the existing signed hotfixes from dist/hot. No signing material required."""
import json
from pathlib import Path
import sys
import zipfile

here = Path(__file__).resolve().parent
root = here.parents[1]
sys.path.insert(0, str(root / "manager"))
import cbox_updates as updates

release = root / "dist"
prefix = "easyCC-Recovery/"
with zipfile.ZipFile(release / "easycc-windows-recovery-105r4-106r3.zip", "w", zipfile.ZIP_DEFLATED) as out:
    out.writestr(prefix + "Repair.cmd", (here / "Repair.cmd").read_text().replace("\n", "\r\n").encode())
    out.write(here / "recover.py", prefix + "recover.py")
    for version, revision in (("0.10.5", 4), ("0.10.6", 3)):
        updates.BASE_VERSION = version
        folder = release / "hot" / version
        raw = (folder / "latest.json").read_bytes()
        meta = updates.verify(json.loads(raw))
        if meta["revision"] != revision:
            raise ValueError("unexpected release")
        filename = meta["sha256"] + ".zip"
        data = (folder / filename).read_bytes()
        updates.inspect_bundle(data, meta)
        out.writestr(prefix + version + "/latest.json", raw)
        out.writestr(prefix + version + "/" + filename, data)
