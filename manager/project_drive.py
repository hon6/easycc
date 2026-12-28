"""Start a local Linux/WSL container with a separate view of the project tree."""
from contextlib import contextmanager, suppress
import csv
import io
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile


def note(text):
    print("项目盘：" + text, file=sys.stderr, flush=True)


def command(args):
    try:
        result = subprocess.run(args, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                stderr=subprocess.PIPE, text=True, timeout=20)
    except subprocess.TimeoutExpired as e:
        raise OSError("挂载操作超时") from e
    if result.returncode:
        raise OSError(result.stderr.strip() or args[0] + " 执行失败")


def attach(project, target, wsl):
    if wsl:
        # Only the selected subtree is passed to Docker. The second drive root
        # stays below a private directory in the management distribution.
        match = re.fullmatch(r"/mnt/([a-z])/(.+)", str(project))
        if not match or not os.path.ismount("/mnt/" + match[1]):
            raise OSError("项目不在 WSL 的 Windows 盘符目录下")
        command(["mount", "-t", "drvfs", match[1].upper() + ":", str(target), "-o", "metadata"])
        view = target / match[2]
        if not view.is_dir() or view.resolve() != view or view.stat().st_ino != project.stat().st_ino:
            raise OSError("无法确认重新挂载的目录对应原项目")
        return view

    if not shutil.which("bindfs") or not Path("/dev/fuse").exists():
        raise OSError("独立挂载需要 bindfs 和 /dev/fuse")
    if not shutil.which("fusermount3") and not shutil.which("fusermount"):
        raise OSError("缺少 fusermount3 或 fusermount")
    command(["bindfs", "-o", "attr_timeout=0,entry_timeout=0,negative_timeout=0",
             str(project), str(target)])
    return target


def detach(target, wsl):
    if wsl:
        command(["umount", "-l", str(target)])
    else:
        command([shutil.which("fusermount3") or "fusermount", "-uz", str(target)])


@contextmanager
def project_source(project, home, mode, wsl):
    if mode not in ("auto", "required", "direct"):
        raise ValueError("EASYCC_PROJECT_DRIVE 只支持 auto、required 或 direct")
    project = Path(project).resolve(strict=True)
    home = Path(home).resolve(strict=True)
    if not project.is_dir() or not home.is_dir():
        raise ValueError("找不到项目或用户目录")
    if mode == "direct":
        yield project, False
        return
    if project.stat().st_dev != home.stat().st_dev:
        note("项目和用户目录已在不同文件系统上")
        yield project, True
        return

    # Never put a live mount in an environment directory: purge may remove it.
    # Never use recursive cleanup here, even if unmount fails.
    parent = Path(tempfile.mkdtemp(prefix="easycc-drive-", dir="/run" if wsl else "/tmp"))
    target = parent / "volume"
    try:
        try:
            if project in parent.parents:
                raise OSError("临时挂载点不能放在项目目录内")
            target.mkdir(mode=0o700)
            view = attach(project, target, wsl)
            if not target.is_mount() or view.stat().st_dev == home.stat().st_dev:
                raise OSError("项目盘设备号未独立")
        except OSError as exc:
            if mode == "required":
                raise
            note(f"{exc}，本次使用原目录直接挂载")
            yield project, False
        else:
            note(("WSL DrvFS" if wsl else "Linux bindfs") + " 独立挂载已就绪")
            yield view, True
    finally:
        # Docker/Podman keeps its own bind reference until the container stops.
        try:
            if target.is_mount():
                detach(target, wsl)
            with suppress(FileNotFoundError):
                target.rmdir()
            parent.rmdir()
        except OSError as exc:
            note(f"临时挂载点 {target} 未清理，请检查：{exc}")


def launch(project, home, mode, runtime, args):
    with project_source(project, home, mode, os.environ.get("EASYCC_WSL") == "1") as (source, distinct):
        # --mount refuses a missing source and supports quoted CSV values.
        spec = io.StringIO()
        csv.writer(spec, lineterminator="").writerow(["type=bind", "src=" + str(source), "dst=/projects"])
        flags = ["--mount", spec.getvalue()]
        if distinct:
            flags += ["-e", "EASYCC_CHECK_PROJECT_DRIVE=1"]
        return subprocess.call([runtime, "run", *flags, *args])


if __name__ == "__main__":
    try:
        sys.exit(launch(*sys.argv[1:5], sys.argv[5:]))
    except (OSError, ValueError) as error:
        note(str(error))
        sys.exit(1)
