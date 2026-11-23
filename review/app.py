"""实验室内网服务。入口 python -m review.app。"""

import json
import os
import re
import secrets
import time
from contextlib import closing
from datetime import datetime
from pathlib import Path
from uuid import uuid4

from flask import (
    Flask,
    abort,
    g,
    redirect,
    render_template,
    request,
    send_file,
    session,
    url_for,
)
from werkzeug.exceptions import HTTPException
from werkzeug.security import check_password_hash

from .analysis import analyze
from .domain import ACTIONS, STATUSES, details, problems
from .management import management
from .media import capture_time, cards
from .queries import filtered
from .reports import reports
from .security import allow, confirmation, install
from .store import audit, database, dump, fetch, latest_configs, now, transaction

ROOT = Path(__file__).resolve().parents[1]
SAMPLES = ROOT / "图片视频"
app = Flask(__name__)
app.config.update(
    DATA=Path(os.environ.get("BALANCE_DATA", ROOT / ".review-data")),
    MAX_CONTENT_LENGTH=256 * 1024 * 1024,
    SESSION_COOKIE_SAMESITE="Lax",
)
with app.app_context(), transaction() as db:
    from .store import setting

    for name in ("timeout", "confidence", "unstable"):
        v = str(setting(db, name))
        previous = db.execute(
            "SELECT value FROM settings WHERE name=?", (name,)
        ).fetchone()
        if not previous or previous[0] != v:
            db.execute("INSERT OR REPLACE INTO settings VALUES(?,?)", (name, v))
            audit(db, "系统", "修复系统参数", name, v)
    db.execute(
        "INSERT OR IGNORE INTO settings VALUES('session_key',?)",
        (secrets.token_hex(32),),
    )
    db.execute(
        "UPDATE settings SET value=? WHERE name='session_key' AND (value IS NULL OR value='')",
        (secrets.token_hex(32),),
    )
    app.secret_key = db.execute(
        "SELECT value FROM settings WHERE name='session_key'"
    ).fetchone()[0]


@app.template_filter("record_start")
def record_start(raw):
    try:
        meta = json.loads(raw or "{}")
        return meta.get("start", "") if isinstance(meta, dict) else ""
    except ValueError:
        return ""


app.jinja_env.filters["fromjson"] = json.loads
install(app)
progress = {}


def record(key):
    with closing(database()) as db:
        return fetch(db, key)


@app.errorhandler(HTTPException)
def error(err):
    if err.code == 403 and g.get("user"):
        with transaction() as db:
            audit(db, g.user["code"], "拒绝访问", request.path)
    return render_template("error.html", message=err.description), err.code


@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        code = request.form.get("code", "").strip()
        with transaction() as db:
            user = db.execute(
                "SELECT * FROM users WHERE code=? AND active=1", (code,)
            ).fetchone()
            ok = user and check_password_hash(
                user["password"], request.form.get("password", "")
            )
            audit(db, code[:40], "登录成功" if ok else "登录失败")
        if not ok:
            return render_template("login.html", error="账号、密码或启用状态有误"), 401
        session.clear()
        session.update(user=code, epoch=user["epoch"], last=int(time.time()))
        return redirect("/")
    return render_template("login.html")


@app.post("/logout")
def logout():
    with transaction() as db:
        audit(db, g.user["code"], "退出")
    session.clear()
    return redirect("/login")


@app.get("/")
def index():
    if g.user["role"] == "admin":
        return redirect("/admin")
    with closing(database()) as db:
        records = filtered(db, summary=True)
        configs = latest_configs(db)
        exportable = filtered(db, True) if g.user["role"] == "reviewer" else []
        export_errors = [f"{r['id']}：{err}" for r in exportable for err in problems(r)]
        can_export = bool(exportable) and not export_errors
    if not request.args and g.user["role"] == "operator":
        records = [r for r in records if r["owner"] in ("", g.user["code"])]
    return render_template(
        "index.html",
        records=records,
        configs=configs,
        states=STATUSES[1:] if g.user["role"] == "reviewer" else STATUSES,
        export_errors=export_errors,
        can_export=can_export,
        samples=sorted(p.name for p in SAMPLES.glob("*.mp4")),
        job=uuid4().hex,
    )


