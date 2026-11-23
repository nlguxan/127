import re
from contextlib import closing
from decimal import Decimal, InvalidOperation

from flask import Blueprint, abort, g, redirect, render_template, request
from werkzeug.security import generate_password_hash

from .security import ROLES, allow, confirmation, create_user
from .store import audit, database, dump, latest_configs, limits, now, transaction

management = Blueprint("manage", __name__)


def change_detail(before, after):
    before = before or {}
    return dump(
        {
            key: [before.get(key), value]
            for key, value in after.items()
            if before.get(key) != value
        }
    )


@management.route("/admin", methods=["GET", "POST"])
@allow("admin")
def admin():
    if request.method == "POST":
        f = request.form
        with transaction() as db:
            if f.get("kind") == "medium":
                identifier = f.get("medium", "").strip()
                status = f.get("event", "")
                if not identifier or status not in ("接入", "归还"):
                    abort(400, "填写介质编号并选择状态")
                audit(db, g.user["code"], "介质" + status, identifier)
            elif f.get("kind") == "settings":
                previous = dict(
                    db.execute(
                        "SELECT name,value FROM settings WHERE name IN ('timeout','confidence','unstable')"
                    )
                )
                updated = {}
                for name, lo, hi in [
                    ("timeout", 1, 1440),
                    ("confidence", 0, 1),
                    ("unstable", 2, 3600),
                ]:
                    try:
                        v = float(f[name]) if name == "confidence" else int(f[name])
                    except (KeyError, ValueError):
                        abort(400, "参数格式有误")
                    if not lo <= v <= hi:
                        abort(400, "参数超出范围")
                    updated[name] = str(v)
                    db.execute(
                        "UPDATE settings SET value=? WHERE name=?", (str(v), name)
                    )
                audit(
                    db,
                    g.user["code"],
                    "修改系统参数",
                    detail=change_detail(previous, updated),
                )
            else:
                code = f.get("code", "").strip()
                kind = f.get("kind")
                old = db.execute("SELECT * FROM users WHERE code=?", (code,)).fetchone()
                if kind not in ("create", "profile", "password"):
                    abort(400, "请选择账号操作")
                if kind == "create" and old:
                    abort(409, "账号已存在")
                if kind != "create" and not old:
                    abort(404, "账号不存在")
                if kind in ("password", "create") and len(f.get("password", "")) < 10:
                    abort(400, "密码至少 10 位")
                if kind == "password":
                    db.execute(
                        "UPDATE users SET password=?,epoch=epoch+1 WHERE code=?",
                        (generate_password_hash(f["password"]), code),
                    )
                    audit(db, g.user["code"], "重置密码", code)
                else:
                    name = f.get("name", "").strip()
                    role = f.get("role")
                    active = int(f.get("active") == "on")
                    if (
                        not re.fullmatch(r"[A-Za-z0-9_-]{1,32}", code)
                        or not name
                        or role not in ROLES
                    ):
                        abort(400, "请核对账号、姓名及角色")
                    if code == g.user["code"] and (not active or role != "admin"):
                        abort(400, "当前管理员须保持启用")
                    if kind == "create":
                        create_user(db, code, name, role, f["password"])
                        db.execute(
                            "UPDATE users SET active=? WHERE code=?", (active, code)
                        )
                    else:
                        if str(old["epoch"]) != f.get("epoch"):
                            abort(409, "账号已更新，请刷新")
                        db.execute(
                            "UPDATE users SET name=?,role=?,active=?,epoch=epoch+1 WHERE code=?",
                            (name, role, active, code),
                        )
                    audit(
                        db,
                        g.user["code"],
                        "新增账号" if kind == "create" else "维护账号",
                        code,
                        change_detail(
                            dict(old) if old else {},
                            dict(role=role, active=active, name=name),
                        ),
                    )
        return redirect("/admin")
    with closing(database()) as db:
        users = db.execute(
            "SELECT code,name,active,role,epoch FROM users ORDER BY code"
        ).fetchall()
        settings = dict(
            db.execute("SELECT name,value FROM settings WHERE name!='session_key'")
        )
        page = max(1, request.args.get("page", 1, type=int))
        log_term = request.args.get("log", "")
        logs = db.execute(
            "SELECT * FROM audit WHERE actor LIKE ? OR action LIKE ? OR target LIKE ? ORDER BY id DESC LIMIT 100 OFFSET ?",
            ("%" + log_term + "%",) * 3 + ((page - 1) * 100,),
        ).fetchall()
    return render_template("admin.html", users=users, settings=settings, logs=logs)


