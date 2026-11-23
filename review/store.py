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
        screen_unit_supported="g" if first else "两者",
        has_screen_datetime="未知",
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
                    "CREATE TABLE IF NOT EXISTS photos(id TEXT PRIMARY KEY,image BLOB NOT NULL)"
                )
                db.execute(
                    "CREATE TABLE IF NOT EXISTS boxes(code TEXT,revision INTEGER,body TEXT,PRIMARY KEY(code,revision))"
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
                audit(db, "系统", "数据库升级", detail="结构版本 1 → 2")
                db.execute("PRAGMA user_version=2")
            db.commit()
        except BaseException:
            db.close()
            raise
    db.execute(
        "CREATE INDEX IF NOT EXISTS records_parent_state ON records(parent,state)"
    )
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
        "CREATE TABLE IF NOT EXISTS users(code TEXT PRIMARY KEY,name TEXT,role TEXT,password TEXT,active INTEGER,epoch INTEGER DEFAULT 0)"
    )
    db.execute(
        "CREATE TABLE IF NOT EXISTS audit(id INTEGER PRIMARY KEY,at TEXT,actor TEXT,action TEXT,target TEXT,detail TEXT)"
    )
    db.execute(
        "CREATE TABLE IF NOT EXISTS configs(code TEXT,revision INTEGER,body TEXT,PRIMARY KEY(code,revision))"
    )
    db.execute("CREATE TABLE IF NOT EXISTS settings(name TEXT PRIMARY KEY,value TEXT)")
    db.execute(
        "CREATE TABLE IF NOT EXISTS templates(revision INTEGER PRIMARY KEY,body TEXT)"
    )
    user_columns = {r[1] for r in db.execute("PRAGMA table_info(users)")}
    if "epoch" not in user_columns:
        db.execute("ALTER TABLE users ADD COLUMN epoch INTEGER DEFAULT 0")
    required = {
        "records": "id name path device analysis rows history version",
        "users": "code name role password active",
        "audit": "id at actor action target detail",
        "settings": "name value",
        "templates": "revision body",
        "configs": "code revision body",
    }
    for table, fields in required.items():
        columns = {r[1] for r in db.execute(f"PRAGMA table_info({table})")}
        missing = set(fields.split()) - columns
        if missing:
            raise ValueError(
                f"旧库 {table} 缺少列 {', '.join(sorted(missing))}，请从备份核对结构"
            )
    db.execute("INSERT OR IGNORE INTO templates VALUES(1,?)", (dump(DEFAULT_TEMPLATE),))
    for code in ("F001", "F002"):
        body = dump(seed_config(code))
        db.execute("INSERT OR IGNORE INTO configs VALUES(?,1,?)", (code, body))
        db.execute(
            "UPDATE records SET config=? WHERE device=? AND (config IS NULL OR trim(config) IN ('','{}'))",
            (body, code),
        )
    db.execute(
        "UPDATE records SET template=? WHERE template IS NULL OR trim(template) IN ('','{}')",
        (dump(DEFAULT_TEMPLATE),),
    )
    db.execute("INSERT OR IGNORE INTO settings VALUES('timeout','30')")
    db.execute("INSERT OR IGNORE INTO settings VALUES('confidence','0.8')")
    db.execute("INSERT OR IGNORE INTO settings VALUES('unstable','10')")
    for col, fallback in [
        ("meta", "{}"),
        ("rows", "[]"),
        ("history", "[]"),
        ("analysis", "{}"),
    ]:
        db.execute(
            f"UPDATE records SET {col}=? WHERE {col} IS NULL OR trim({col}) IN ('','null')",
            (fallback,),
        )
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