@app.get("/progress/<job>")
@allow("operator")
def job_progress(job):
    return {"percent": progress.get((g.user["code"], job), 0)}


def encoded_frame(capture, seconds):
    import cv2

    capture.set(cv2.CAP_PROP_POS_MSEC, seconds * 1000)
    ok, frame = capture.read()
    if not ok:
        return None
    ok, encoded = cv2.imencode(".jpg", frame)
    return encoded.tobytes() if ok else None


def prior_import(db, actor, device, job):
    if not job:
        return None
    return db.execute(
        """SELECT id FROM records WHERE owner=? AND device=? AND parent=''
        AND json_extract(CASE WHEN json_valid(meta) THEN meta END,'$.import_job')=? LIMIT 1""",
        (actor, device, job),
    ).fetchone()


@app.post("/import")
@allow("operator")
def import_video():
    device = request.form.get("device", "")
    actor = g.user["code"]
    with closing(database()) as db:
        previous = prior_import(db, actor, device, request.form.get("job"))
        if previous:
            return redirect(url_for("show", key=previous[0]))
        cfg = next(
            (c for c in latest_configs(db) if c["code"] == device and c["active"]), None
        )
        from .store import box_status

        if cfg:
            box = box_status(db, cfg)
            if not box:
                abort(400, "砝码盒已停用或配置不匹配")
            cfg["box_revision"] = box["revision"]
        from .store import catalog, setting

        templates = catalog(db, "templates")
        if not templates:
            abort(409, "当前模板不可用，请核对清单")
        tpl = dump(templates[0])
        confidence = setting(db, "confidence")
        unstable = setting(db, "unstable")
    if not cfg:
        abort(400, "请选择有效天平")
    key = uuid4().hex
    upload = request.files.get("video")
    uploaded = bool(upload and upload.filename)
    if uploaded:
        name = Path(upload.filename).name
        if not name.lower().endswith(".mp4"):
            abort(400, "请选择 MP4 视频")
        path = Path(app.config["DATA"]) / "videos" / (key + ".mp4")
        path.parent.mkdir(exist_ok=True)
    else:
        name = request.form.get("sample", "")
        if name not in {p.name for p in SAMPLES.glob("*.mp4")}:
            abort(400, "请选择视频")
        path = SAMPLES / name
    job = (actor, request.form.get("job", key))

    def update(value):
        progress[job] = value

    try:
        if uploaded:
            upload.save(path)
        update(1)
        result = analyze(
            path,
            device,
            weights=cfg["weights"],
            progress=lambda p: update(2 + int(p * 0.8)),
        )
        result["cards"] = cards.scan(path, confidence)
        result["unstable"] = unstable
        meta = dict(
            start=capture_time(path),
            remark="无",
            person=result["cards"].get("person", ""),
            card=result["cards"].get("card", ""),
            size=path.stat().st_size,
            import_job=job[1],
        )
        rows = []
        for i in range(9):
            row = dict(value="", unit="g", time="", sop=False)
            if len(result["selected"]) == 9:
                r = result["intervals"][result["selected"][i]]
                row.update(
                    value=r["value"], unit=r["unit"], time=str(r["end"]), sop=r["sop"]
                )
            rows.append(row)
        import cv2

        frames = []
        capture = cv2.VideoCapture(str(path))
        try:
            for row in rows:
                if row["time"]:
                    offset = float(row["time"])
                    data = encoded_frame(capture, offset)
                    if data is not None:
                        frames.append((f"frame:{key}:{offset}", data))
        finally:
            capture.release()
        with transaction() as db:
            previous = prior_import(db, actor, device, job[1])
            if previous:
                if uploaded:
                    path.unlink(missing_ok=True)
                return redirect(url_for("show", key=previous[0]))
            db.execute(
                """INSERT INTO records(id,name,path,device,analysis,rows,history,version,owner,meta,config,template)
                         VALUES(?,?,?,?,?,?,'[]',0,?,?,?,?)""",
                (
                    key,
                    name,
                    str(path),
                    device,
                    dump(result),
                    dump(rows),
                    actor,
                    dump(meta),
                    dump(cfg),
                    tpl,
                ),
            )
            db.executemany("INSERT OR IGNORE INTO photos VALUES(?,?)", frames)
            audit(db, actor, "导入视频", key, name)
    except Exception as exc:
        if uploaded:
            path.unlink(missing_ok=True)
        with transaction() as db:
            audit(
                db, actor, "导入失败", name, f"{type(exc).__name__}: {str(exc)[:200]}"
            )
        if isinstance(exc, ValueError):
            abort(400, str(exc))
        raise
    finally:
        progress.pop(job, None)
    return redirect(url_for("show", key=key))


