"""离线账号初始化、完整备份、恢复到全新目录。"""

import argparse
import hashlib
import json
import secrets
import sqlite3
import tempfile
import zipfile
from contextlib import closing
from pathlib import Path
from shutil import copyfileobj

from .security import create_user
from .store import audit, database, transaction


def initialize_accounts(path, *, ensure=False):
    names = [
        ("ADMIN", "管理员", "admin"),
        ("JY001", "校验人员一", "operator"),
        ("JY002", "校验人员二", "operator"),
        ("FH001", "复核确认人员", "reviewer"),
    ]
    with transaction() as db:
        if db.execute("SELECT 1 FROM users LIMIT 1").fetchone():
            if ensure:
                return
            raise ValueError("账号已初始化")
        if ensure and path.exists():
            from uuid import uuid4

            path.rename(path.with_name(f"{path.name}.{uuid4().hex}.stale"))
        with path.open("x", encoding="utf-8") as f:
            for code, name, role in names:
                pwd = secrets.token_urlsafe(15)
                create_user(db, code, name, role, pwd)
                f.write(f"{code}\t{name}\t{pwd}\n")
        audit(db, "系统", "首次初始化账号")


def hashfile(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def backup(target):
    with tempfile.TemporaryDirectory() as tmp:
        snapshot = Path(tmp) / "reviews.sqlite"
        with closing(database()) as db, closing(sqlite3.connect(snapshot)) as copy:
            db.backup(copy)
            mapping = {}
            for record_id, name, source in copy.execute(
                "SELECT id,name,path FROM records ORDER BY id"
            ):
                if not source or not Path(source).is_file():
                    raise ValueError(
                        f"记录 {record_id} 缺少原片（{name or '未登记文件名'}）"
                    )
                if source not in mapping:
                    mapping[source] = f"media/{len(mapping)}.mp4"
            for source, entry in mapping.items():
                copy.execute("UPDATE records SET path=? WHERE path=?", (entry, source))
            copy.commit()
        files = {
            "reviews.sqlite": snapshot,
            **{entry: Path(p) for p, entry in mapping.items()},
        }
        with zipfile.ZipFile(target, "w", allowZip64=True) as archive:
            for name, path in files.items():
                archive.write(path, name)
            archive.writestr(
                "manifest.json", json.dumps({n: hashfile(p) for n, p in files.items()})
            )


def restore(source, destination):
    destination = Path(destination).resolve()
    if destination.exists():
        raise ValueError("请选择尚不存在的恢复目录")
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=destination.parent) as tmp:
        stage = Path(tmp) / "data"
        stage.mkdir()
        with zipfile.ZipFile(source) as archive:
            manifest = json.loads(archive.read("manifest.json"))
            import re

            if "reviews.sqlite" not in manifest:
                raise ValueError("备份缺少数据库")
            for name, digest in manifest.items():
                if name != "reviews.sqlite" and not re.fullmatch(
                    r"media/[0-9]+\.mp4", name
                ):
                    raise ValueError("备份路径无效")
                out = stage / name
                out.parent.mkdir(exist_ok=True)
                with archive.open(name) as stream, out.open("xb") as f:
                    copyfileobj(stream, f)
                if hashfile(out) != digest:
                    raise ValueError("备份内容校验失败")
        with closing(sqlite3.connect(stage / "reviews.sqlite")) as db:
            if db.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                raise ValueError("数据库校验失败")
            for (p,) in db.execute("SELECT DISTINCT path FROM records").fetchall():
                if p not in manifest or not p.startswith("media/"):
                    raise ValueError("缺少记录关联的视频")
                db.execute(
                    "UPDATE records SET path=? WHERE path=?", (str(destination / p), p)
                )
            db.execute(
                "UPDATE settings SET value=? WHERE name='session_key'",
                (secrets.token_hex(32),),
            )
            audit(db, "系统", "从备份恢复", source.name)
            db.commit()
        stage.rename(destination)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=["init", "ensure", "backup", "restore"])
    parser.add_argument("path", type=Path)
    parser.add_argument("destination", type=Path, nargs="?")
    args = parser.parse_args()
    if args.command == "restore":
        if args.destination is None:
            parser.error("恢复需要给出新数据目录")
        restore(args.path, args.destination)
        return
    from .app import app

    with app.app_context():
        if args.command == "ensure":
            args.path.parent.mkdir(parents=True, exist_ok=True)
            initialize_accounts(args.path, ensure=True)
        elif args.command == "init":
            initialize_accounts(args.path)
        else:
            args.path.parent.mkdir(exist_ok=True, parents=True)
            # 同目录临时文件：硬链接发布成功前不占用目标名，也不会覆盖已有备份。
            import os

            with tempfile.TemporaryDirectory(dir=args.path.parent) as tmp:
                staged = Path(tmp) / "backup.zip"
                backup(staged)
                if os.name == "nt":
                    staged.rename(args.path)
                else:
                    os.link(staged, args.path)


if __name__ == "__main__":
    main()