@management.get("/admin/audit.csv")
@allow("admin")
def export_audit():
    import csv
    import io

    from flask import send_file

    term = "%" + request.args.get("log", "") + "%"
    output = io.StringIO(newline="")
    writer = csv.writer(output)
    writer.writerow(["时间", "账号", "动作", "对象", "说明"])
    with transaction() as db:
        for row in db.execute(
            "SELECT at,actor,action,target,detail FROM audit WHERE actor LIKE ? OR action LIKE ? OR target LIKE ? ORDER BY id",
            (term, term, term),
        ):
            writer.writerow(
                [
                    "'" + v
                    if isinstance(v, str)
                    and v.lstrip().startswith(("=", "+", "-", "@"))
                    else v
                    for v in row
                ]
            )
        audit(db, g.user["code"], "导出操作日志")
    return send_file(
        io.BytesIO(output.getvalue().encode("utf-8-sig")),
        mimetype="text/csv",
        as_attachment=True,
        download_name="操作日志.csv",
    )


def decimals(raw):
    values = [s.strip() for s in raw.replace("，", ",").split(",")]
    if any(
        not re.fullmatch(r"[0-9]{1,8}(?:\.[0-9]{1,8})?", s) or Decimal(s) <= 0
        for s in values
    ):
        raise ValueError("配置数值须为正十进制数")
    return values


@management.route("/config", methods=["GET", "POST"])
@allow("reviewer")
def config():
    if request.method == "POST":
        f = request.form
        with transaction() as db:
            if f.get("kind") == "box":
                code = f.get("code", "").strip() or "FM2512921"
                if not re.fullmatch("[A-Za-z0-9]{1,10}", code):
                    abort(400, "砝码盒号须为 1 至 10 位字母或数字")
                try:
                    weights = decimals(f.get("weights", ""))
                except ValueError as exc:
                    abort(400, str(exc))
                if len(weights) != 3 or len(set(map(Decimal, weights))) != 3:
                    abort(400, "请填写三个不同标称值")
                ver = db.execute(
                    "SELECT COALESCE(MAX(revision),0) FROM boxes WHERE code=?", (code,)
                ).fetchone()[0]
                if str(ver) != f.get("version"):
                    abort(409, "盒号或版本已变化")
                if ver and f.get("active") != "on":
                    page = confirmation(f"确认将砝码盒 {code} 保存为停用状态？")
                    if page:
                        return page
                from .store import catalog

                previous = next(
                    (b for b in catalog(db, "boxes") if b["code"] == code), {}
                )
                body = dict(
                    code=code,
                    weights=weights,
                    active=f.get("active") == "on",
                    effective=now(),
                    revision=ver + 1,
                )
                db.execute(
                    "INSERT INTO boxes VALUES(?,?,?)", (code, ver + 1, dump(body))
                )
                audit(
                    db,
                    g.user["code"],
                    "确认砝码盒版本",
                    code,
                    change_detail(previous, body),
                )
            elif f.get("kind") == "template":
                ver = db.execute("SELECT MAX(revision) FROM templates").fetchone()[0]
                if str(ver) != f.get("version"):
                    abort(409, "模板已更新")
                tpl = {
                    k: f.get(k, "").strip()
                    for k in ("title", "layout", "extra", "note_label")
                }
                if (
                    not tpl["title"]
                    or not tpl["note_label"]
                    or tpl["layout"] not in ("纵向", "横向")
                ):
                    abort(400, "模板字段无效")
                from .store import catalog

                previous = next(iter(catalog(db, "templates")), {})
                tpl.update(revision=ver + 1, effective=now())
                db.execute("INSERT INTO templates VALUES(?,?)", (ver + 1, dump(tpl)))
                audit(
                    db,
                    g.user["code"],
                    "更新记录模板",
                    str(ver + 1),
                    change_detail(previous, tpl),
                )
            else:
                cfg = {
                    k: f.get(k, "").strip()
                    for k in (
                        "code",
                        "uid",
                        "department",
                        "box",
                        "mode",
                        "manufacturer",
                        "model",
                        "serial",
                        "firmware",
                    )
                }
                cfg["screen_unit_supported"] = f.get("screen_unit_supported", "两者")
                cfg["has_screen_datetime"] = f.get("has_screen_datetime", "未知")
                if cfg["screen_unit_supported"] not in ("g", "mg", "两者") or cfg[
                    "has_screen_datetime"
                ] not in ("是", "否", "未知"):
                    abort(400, "屏幕配置无效")
                cfg["box"] = cfg["box"] or "FM2512921"
                if (
                    not re.fullmatch("[A-Za-z0-9]{1,20}", cfg["uid"])
                    or not re.fullmatch("[A-Za-z0-9]{1,10}", cfg["box"])
                    or not re.fullmatch("[A-Za-z0-9_-]{1,20}", cfg["code"])
                ):
                    abort(400, "设备或砝码盒编号格式有误")
                if not cfg["department"] or cfg["mode"] not in (
                    "手动触发",
                    "自动触发",
                    "NA",
                ):
                    abort(400, "请核对科室和内部校正方式")
                try:
                    for k in ("weights", "divisions", "ranges"):
                        cfg[k] = decimals(f.get(k, ""))
                    groups = [int(v) - 1 for v in f.get("groups", "").split(",")]
                    if (
                        len(cfg["weights"]) != 3
                        or len(set(map(Decimal, cfg["weights"]))) != 3
                        or len(groups) != 3
                        or len(cfg["ranges"]) not in (1, 2)
                        or len(cfg["ranges"]) != len(cfg["divisions"])
                    ):
                        raise ValueError("须配置三种砝码和一至两个量程")
                    if len(set(map(Decimal, cfg["ranges"]))) != len(cfg["ranges"]):
                        raise ValueError("各量程上限必须不同")
                    if any(
                        not 0 <= i < len(cfg["ranges"])
                        or Decimal(w) > Decimal(cfg["ranges"][i])
                        for w, i in zip(cfg["weights"], groups)
                    ):
                        raise ValueError("砝码与量程不匹配")
                    cfg["groups"] = groups
                    cfg["limits"] = [limits(w) for w in cfg["weights"]]
                    entered = f.get("limits", "").strip()
                    if entered and [Decimal(x) for x in decimals(entered)] != [
                        Decimal(x) for pair in cfg["limits"] for x in pair
                    ]:
                        raise ValueError("填写的限度与 ±0.05% 计算结果不一致，请核对")
                except (ValueError, InvalidOperation) as exc:
                    abort(400, str(exc))
                configs = latest_configs(db)
                if any(
                    c["uid"] == cfg["uid"] and c["code"] != cfg["code"] for c in configs
                ):
                    abort(400, "设备唯一号已使用")
                from .store import box_status

                if f.get("active") == "on" and not box_status(db, cfg):
                    abort(400, "请先维护对应的有效砝码盒及三个标称值")
                old = next((c for c in configs if c["code"] == cfg["code"]), None)
                revision = db.execute(
                    "SELECT COALESCE(MAX(revision),0) FROM configs WHERE code=?",
                    (cfg["code"],),
                ).fetchone()[0]
                if f.get("version") != str(revision):
                    abort(409, "设备版本已变化，请刷新")
                if old and f.get("active") != "on":
                    page = confirmation(f"确认将设备 {cfg['code']} 保存为停用状态？")
                    if page:
                        return page
                cfg.update(
                    active=f.get("active") == "on",
                    revision=revision + 1,
                    effective=now(),
                )
                db.execute(
                    "INSERT INTO configs VALUES(?,?,?)",
                    (cfg["code"], revision + 1, dump(cfg)),
                )
                audit(
                    db,
                    g.user["code"],
                    "确认设备及砝码盒配置",
                    cfg["code"],
                    change_detail(old, cfg),
                )
        return redirect("/config")
    with closing(database()) as db:
        configs = latest_configs(db)
        from .store import DEFAULT_TEMPLATE, catalog

        templates = catalog(db, "templates")
        tpl = (
            templates[0]
            if templates
            else dict(
                DEFAULT_TEMPLATE,
                revision=db.execute(
                    "SELECT COALESCE(MAX(revision),0) FROM templates"
                ).fetchone()[0],
            )
        )
        boxes = catalog(db, "boxes")
        revisions = db.execute(
            "SELECT at,actor,action,target,detail FROM audit WHERE action IN ('确认砝码盒版本','确认设备及砝码盒配置','更新记录模板') ORDER BY id DESC"
        ).fetchall()
    return render_template(
        "config.html", configs=configs, tpl=tpl, boxes=boxes, revisions=revisions
    )