@app.get("/records/<key>")
@allow("operator", "reviewer")
def show(key):
    rec = visible_record(key)
    d = details(rec)
    if d["overall"] in ("配置缺失", "记录不完整"):
        with closing(database()) as db:
            returned = db.execute(
                "SELECT detail FROM audit WHERE target=? AND action='退回' ORDER BY id DESC LIMIT 1",
                (key,),
            ).fetchone()
        return render_template(
            "missing_config.html",
            rec=rec,
            rows=d["rows"],
            issue=d["overall"],
            opinion=returned[0] if returned else "",
        )
    return render_template(
        "show.html",
        rec=rec,
        result=d["analysis"],
        d=d,
        errors=problems(rec),
        history=d["history"],
        actions=ACTIONS,
        labels={
            "range": "量程",
            "sop": "稳定满 3 秒",
            "stable_checked": "稳定性确认",
            "verification": "核实依据",
            "identity_reason": "身份核实原因",
            "size": "文件大小",
            "extra": "附加字段",
            "receipt": "小票编号",
            "photo": "小票照片",
            "lims": "LIMS 来源",
            "time": "视频秒数",
            "unit": "单位",
            "value": "示值",
            "start": "拍摄时间",
            "remark": "备注",
            "internal": "内部校正",
            "external": "外部校正",
            "level": "水平",
            "clean": "清洁",
            "box": "盒号",
            "person": "人员编号",
            "card": "天平卡",
            "actions": "动作",
            "signed": "校验确认账号",
            "signed_at": "校验确认时间",
            "reviewer": "复核账号",
            "reviewed_at": "复核时间",
            "opinion": "复核意见",
        },
        editable=g.user["role"] == "operator"
        and rec["owner"] == g.user["code"]
        and rec["state"] != "已确认",
    )


def visible_record(key):
    rec = record(key)
    if rec["state"] == "草稿" and (
        g.user["role"] != "operator" or rec["owner"] not in ("", g.user["code"])
    ):
        abort(403, "仅原校验人员可打开草稿")
    return rec


@app.get("/records/<key>/photo/<int:index>")
@allow("operator", "reviewer")
def receipt_photo(key, index):
    import io

    rec = visible_record(key)
    with closing(database()) as db:
        rows = details(rec)["rows"]
        if (
            not 0 <= index < len(rows)
            or not isinstance(rows[index], dict)
            or not rows[index].get("photo")
        ):
            abort(404)
        image = db.execute(
            "SELECT image FROM photos WHERE id=?", (rows[index]["photo"],)
        ).fetchone()
    if not image:
        abort(404, "照片不存在")
    return send_file(io.BytesIO(image[0]), mimetype="image/jpeg")


