"""Apply a bundled, signed easyCC Windows update after the user stops easyCC WSL."""
import hashlib
import json
from pathlib import Path
import os
import re
import sys

UPDATER = "a0ea1b9f9ff91a5a3abb4d1d059ece154eeec7257934c6b6dd8f73aacaddcdd9"
PUBLIC_KEY = "88e5be6eabc1c06038bc4ef9cccd84e433d7f1d4673cc051e707a6dac4d5f500"


def recover_partial(cache):
    """Keep the best local candidate. The client checks SHA-256 before importing."""
    stem = "base-amd64-0.10.0.tar"
    target = cache / (stem + ".part")
    if cache.is_symlink() or not cache.is_dir() or os.path.lexists(target):
        return
    final = cache / (stem + ".gz")
    if final.exists():
        return
    candidates = []
    for path in cache.glob(stem + ".part.*"):
        if not re.fullmatch(r"[0-9]+", path.suffix[1:]) or path.is_symlink() or not path.is_file():
            continue
        size = path.stat().st_size
        if 0 < size <= 841592679:
            candidates.append((size, path))
    if candidates:
        size, best = max(candidates)
        best.rename(target)
        print("已保留 %.1f MiB 的底包进度。下次启动环境时继续下载并校验。" % (size / 1048576))


def install(app, bundle, check_only):
    manager = app / "manager"
    for name, expected in (("cbox_updates.py", UPDATER), ("hotfix-public.pem", PUBLIC_KEY)):
        if hashlib.sha256((manager / name).read_bytes()).hexdigest() != expected:
            raise ValueError("安装版更新器或公钥不匹配，已停止。")
    sys.path.insert(0, str(manager))
    import cbox_updates as updates
    if updates.HERE != manager.resolve() or updates.BASE_VERSION not in ("0.10.5", "0.10.6"):
        raise ValueError("仅支持 easyCC Windows 0.10.5 / 0.10.6。")
    folder = bundle / updates.BASE_VERSION

    def local_file(name, limit):
        path = folder / name
        if path.is_symlink() or path.stat().st_size > limit:
            raise ValueError("离线补丁文件异常。")
        return path.read_bytes()

    # Only the transport changes. All validation, version checks, startup probe,
    # rollback metadata and atomic state writes belong to the installed updater.
    updates.fetch = local_file
    meta = updates.verify(json.loads(local_file("latest.json", 16384)))
    updates.inspect_bundle(local_file(meta["sha256"] + ".zip", updates.LIMIT), meta)
    state = updates.state()
    if state.get("active"):
        current, _ = updates.validate_saved(state["active"])
        updates.ACTIVE = current["revision"]
        if updates.ACTIVE == meta["revision"] and current["sha256"] == meta["sha256"]:
            print("已安装此补丁。")
            return
    if not updates.prepare("check")["available"]:
        raise ValueError("已有更新版本，未降级。")
    if check_only:
        print("签名校验通过，目标版本 %s 补丁 %s。" % (updates.BASE_VERSION, meta["revision"]))
        return
    updated = updates.prepare("apply", meta["revision"])
    updates.validate_saved(updated["active"])
    updates.save(updated)
    print("已安装 %s 补丁 %s，可在设置中回退。" % (updates.BASE_VERSION, meta["revision"]))


def main():
    if len(sys.argv) != 2 or sys.argv[1] not in ("check", "apply"):
        raise SystemExit("请使用 Repair.cmd 启动。")
    check_only = sys.argv[1] == "check"
    if not check_only:
        # Never write update state underneath a live manager.
        for path in Path("/proc").glob("[0-9]*/cmdline"):
            try:
                args = path.read_bytes().split(b"\0")
            except (FileNotFoundError, ProcessLookupError):
                continue
            if any(arg.endswith(b"/cbox_manager.py") for arg in args):
                raise RuntimeError("easyCC 仍在运行，请关闭后重试。")
    install(Path(os.environ["ECC_APP"]), Path(__file__).resolve().parent, check_only)
    if not check_only:
        try:
            recover_partial(Path(os.environ["ECC_CACHE"]))
        except OSError:
            print("旧下载缓存未迁移，下次启动时会重新下载。")


if __name__ == "__main__":
    try:
        main()
    except Exception as err:
        print("修复未完成：", err)
        sys.exit(1)
