import io
import json
import os
from contextlib import closing
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path
from xml.sax.saxutils import escape

from flask import Blueprint, abort, g, render_template, request, send_file
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4, landscape
from reportlab.lib.styles import ParagraphStyle
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen.canvas import Canvas
from reportlab.platypus import Paragraph, Table, TableStyle

from .domain import details, problems
from .security import allow
from .store import audit, database, fetch, transaction

reports = Blueprint("reports", __name__)


def register_font():
    if "LabChinese" not in pdfmetrics.getRegisteredFontNames():
        font = os.environ.get(
            "BALANCE_FONT",
            str(Path(__file__).parent / "fonts" / "ZCOOLXiaoWei-Regular.ttf"),
        )
        pdfmetrics.registerFont(TTFont("LabChinese", font))


def pdf_bytes(records):
    register_font()
    output = io.BytesIO()
    c = Canvas(output, pagesize=A4, invariant=1)
    c.setTitle("电子天平日常校验记录")
    page = 0
    for rec in records:
        d = details(rec)
        m = d["meta"]
        cfg = d["cfg"]
        tpl = d["tpl"]
        w, h = landscape(A4) if tpl["layout"] == "横向" else A4
        style = ParagraphStyle(
            "cell", fontName="LabChinese", fontSize=9, leading=13, wordWrap="CJK"
        )

        def begin():
            nonlocal page
            page += 1
            c.setPageSize((w, h))
            c.setFont("LabChinese", 16)
            c.drawString(34, h - 42, tpl["title"][:45])
            c.setFont("LabChinese", 8)
            c.drawString(34, 20, rec["id"] + "    模板 v" + str(tpl["revision"]))
            c.drawRightString(w - 34, 20, f"第 {page} 页")
            return h - 62

        y = begin()

        def line(value):
            nonlocal y
            p = Paragraph(escape(str(value)), style)
            # 长文本分段换页，避免摘要覆盖签名。
            while True:
                _, height = p.wrap(w - 70, 10000)
                if height <= y - 36:
                    p.drawOn(c, 35, y - height)
                    y -= height + 4
                    break
                parts = p.split(w - 70, max(0, y - 38))
                if len(parts) > 1:
                    a, p = parts[0], parts[1]
                    _, hh = a.wrap(w - 70, y)
                    a.drawOn(c, 35, y - hh)
                c.showPage()
                y = begin()

        line(
            f"校验日期 / 拍摄开始　{m['start'].replace('T', ' ')}　科室　{cfg['department']}"
        )
        line(
            f"天平　{rec['device']} / {cfg['uid']}　砝码盒　{cfg['box']}　配置 v{cfg['revision']}"
        )
        line(
            f"量程 g　{' / '.join(cfg['ranges'])}　分度值 mg　{' / '.join(cfg['divisions'])}　内部校正方式　{cfg['mode']}"
        )
        line(
            f"清洁　{m['clean']}　水平　{m['level']}　内部校正　{m['internal']}　外部校正　{m['external']}"
        )
        cells = [
            [
                "次序",
                "标称 g",
                "量程 g",
                "测量时间",
                "原始示值",
                "换算 g",
                "限度 g",
                "结果",
            ]
        ]
        for i, r in enumerate(d["rows"], 1):
            cells.append(
                [
                    str(i),
                    r["nominal"],
                    r["range"],
                    r["clock"][-5:],
                    r["value"] + " " + r["unit"],
                    str(r["mass"]),
                    " ～ ".join(r["limits"]),
                    "合格" if r["passed"] else "不合格",
                ]
            )
        frac = [0.06, 0.09, 0.09, 0.10, 0.15, 0.14, 0.26, 0.11]
        table = Table(
            [[Paragraph(escape(s), style) for s in row] for row in cells],
            colWidths=[(w - 70) * x for x in frac],
        )
        table.setStyle(
            TableStyle(
                [
                    ("GRID", (0, 0), (-1, -1), 0.4, colors.grey),
                    ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#e3eeed")),
                ]
            )
        )
        _, height = table.wrap(w - 70, h)
        if height > y - 36:
            c.showPage()
            y = begin()
        y -= height
        table.drawOn(c, 35, y)
        y -= 10
        line("九次测量总体结论　" + d["overall"] + "　当天使用状态　" + d["release"])
        line(tpl["note_label"] + "　" + m.get("remark", ""))
        if tpl["extra"]:
            line(tpl["extra"] + "　" + m.get("extra", ""))
        line("校验电子确认　" + m["signed"] + "　" + m["signed_at"])
        line("复核电子确认　" + m["reviewer"] + "　" + m["reviewed_at"])
        line("复核意见　" + m["opinion"])
        if rec["parent"]:
            line("更正自记录　" + rec["parent"])
        c.showPage()
    c.save()
    return output.getvalue()