def setting(db, name):
    specs = {
        "timeout": (int, 1, 1440, 30),
        "confidence": (float, 0, 1, 0.8),
        "unstable": (int, 2, 3600, 10),
    }
    convert, lo, hi, default = specs[name]
    row = db.execute("SELECT value FROM settings WHERE name=?", (name,)).fetchone()
    try:
        value = convert(row[0]) if row else default
        if lo <= value <= hi:
            return value
    except (TypeError, ValueError, OverflowError):
        pass
    return default


def catalog(db, table):
    from flask import g

    queries = {
        "templates": "SELECT rowid AS rid,* FROM templates ORDER BY revision DESC LIMIT 1",
        "configs": "SELECT rowid AS rid,* FROM configs c WHERE revision=(SELECT MAX(revision) FROM configs WHERE code=c.code) ORDER BY code",
        "boxes": "SELECT rowid AS rid,* FROM boxes c WHERE revision=(SELECT MAX(revision) FROM boxes WHERE code=c.code) ORDER BY code",
    }
    values = []
    for row in db.execute(queries[table]):
        try:
            obj = json.loads(row["body"])
            if not isinstance(obj, dict) or obj.get("revision") != row["revision"]:
                raise ValueError("版本字段无效")
            if table == "templates":
                if not all(
                    isinstance(obj.get(k), str)
                    for k in DEFAULT_TEMPLATE
                    if k != "revision"
                ) or obj["layout"] not in ("横向", "纵向"):
                    raise ValueError("模板字段无效")
            else:
                if obj.get("code") != row["code"] or not isinstance(
                    obj.get("active"), bool
                ):
                    raise ValueError("编号或状态无效")
                weights = obj["weights"]
                if (
                    not isinstance(weights, list)
                    or len(weights) != 3
                    or not all(isinstance(w, str) for w in weights)
                    or any(
                        not Decimal(w).is_finite() or Decimal(w) <= 0 for w in weights
                    )
                ):
                    raise ValueError("砝码配置无效")
                if table == "configs":
                    if not all(
                        isinstance(obj.get(k), str) and obj[k]
                        for k in ("uid", "box", "department", "mode")
                    ):
                        raise ValueError("设备字段缺失")
                    ranges = obj["ranges"]
                    if (
                        not isinstance(ranges, list)
                        or not isinstance(obj.get("divisions"), list)
                        or not all(
                            isinstance(v, str) for v in [*ranges, *obj["divisions"]]
                        )
                    ):
                        raise ValueError("量程与分度值须为十进制文本")

                    if (
                        len(ranges) not in (1, 2)
                        or len(obj["divisions"]) != len(ranges)
                        or len(obj["groups"]) != 3
                        or any(
                            type(i) is not int or not 0 <= i < len(ranges)
                            for i in obj["groups"]
                        )
                    ):
                        raise ValueError("量程配置无效")
                    if any(
                        not Decimal(v).is_finite() or Decimal(v) <= 0
                        for v in [*ranges, *obj["divisions"]]
                    ) or [[Decimal(v) for v in pair] for pair in obj["limits"]] != [
                        [Decimal(v) for v in limits(w)] for w in weights
                    ]:
                        raise ValueError("分度值或限度无效")
            values.append(obj)
        except (ValueError, KeyError, TypeError, ArithmeticError) as exc:
            msg = f"{table} 第 {row['rid']} 行配置不可用：{exc}"
            if "catalog_errors" not in g:
                g.catalog_errors = []
            if msg not in g.catalog_errors:
                g.catalog_errors.append(msg)
            current_app.logger.warning(msg)
    return values


def latest_configs(db):
    return catalog(db, "configs")


def fetch(db, key):
    from flask import abort

    return db.execute("SELECT * FROM records WHERE id=?", (key,)).fetchone() or abort(
        404
    )


def box_status(db, cfg):
    box = next((b for b in catalog(db, "boxes") if b["code"] == cfg["box"]), None)
    if box is None:
        return None
    return (
        box
        if box["active"]
        and set(map(Decimal, box["weights"])) == set(map(Decimal, cfg["weights"]))
        else None
    )
