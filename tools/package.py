"""用当前工作区、指定的离线依赖及官方安装程序生成独立交付包。"""

import argparse
import hashlib
import json
import subprocess
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def build(target):
    offline = ROOT / ".offline"
    install = offline / "python-3.10.11-amd64.exe"
    wheels = sorted((offline / "wheels").glob("*.whl"))
    if not install.exists() or not wheels:
        raise ValueError("缺少解释器安装程序或依赖包")
    tracked = (
        subprocess.check_output(["git", "ls-files", "-z"], cwd=ROOT)
        .decode()
        .strip("\0")
        .split("\0")
    )
    target.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(
        target, "x", compression=zipfile.ZIP_DEFLATED, compresslevel=3
    ) as z:
        for name in tracked:
            z.write(ROOT / name, name)
        hashes = {}
        for path in [install, *wheels]:
            name = path.relative_to(offline).as_posix()
            hashes[name] = hashlib.sha256(path.read_bytes()).hexdigest()
            z.write(path, ".offline/" + name, compress_type=zipfile.ZIP_STORED)
        z.writestr(".offline/sha256.json", json.dumps(hashes, indent=2))
    print(target, target.stat().st_size)


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("output", type=Path)
    build(p.parse_args().output)