@management.post("/backup")
@allow("admin")
def download_backup():
    import tempfile

    from flask import send_file

    from .maintenance import backup

    stream = tempfile.TemporaryFile()
    try:
        try:
            backup(stream)
        except (OSError, ValueError) as exc:
            message = (
                str(exc) if isinstance(exc, ValueError) else "读取视频或写入备份失败"
            )
            with transaction() as db:
                audit(db, g.user["code"], "备份失败", detail=message)
            abort(503, message)
        with transaction() as db:
            audit(db, g.user["code"], "创建完整备份")
        stream.seek(0)
        response = send_file(
            stream,
            mimetype="application/zip",
            as_attachment=True,
            download_name="校验系统备份.zip",
        )
        response.call_on_close(stream.close)
        return response
    except BaseException:
        stream.close()
        raise


@management.post("/rehearsal")
@allow("admin")
def rehearsal():
    from pathlib import Path
    from tempfile import TemporaryDirectory

    from .maintenance import backup, restore

    with TemporaryDirectory() as folder:
        archive = Path(folder) / "drill.zip"
        try:
            backup(archive)
            restore(archive, Path(folder) / "restored")
        except Exception as exc:
            with transaction() as db:
                audit(
                    db,
                    g.user["code"],
                    "恢复演练失败",
                    detail=f"{type(exc).__name__}: {str(exc)[:200]}",
                )
            abort(503, "恢复演练失败，请检查视频和备份空间")
    with transaction() as db:
        audit(db, g.user["code"], "恢复演练通过", detail="视频哈希及数据库完整性已校验")
    return redirect("/admin")
