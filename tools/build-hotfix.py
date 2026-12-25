#!/usr/bin/env python3
"""Create a signed, cumulative hotfix for the installed VERSION. Never uploads."""
import argparse
import base64
import hashlib
import io
import json
from pathlib import Path
import subprocess
import sys
import time
import zipfile

root = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(root / "manager"))
import cbox_updates as updates  # noqa: E402


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--revision", type=int, required=True)
    parser.add_argument("--notes", required=True)
    parser.add_argument("--key", type=Path, required=True)
    parser.add_argument("--out", type=Path, default=root / "dist/hot")
    args = parser.parse_args()
    if args.key.stat().st_mode & 0o077 or args.key.resolve().is_relative_to(root):
        parser.error("签名私钥必须放在仓库外，且仅当前用户可读")
    dest = args.out / updates.BASE_VERSION
    dest.mkdir(parents=True, exist_ok=True)
    bundle = io.BytesIO()
    with zipfile.ZipFile(bundle, "w", zipfile.ZIP_DEFLATED) as z:
        for name in sorted(updates.FILES):
            z.write(root / "manager" / name, name)
    data = bundle.getvalue()
    digest = hashlib.sha256(data).hexdigest()
    meta = {"base": updates.BASE_VERSION, "format": 1, "revision": args.revision,
            "sha256": digest, "notes": args.notes, "expires": int(time.time()) + 90*86400}
    updates.inspect_bundle(data, meta)
    payload = json.dumps(meta, ensure_ascii=False).encode()
    signature = subprocess.run(["openssl", "dgst", "-sha256", "-sign", str(args.key)],
                               input=payload, stdout=subprocess.PIPE, check=True).stdout
    signed = {"payload": base64.b64encode(payload).decode(), "signature": base64.b64encode(signature).decode()}
    updates.verify(signed)
    updates.write(dest / (digest + ".zip"), data)
    updates.write(dest / "latest.json", json.dumps(signed).encode())
    print(dest, len(data), "bytes", digest)


if __name__ == "__main__":
    main()
