"""本机视频核对工具。运行 python -m review.app 后打开终端给出的地址。"""

import json
import re
import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

from flask import Flask, abort, redirect, render_template, request, send_file, url_for

from .analysis import WEIGHTS, analyze, grams, judge

ROOT = Path(__file__).resolve().parents[1]
SAMPLES = ROOT / "图片视频"
app = Flask(__name__)
app.config.update(DATA=ROOT / ".review-data", MAX_CONTENT_LENGTH=256 * 1024 * 1024)


def database():
    folder = Path(app.config["DATA"])
    folder.mkdir(exist_ok=True, parents=True)
    db = sqlite3.connect(folder / "reviews.sqlite")
    db.row_factory = sqlite3.Row
    db.execute("""CREATE TABLE IF NOT EXISTS records
               (id TEXT PRIMARY KEY, name TEXT, path TEXT, device TEXT, analysis TEXT,
               rows TEXT, history TEXT, version INTEGER)""")
    return db


def record(key):
    with closing(database()) as db:
        row = db.execute("SELECT * FROM records WHERE id=?", (key,)).fetchone()
    return row or abort(404)


@app.get("/")
def index():
    with closing(database()) as db:
        records = db.execute(
            "SELECT id,name,device FROM records ORDER BY rowid DESC"
        ).fetchall()
    return render_template(
        "index.html",
        samples=sorted(p.name for p in SAMPLES.glob("*.mp4")),
        records=records,
    )


@app.post("/import")
def import_video():
    device = request.form.get("device")
    if device not in WEIGHTS:
        abort(400, "请选择天平编号")
    key = uuid4().hex
    upload = request.files.get("video")
    uploaded = bool(upload and upload.filename)
    if uploaded:
        name = Path(upload.filename).name
        if not name.lower().endswith(".mp4"):
            abort(400, "请选择 MP4 视频")
        folder = Path(app.config["DATA"]) / "videos"
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / (key + ".mp4")
    else:
        name = request.form.get("sample", "")
        if name not in {p.name for p in SAMPLES.glob("*.mp4")}:
            abort(400, "请选择视频")
        path = SAMPLES / name
    try:
        if uploaded:
            upload.save(path)
        result = analyze(path, device)
        chosen = result["selected"]
        rows = []
        for n in range(9):
            entry = {"value": "", "unit": "g", "time": "", "sop": False}
            if len(chosen) == 9:
                r = result["intervals"][chosen[n]]
                entry.update(
                    value=r["value"], unit=r["unit"], time=str(r["end"]), sop=r["sop"]
                )
            rows.append(entry)
        with closing(database()) as db, db:
            db.execute(
                "INSERT INTO records VALUES(?,?,?,?,?,?,?,0)",
                (
                    key,
                    name,
                    str(path),
                    device,
                    json.dumps(result),
                    json.dumps(rows),
                    "[]",
                ),
            )
    except Exception as exc:
        if uploaded:
            path.unlink(missing_ok=True)
        if isinstance(exc, ValueError):
            abort(400, str(exc))
        raise
    return redirect(url_for("show", key=key))


@app.get("/records/<key>")
def show(key):
    rec = record(key)
    rows = json.loads(rec["rows"])
    for i, row in enumerate(rows):
        row["nominal"] = WEIGHTS[rec["device"]][i // 3]
        if row["value"]:
            if rec["device"] == "F002" and i >= 3:
                resolution = Decimal(1).scaleb(
                    Decimal(row["value"]).as_tuple().exponent
                )
                row["check_range"] = grams(str(resolution), row["unit"]) > Decimal(
                    "0.00001"
                )
            row.update(
                mass=grams(row["value"], row["unit"]),
                passed=judge(row["value"], row["unit"], row["nominal"]),
            )
    return render_template(
        "show.html",
        rec=rec,
        rows=rows,
        result=json.loads(rec["analysis"]),
        history=json.loads(rec["history"]),
    )


@app.get("/records/<key>/video")
def video(key):
    return send_file(record(key)["path"], mimetype="video/mp4", conditional=True)


@app.post("/records/<key>/save")
def save(key):
    rec = record(key)
    if request.form.get("version") != str(rec["version"]):
        abort(409, "草稿已更新，请刷新页面后重新核对")
    rows = json.loads(rec["rows"])
    duration = json.loads(rec["analysis"])["duration"]
    changes = []
    for i, old in enumerate(rows):
        value = request.form.get(f"value{i}", "").strip()
        unit = request.form.get(f"unit{i}", "")
        time = request.form.get(f"time{i}", "").strip()
        if unit not in ("g", "mg") or (
            value and not re.fullmatch(r"[+-]?[0-9]{1,8}(?:\.[0-9]{1,8})?", value)
        ):
            abort(400, "请检查示值和单位")
        if bool(value) != bool(time) or (
            time
            and (
                not re.fullmatch(r"[0-9]{1,6}(?:\.[0-9]{1,3})?", time)
                or float(time) > duration
            )
        ):
            abort(400, "示值和视频秒数应同时填写，时间应在视频范围内")
        new = {"value": value, "unit": unit, "time": time, "sop": old["sop"]}
        if new != old:
            new["sop"] = False
            changes.append({"row": i + 1, "before": old, "after": new})
            rows[i] = new
    if changes:
        reason = request.form.get("reason", "").strip()
        if not reason:
            abort(400, "请填写修正原因")
        history = json.loads(rec["history"])
        history.append(
            {
                "at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                "reason": reason,
                "changes": changes,
            }
        )
        with closing(database()) as db, db:
            updated = db.execute(
                "UPDATE records SET rows=?,history=?,version=version+1 WHERE id=? AND version=?",
                (json.dumps(rows), json.dumps(history), key, rec["version"]),
            )
            if not updated.rowcount:
                abort(409, "草稿已更新，请刷新页面")
    return redirect(url_for("show", key=key))


if __name__ == "__main__":
    app.run(host="127.0.0.1", port=5127)
