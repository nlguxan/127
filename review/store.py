"""本地数据库、需求基线配置和升级。"""

import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime
from decimal import Decimal
from pathlib import Path

from flask import current_app


def now():
    return datetime.now().astimezone().isoformat(timespec="seconds")


def dump(value):
    return json.dumps(value, ensure_ascii=False)


def limits(weight):
    w = Decimal(str(weight))
    return [format(w * factor, "f") for factor in (Decimal(".9995"), Decimal("1.0005"))]


def seed_config(code):
    first = code == "F001"
    weights = ["200", "50", "10"] if first else ["100", "20", "2"]
    return dict(
        code=code,
        uid="DZTP170911C" if first else "SJS2605002",
        department="化学室",
        box="FM2512920" if first else "FM2512921",
        mode="手动触发",
        weights=weights,
        ranges=["220"] if first else ["120", "40"],
        divisions=["0.1"] if first else ["0.1", "0.01"],
        groups=[0, 0, 0] if first else [0, 1, 1],
        limits=[limits(w) for w in weights],
        manufacturer="",
        model="",
        serial="",
        firmware="",
        active=True,
        revision=1,
    )


DEFAULT_TEMPLATE = dict(
    title="电子天平日常校验记录", note_label="备注", layout="纵向", extra="", revision=1
)


def audit(db, actor, action, target="", detail=""):
    db.execute(
        "INSERT INTO audit(at,actor,action,target,detail) VALUES(?,?,?,?,?)",
        (now(), actor, action, target, detail),
    )


def database():
    folder = Path(current_app.config["DATA"])
    folder.mkdir(exist_ok=True, parents=True)
    db = sqlite3.connect(folder / "reviews.sqlite", timeout=30)
    db.row_factory = sqlite3.Row
    if db.execute("PRAGMA user_version").fetchone()[0] == 0:
        try:
            db.execute("BEGIN IMMEDIATE")
            if db.execute("PRAGMA user_version").fetchone()[0] == 0:
                initialize(db)
            db.commit()
        except BaseException:
            db.close()
            raise
    if db.execute("PRAGMA user_version").fetchone()[0] < 2:
        try:
            db.execute("BEGIN IMMEDIATE")
            if db.execute("PRAGMA user_version").fetchone()[0] < 2:
                db.execute(
                    "CREATE TABLE IF NOT EXISTS archives(id TEXT PRIMARY KEY,pdf BLOB NOT NULL)"
                )
                db.execute(
                    "CREATE TABLE photos(id TEXT PRIMARY KEY,image BLOB NOT NULL)"
                )
                db.execute(
                    "CREATE TABLE boxes(code TEXT,revision INTEGER,body TEXT,PRIMARY KEY(code,revision))"
                )
                for cfg in latest_configs(db):
                    payload = dict(
                        code=cfg["box"],
                        active=True,
                        revision=1,
                        weights=cfg["weights"],
                        effective=now(),
                    )
                    db.execute(
                        "INSERT OR IGNORE INTO boxes VALUES(?,1,?)",
                        (cfg["box"], dump(payload)),
                    )
                db.execute("PRAGMA user_version=2")
            db.commit()
        except BaseException:
            db.close()
            raise
    return db


def initialize(db):
    db.execute("""CREATE TABLE IF NOT EXISTS records
               (id TEXT PRIMARY KEY,name TEXT,path TEXT,device TEXT,analysis TEXT,rows TEXT,history TEXT,version INTEGER)""")
    columns = {row[1] for row in db.execute("PRAGMA table_info(records)")}
    for col, default in [
        ("owner", ""),
        ("state", "草稿"),
        ("meta", "{}"),
        ("config", "{}"),
        ("template", "{}"),
        ("parent", ""),
    ]:
        if col in columns:
            continue
        db.execute(
            f"ALTER TABLE records ADD COLUMN {col} TEXT NOT NULL DEFAULT '{default}'"
        )
    db.execute(
        "CREATE TABLE users(code TEXT PRIMARY KEY,name TEXT,role TEXT,password TEXT,active INTEGER,epoch INTEGER DEFAULT 0)"
    )
    db.execute(
        "CREATE TABLE audit(id INTEGER PRIMARY KEY,at TEXT,actor TEXT,action TEXT,target TEXT,detail TEXT)"
    )
    db.execute(
        "CREATE TABLE configs(code TEXT,revision INTEGER,body TEXT,PRIMARY KEY(code,revision))"
    )
    db.execute("CREATE TABLE settings(name TEXT PRIMARY KEY,value TEXT)")
    db.execute("CREATE TABLE templates(revision INTEGER PRIMARY KEY,body TEXT)")
    db.execute("INSERT INTO templates VALUES(1,?)", (dump(DEFAULT_TEMPLATE),))
    for code in ("F001", "F002"):
        body = dump(seed_config(code))
        db.execute("INSERT INTO configs VALUES(?,1,?)", (code, body))
        db.execute(
            "UPDATE records SET config=? WHERE device=? AND (config IS NULL OR trim(config) IN ('','{}'))",
            (body, code),
        )
    db.execute(
        "UPDATE records SET template=? WHERE template IS NULL OR trim(template) IN ('','{}')",
        (dump(DEFAULT_TEMPLATE),),
    )
    db.execute("INSERT INTO settings VALUES('timeout','30')")
    db.execute("INSERT INTO settings VALUES('confidence','0.8')")
    db.execute("INSERT INTO settings VALUES('unstable','10')")
    db.execute("PRAGMA user_version=1")


@contextmanager
def transaction():
    db = database()
    try:
        db.execute("BEGIN IMMEDIATE")
        yield db
        db.commit()
    finally:
        db.close()


def latest_configs(db):
    return [
        json.loads(r[0])
        for r in db.execute("""SELECT body FROM configs c WHERE revision=
        (SELECT MAX(revision) FROM configs WHERE code=c.code) ORDER BY code""")
    ]


def fetch(db, key):
    from flask import abort

    return db.execute("SELECT * FROM records WHERE id=?", (key,)).fetchone() or abort(
        404
    )


def box_status(db, cfg):
    row = db.execute(
        "SELECT body FROM boxes WHERE code=? ORDER BY revision DESC LIMIT 1",
        (cfg["box"],),
    ).fetchone()
    if not row:
        return None
    box = json.loads(row[0])
    return (
        box
        if box["active"]
        and set(map(Decimal, box["weights"])) == set(map(Decimal, cfg["weights"]))
        else None
    )