def export_name(records, ext):
    if len(records) == 1:
        return f"校验记录_{records[0]['id']}.{ext}"
    dates = sorted(json.loads(r["meta"])["start"][:10] for r in records)
    return f"校验记录_{dates[0]}至{dates[-1]}_{len(records)}条.{ext}"


def demo_workbook(records):
    from openpyxl import Workbook
    from openpyxl.cell import WriteOnlyCell

    book = Workbook(write_only=True)
    sheet = book.create_sheet("演示用校验明细")
    sheet.freeze_panes = "A2"
    sheet.auto_filter.ref = (
        f"A1:K{1 + sum(len(json.loads(r['rows'])) for r in records)}"
    )
    for col, width in zip("ABCDEFGHIJK", [38, 12, 22, 8, 14, 16, 8, 16, 10, 14, 14]):
        sheet.column_dimensions[col].width = width
    sheet.append(
        [
            "记录编号",
            "天平",
            "测量时间",
            "次序",
            "标称 g",
            "原始示值",
            "单位",
            "换算 g",
            "判定",
            "校验账号",
            "复核账号",
        ]
    )
    for rec in records:
        d = details(rec)
        for i, row in enumerate(d["rows"], 1):
            values = [
                rec["id"],
                rec["device"],
                row["clock"],
                i,
                row["nominal"],
                row["value"],
                row["unit"],
                str(row["mass"]),
                "合格" if row["passed"] else "不合格",
                rec["owner"],
                d["meta"]["reviewer"],
            ]
            cells = []
            for value in values:
                cell = WriteOnlyCell(sheet, value=value)
                if isinstance(value, str):
                    cell.data_type = "s"
                cells.append(cell)
            sheet.append(cells)
    output = io.BytesIO()
    book.save(output)
    return output.getvalue()


@reports.get("/excel", endpoint="excel")
@reports.get("/pdf")
@reports.get("/records/<key>/pdf")
@allow("reviewer")
def export(key=None):
    from .queries import filtered

    with closing(database()) as db:
        records = [fetch(db, key)] if key else filtered(db, True)
    if not records:
        abort(404, "当前条件下没有已确认记录")
    for r in records:
        if r["state"] != "已确认":
            abort(409, "记录须先完成复核确认")
        errors = problems(r)
        if errors:
            abort(409, "；".join(errors))
    target = ",".join(r["id"] for r in records)
    if request.endpoint == "reports.excel":
        data = demo_workbook(records)
        with transaction() as db:
            audit(db, g.user["code"], "导出演示表格", target)
        return send_file(
            io.BytesIO(data),
            as_attachment=True,
            download_name="演示_" + export_name(records, "xlsx"),
            mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        )
    try:
        with closing(database()) as db:
            cached = (
                db.execute(
                    "SELECT pdf FROM archives WHERE id=?", (records[0]["id"],)
                ).fetchone()
                if len(records) == 1
                else None
            )
        data = cached[0] if cached else pdf_bytes(records)
        if not cached and len(records) == 1:
            with transaction() as db:
                db.execute(
                    "INSERT OR IGNORE INTO archives VALUES(?,?)",
                    (records[0]["id"], data),
                )
    except Exception as exc:
        with transaction() as db:
            audit(
                db,
                g.user["code"],
                "PDF 导出失败",
                target,
                f"{type(exc).__name__}: {str(exc)[:200]}",
            )
        abort(503, "无法生成 PDF，请检查本地中文字体并重试")
    with transaction() as db:
        audit(db, g.user["code"], "导出 PDF", target)
    return send_file(
        io.BytesIO(data),
        mimetype="application/pdf",
        as_attachment=request.args.get("preview") != "1",
        download_name=export_name(records, "pdf"),
    )