@app.get("/records/<key>/keyframe/<int:index>")
@allow("operator", "reviewer")
def keyframe(key, index):
    import io

    import cv2

    rec = visible_record(key)
    rows = details(rec)["rows"]
    if not 0 <= index < min(len(rows), 9) or not isinstance(rows[index], dict):
        abort(404)
    try:
        seconds = float(rows[index]["time"])
        if not 0 <= seconds <= 999999:
            raise ValueError
    except (ValueError, KeyError, TypeError):
        abort(404, "缺少有效定位时间")
    photo_id = f"frame:{key}:{seconds}"
    with closing(database()) as db:
        cached = db.execute(
            "SELECT image FROM photos WHERE id=?", (photo_id,)
        ).fetchone()
    if cached:
        data = cached[0]
    else:
        cap = cv2.VideoCapture(rec["path"] or "")
        try:
            data = encoded_frame(cap, seconds)
            if data is None:
                abort(404, "原片缺少该帧")
        finally:
            cap.release()
        with transaction() as db:
            db.execute("INSERT OR IGNORE INTO photos VALUES(?,?)", (photo_id, data))
    return send_file(io.BytesIO(data), mimetype="image/jpeg")


@app.get("/records/<key>/video")
@allow("operator", "reviewer")
def video(key):
    rec = visible_record(key)
    if not rec["path"] or not Path(rec["path"]).is_file():
        abort(404, "原片不存在")
    return send_file(rec["path"], mimetype="video/mp4", conditional=True)


def current(db, key):
    rec = fetch(db, key)
    if request.form.get("version") != str(rec["version"]):
        abort(409, "记录已更新，请刷新后重试")
    return rec


def ownership(rec):
    if rec["owner"] != g.user["code"]:
        abort(403, "仅原校验人员可以修改")


def push_event(db, rec, state, meta, rows, action, reason):
    actor = g.user["code"]
    if state in ("待复核", "已确认"):
        evaluated = details(dict(rec, meta=dump(meta), rows=dump(rows), state=state))
        meta["judgment"] = {
            "overall": evaluated["overall"],
            "release": evaluated["release"],
            "measurements": [
                {"mass": str(r["mass"]), "passed": r["passed"], "limits": r["limits"]}
                for r in evaluated["rows"]
            ],
        }
    else:
        meta.pop("judgment", None)
    history = json.loads(rec["history"] or "[]") or []
    before = json.loads(rec["rows"])
    changes = [
        dict(row=i + 1, before=b, after=a)
        for i, (b, a) in enumerate(zip(before, rows))
        if b != a
    ]
    history.append(
        dict(
            at=now(),
            actor=actor,
            action=action,
            reason=reason,
            changes=changes,
            previous_meta=(json.loads(rec["meta"] or "{}") or {}),
            meta=meta,
            state=state,
        )
    )
    db.execute(
        "UPDATE records SET rows=?,history=?,meta=?,state=?,version=version+1 WHERE id=?",
        (dump(rows), dump(history), dump(meta), state, rec["id"]),
    )
    previous_meta = history[-1]["previous_meta"]

    def differences(before, after):
        return {
            k: [before.get(k), after.get(k)]
            for k in before.keys() | after.keys()
            if before.get(k) != after.get(k)
        }

    audit(
        db,
        actor,
        action,
        rec["id"],
        dump(
            {
                "原因": reason,
                "结果": state,
                "信息变更": differences(previous_meta, meta),
                "测量变更": [
                    {"行": c["row"], "字段": differences(c["before"], c["after"])}
                    for c in changes
                ],
            }
        ),
    )


