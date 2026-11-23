"""用当前工作区、指定的离线依赖及官方安装程序生成独立交付包。"""

import argparse
import hashlib
import json
import subprocess
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def build(target):
    offline = ROOT / ".offline" / "py312"
    install = offline / "python-3.12.10-amd64.exe"
    wheels = sorted((offline / "wheels").glob("*.whl"))
    if not install.exists() or not wheels:
        raise ValueError("缺少解释器安装程序或依赖包")
    paths = [install, *wheels]
    hashes = {
        path.relative_to(offline).as_posix(): hashlib.sha256(
            path.read_bytes()
        ).hexdigest()
        for path in paths
    }
    expected = json.loads((ROOT / "tools/media-py312.json").read_text(encoding="utf8"))
    if hashes != expected:
        raise ValueError("解释器或 wheel 与已验证的 3.12 x64 介质不一致")
    tracked = (
        subprocess.check_output(
            ["git", "ls-files", "-z", "--", ".", ":(exclude)客户部署/*.zip"], cwd=ROOT
        )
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
        for path in paths:
            name = path.relative_to(offline).as_posix()
            z.write(path, ".offline/" + name, compress_type=zipfile.ZIP_STORED)
        z.writestr(".offline/sha256.json", json.dumps(hashes, indent=2))
    print(target, target.stat().st_size)


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("output", type=Path)
    build(p.parse_args().output)