def chart_data(d):
    result = []
    for j, w in enumerate(d["cfg"]["weights"]):
        nominal = Decimal(w)
        part = d["rows"][j * 3 : j * 3 + 3]
        points = []
        for i, r in enumerate(part):
            p = (r["mass"] - nominal) / (nominal * Decimal(".002"))
            points.append(
                dict(
                    x=65 + 90 * i,
                    y=80 - 60 * max(-1, min(1, float(p))),
                    value=str(r["mass"]),
                    outside=abs(p) > 1,
                )
            )
        result.append(
            dict(
                w=w,
                points=points,
                low=min(points, key=lambda p: Decimal(p["value"])),
                high=max(reversed(points), key=lambda p: Decimal(p["value"])),
                bottom=nominal * Decimal(".998"),
                top=nominal * Decimal("1.002"),
                limits=d["cfg"]["limits"][j],
            )
        )
    return result


@reports.get("/reports")
@allow("operator", "reviewer")
def statistics():
    from .queries import filtered
    from .store import latest_configs

    with closing(database()) as db:
        records = filtered(db, True, summary=True)
        configs = latest_configs(db)
        pending = filtered(db, summary=True, pending=True)
        selected = next(
            (r for r in records if r["id"] == request.args.get("record")),
            records[0] if records else None,
        )
        chosen = fetch(db, selected["id"]) if selected else None
        if chosen and problems(chosen):
            abort(409, "选定记录未通过自检，请核对原始资料")
        try:
            anchor = date.fromisoformat(
                request.args.get("week")
                or (
                    json.loads(chosen["meta"])["start"][:10]
                    if chosen
                    else date.today().isoformat()
                )
            )
        except ValueError:
            abort(400, "周日期无效")
        monday = anchor - timedelta(days=anchor.weekday())
        days = [(monday + timedelta(days=i)).isoformat() for i in range(5)]
        code = chosen["device"] if chosen else request.args.get("device", "")
        ds = []
        for r in records:
            if r["device"] != code:
                continue
            try:
                start = json.loads(r["meta"])["start"][:10]
            except (TypeError, ValueError, KeyError):
                abort(409, "选定设备存在缺少日期的已确认记录")
            if start in days:
                full = fetch(db, r["id"])
                if problems(full):
                    abort(409, "选定周有记录未通过自检")
                ds.append((r, details(full)))
    week = [
        [d for r, d in ds if r["device"] == code and d["meta"]["start"][:10] == day]
        for day in days
    ]
    if request.args.get("format") == "pdf":
        if g.user["role"] != "reviewer":
            abort(403, "仅复核人员可导出")
        if not any(week):
            abort(404, "所选周无已确认记录")
        try:
            payload = weekly_pdf(code, days, week)
        except Exception as exc:
            with transaction() as db:
                audit(
                    db,
                    g.user["code"],
                    "周表导出失败",
                    code,
                    f"{type(exc).__name__}: {str(exc)[:200]}",
                )
            abort(503, "周表 PDF 生成失败，请检查字体并重试")
        with transaction() as db:
            audit(db, g.user["code"], "导出周统计", code, days[0])
        return send_file(
            io.BytesIO(payload),
            mimetype="application/pdf",
            as_attachment=True,
            download_name=f"每周天平校验统计_{code}_{days[0]}.pdf",
        )
    return render_template(
        "reports.html",
        pending=pending,
        configs=configs,
        records=records,
        chosen=chosen,
        days=days,
        week=week,
        code=code,
        charts=chart_data(details(chosen)) if chosen else [],
    )