@app.post("/records/<key>/save")
@allow("operator")
def save(key):
    form = request.form
    with transaction() as db:
        rec = current(db, key)
        ownership(rec)
        if rec["state"] == "已确认":
            abort(409, "记录已锁定，须新建更正版")
        if details(rec)["overall"] in ("配置缺失", "记录不完整"):
            abort(409, "记录不完整或缺少配置，请核对后重新导入")
        rows = json.loads(rec["rows"])
        meta = json.loads(rec["meta"] or "{}") or {}
        duration = json.loads(rec["analysis"] or "{}").get("duration")
        reason = form.get("reason", "").strip()
        changed = False
        for i, r in enumerate(rows):
            r.setdefault("sop", False)
            photo = request.files.get("photo" + str(i))
            if photo and photo.filename:
                import io

                from PIL import Image

                raw = photo.read(8 * 1024 * 1024 + 1)
                if len(raw) > 8 * 1024 * 1024:
                    abort(400, "单张小票照片最多 8 MB")
                try:
                    with Image.open(io.BytesIO(raw)) as img:
                        if img.width * img.height > 16000000:
                            abort(400, "照片分辨率过大")
                        img.thumbnail((1800, 1800))
                        buf = io.BytesIO()
                        img.convert("RGB").save(buf, "JPEG", quality=88)
                except (OSError, ValueError, Image.DecompressionBombError):
                    abort(400, "照片解码失败")
                photo_id = uuid4().hex
                db.execute("INSERT INTO photos VALUES(?,?)", (photo_id, buf.getvalue()))
                r["photo"] = photo_id
            for field in (
                "value",
                "unit",
                "time",
                "range",
                "stable_checked",
                "verification",
                "receipt",
                "lims",
            ):
                value = form.get(field + str(i), (r.get(field) or "")).strip()
                if value != r.get(field, "") and field in ("value", "unit", "time"):
                    changed = True
                    r["sop"] = False
                r[field] = value
            if r["unit"] not in ("g", "mg") or (
                r["value"]
                and not re.fullmatch(r"[+-]?[0-9]{1,8}(?:\.[0-9]{1,8})?", r["value"])
            ):
                abort(400, f"第 {i + 1} 行示值或单位无效")
            if bool(r["value"]) != bool(r["time"]) or (
                r["time"]
                and (
                    not re.fullmatch(r"[0-9]{1,6}(?:\.[0-9]{1,3})?", r["time"])
                    or float(r["time"]) > duration
                )
            ):
                abort(400, f"第 {i + 1} 行视频秒数无效")
        if changed and not reason:
            abort(400, "修改示值、单位或时间须填写修正原因")
        for field in (
            "start",
            "clean",
            "level",
            "internal",
            "external",
            "box",
            "card",
            "person",
            "identity_reason",
            "remark",
            "extra",
        ):
            if field in form:
                meta[field] = form[field].strip()
        if meta.get("start"):
            try:
                dt = datetime.fromisoformat(meta["start"])
                if not 1900 <= dt.year <= 2200:
                    raise ValueError
            except ValueError:
                abort(400, "拍摄开始时间无效")
        if "action_kind" in form and form["action_kind"]:
            try:
                t = float(form["action_time"])
            except (ValueError, KeyError):
                abort(400, "动作时间须为视频秒数")
            if not 0 <= t <= duration or form["action_kind"] not in ACTIONS:
                abort(400, "动作或时间无效")
            meta.setdefault("actions", []).append([t, form["action_kind"]])
        submitting = form.get("intent") == "submit"
        meta["signed"] = g.user["code"] if submitting and form.get("signed") else ""
        if submitting:
            errors = problems(dict(rec, rows=dump(rows), meta=dump(meta)))
            from .store import box_status

            if not errors and not box_status(db, json.loads(rec["config"])):
                errors.append("砝码盒停用或配置已失效")
            if not any(
                c["active"] and c["code"] == rec["device"] for c in latest_configs(db)
            ):
                errors.append("天平或砝码盒组合已停用")
            if errors:
                abort(400, "；".join(errors))
            meta["signed_at"] = now()
        push_event(
            db,
            rec,
            "待复核" if submitting else "草稿",
            meta,
            rows,
            "提交复核" if submitting else "保存草稿",
            reason,
        )
    return redirect(url_for("show", key=key))