def weekly_pdf(code, days, week):
    from reportlab.platypus import PageBreak, SimpleDocTemplate, Spacer

    register_font()
    stream = io.BytesIO()
    doc = SimpleDocTemplate(
        stream,
        pagesize=landscape(A4),
        leftMargin=28,
        rightMargin=28,
        topMargin=36,
        bottomMargin=32,
    )
    style = ParagraphStyle(
        "week", fontName="LabChinese", fontSize=8, leading=9, wordWrap="CJK"
    )

    def cell(s):
        return Paragraph(escape(str(s)), style)

    flow = []
    for n in range(max(map(len, week))):
        if n:
            flow.append(PageBreak())
        flow.append(
            Paragraph(
                "每周天平校验统计　" + escape(code),
                ParagraphStyle(
                    "heading", fontName="LabChinese", fontSize=16, leading=20
                ),
            )
        )
        flow.append(Spacer(1, 8))
        rows = [["校验日期", *days]]
        columns = [c[n] if len(c) > n else None for c in week]
        for label, k in [
            ("科室", "department"),
            ("设备唯一号", "uid"),
            ("Max (g)", "ranges"),
            ("d (mg)", "divisions"),
            ("内校方式", "mode"),
        ]:
            rows.append(
                [
                    label,
                    *[
                        (
                            " / ".join(d["cfg"][k])
                            if isinstance(d["cfg"][k], list)
                            else d["cfg"][k]
                        )
                        if d
                        else "—"
                        for d in columns
                    ],
                ]
            )
        for i in range(3):
            rows.append(
                [
                    f"砝码/限度 {i + 1} (g)",
                    *[
                        f"{d['cfg']['weights'][i]} / {'～'.join(d['cfg']['limits'][i])}"
                        if d
                        else "—"
                        for d in columns
                    ],
                ]
            )
        for label, k in [
            ("清洁", "clean"),
            ("水平调节", "level"),
            ("内部校正", "internal"),
            ("砝码盒", "box"),
        ]:
            rows.append([label, *[d["meta"][k] if d else "—" for d in columns]])
        for i in range(9):
            rows.append(
                [
                    f"称量 {i + 1}",
                    *[
                        f"{d['rows'][i]['clock'][-5:]}　{d['rows'][i]['value']} {d['rows'][i]['unit']}"
                        if d
                        else "—"
                        for d in columns
                    ],
                ]
            )
        for label, k in [
            ("外部校正", "external"),
            ("备注", "remark"),
            ("校验电子确认", "signed"),
            ("复核电子确认", "reviewer"),
        ]:
            rows.append([label, *[d["meta"][k] if d else "—" for d in columns]])
        table = Table(
            [[cell(s) for s in row] for row in rows],
            colWidths=[90] + [132] * 5,
            repeatRows=1,
            splitInRow=1,
        )
        table.setStyle(
            TableStyle(
                [
                    ("GRID", (0, 0), (-1, -1), 0.3, colors.grey),
                    ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#e3eeed")),
                ]
            )
        )
        flow.append(table)

    def footer(canvas, doc):
        canvas.setFont("LabChinese", 8)
        canvas.drawString(30, 16, code + "　" + days[0] + " ～ " + days[-1])
        canvas.drawRightString(805, 16, f"第 {doc.page} 页")

    doc.build(
        flow,
        onFirstPage=footer,
        onLaterPages=footer,
        canvasmaker=lambda *a, **k: Canvas(*a, **dict(k, invariant=1)),
    )
    return stream.getvalue()