@app.post("/records/<key>/claim")
@allow("operator")
def claim(key):
    with transaction() as db:
        rec = current(db, key)
        if rec["owner"] or rec["state"] != "草稿":
            abort(409, "只能认领升级前的无主草稿")
        db.execute(
            "UPDATE records SET owner=?,version=version+1 WHERE id=?",
            (g.user["code"], key),
        )
        audit(db, g.user["code"], "认领旧草稿", key)
    return redirect(url_for("show", key=key))


@app.post("/records/<key>/review")
@allow("reviewer")
def review(key):
    with transaction() as db:
        rec = current(db, key)
        if rec["state"] != "待复核" or rec["owner"] == g.user["code"]:
            abort(409, "仅可复核其他人员已提交的记录")
        opinion = request.form.get("opinion", "").strip()
        decision = request.form.get("decision")
        if decision not in ("确认", "退回") or not opinion:
            abort(400, "请选择操作并填写复核意见")
        if details(rec)["overall"] in ("记录不完整", "配置缺失"):
            if decision == "确认":
                abort(409, "记录不完整，请核对原片及配置")
            # 保留损坏的原始 JSON；退回理由独立写入审计。
            db.execute(
                "UPDATE records SET state='已退回',version=version+1 WHERE id=?", (key,)
            )
            audit(db, g.user["code"], "退回", key, opinion)
            return redirect(url_for("show", key=key))
        meta = json.loads(rec["meta"] or "{}") or {}
        if decision == "确认":
            errors = problems(rec)
            if errors:
                abort(400, "；".join(errors))
            page = confirmation(
                f"确认锁定 {rec['device']} 的记录 {key}？锁定后只能建立更正版。复核意见：{opinion}"
            )
            if page:
                return page
            meta.update(reviewer=g.user["code"], reviewed_at=now(), opinion=opinion)
        push_event(
            db,
            rec,
            "已确认" if decision == "确认" else "已退回",
            meta,
            json.loads(rec["rows"]),
            decision,
            opinion,
        )
    return redirect(url_for("show", key=key))


@app.post("/records/<key>/correct")
@allow("operator")
def correct(key):
    with transaction() as db:
        rec = current(db, key)
        ownership(rec)
        reason = request.form.get("reason", "").strip()
        if rec["state"] != "已确认":
            abort(409, "仅已确认记录可更正")
        if details(rec)["overall"] in ("配置缺失", "记录不完整"):
            abort(409, "历史资料不完整，请核对原片后重新导入")
        if not reason:
            abort(400, "锁定记录更正须填写原因")
        if db.execute("SELECT 1 FROM records WHERE parent=?", (key,)).fetchone():
            abort(409, "已有更正版，请打开该版本")
        page = confirmation(f"为记录 {key} 建立更正草稿？更正原因：{reason}")
        if page:
            return page
        child = uuid4().hex
        meta = json.loads(rec["meta"] or "{}") or {}
        for field in (
            "signed",
            "signed_at",
            "reviewer",
            "reviewed_at",
            "opinion",
            "judgment",
        ):
            meta.pop(field, None)
        db.execute(
            """INSERT INTO records(id,name,path,device,analysis,rows,history,version,owner,meta,config,template,parent)
        VALUES(?,?,?,?,?,?,'[]',0,?,?,?,?,?)""",
            (
                child,
                rec["name"],
                rec["path"],
                rec["device"],
                rec["analysis"],
                rec["rows"],
                rec["owner"],
                dump(meta),
                rec["config"],
                rec["template"],
                key,
            ),
        )
        audit(db, g.user["code"], "创建更正版", child, key + " " + reason)
    return redirect(url_for("show", key=child))


app.register_blueprint(management)
app.register_blueprint(reports)

if __name__ == "__main__":
    from waitress import serve

    serve(
        app,
        host=os.environ.get("BALANCE_HOST", "127.0.0.1"),
        port=int(os.environ.get("BALANCE_PORT", "5127")),
        threads=8,
    )
