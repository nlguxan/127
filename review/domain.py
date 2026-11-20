"""同一组规则用于页面、复核和正式归档。"""

import json
from datetime import datetime, timedelta
from decimal import Decimal

from .analysis import grams, judge

ACTIONS = ("手动清零", "开仓", "关仓", "放入砝码", "取出砝码", "量程切换")
STATUSES = ("草稿", "待复核", "已退回", "已确认")


def details(rec):
    rows = json.loads(rec["rows"])
    cfg = json.loads(rec["config"] or "{}") or {}
    meta = json.loads(rec["meta"])
    if (
        not {"uid", "box", "weights", "groups", "ranges", "limits", "divisions", "mode"}
        <= cfg.keys()
    ):
        return dict(
            rows=rows,
            cfg=cfg,
            meta=meta,
            tpl=json.loads(rec["template"]),
            overall="配置缺失",
            release="无法判定",
        )
    start = datetime.fromisoformat(meta["start"]) if meta.get("start") else None
    for i, row in enumerate(rows):
        group = i // 3
        row["nominal"] = cfg["weights"][group]
        row["limits"] = cfg["limits"][group]
        row["expected_range"] = cfg["ranges"][cfg["groups"][group]]
        if row["value"]:
            row["mass"] = grams(row["value"], row["unit"])
            row["passed"] = judge(row["value"], row["unit"], row["nominal"])
            resolution = Decimal(1).scaleb(Decimal(row["value"]).as_tuple().exponent)
            row["check_range"] = grams(str(resolution), row["unit"]) * 1000 > Decimal(
                cfg["divisions"][cfg["groups"][group]]
            )
        if start and row["time"]:
            row["clock"] = (start + timedelta(seconds=float(row["time"]))).strftime(
                "%Y-%m-%d %H:%M"
            )
    complete = len(rows) == 9 and all(
        "passed" in r
        and r.get("range") == r["expected_range"]
        and (not r.get("check_range") or r.get("verification", "").strip())
        for r in rows
    )
    overall = (
        ("合格" if all(r["passed"] for r in rows) else "不合格")
        if complete
        else "待核对"
    )
    release = (
        overall == "合格"
        and meta.get("clean") == meta.get("level") == meta.get("external") == "是"
        and (
            meta.get("internal") == "是"
            or (meta.get("internal") == "NA" and cfg["mode"] == "NA")
        )
    )
    return dict(
        rows=rows,
        cfg=cfg,
        meta=meta,
        tpl=json.loads(rec["template"]),
        overall=overall,
        release="可使用"
        if release and rec["state"] == "已确认"
        else "不可使用"
        if rec["state"] == "已确认"
        else "待复核",
    )


def problems(rec):
    d = details(rec)
    if d["overall"] == "配置缺失":
        return ["缺少历史天平配置，请核实配置后重新导入原片"]
    m = d["meta"]
    errors = []
    if not m.get("start"):
        errors.append("填写并核对视频开始拍摄时间")
    if m.get("person") != rec["owner"]:
        errors.append("人员卡与校验账号不一致")
    if m.get("card") != rec["device"]:
        errors.append("天平卡与所选设备不一致")
    if m.get("box") != d["cfg"]["box"]:
        errors.append("核对砝码盒编号")
    detected = json.loads(rec["analysis"]).get("cards", {})
    if any(detected.get(k) != m.get(k) for k in ("person", "card")) and not m.get(
        "identity_reason"
    ):
        errors.append("识别卡缺失或不一致，请对照原片填写人工核对原因")
    for k, label, allowed in [
        ("clean", "清洁", ("是", "否")),
        ("level", "水平调节", ("是", "否")),
        ("external", "外部校正", ("是", "否")),
        ("internal", "内部校正", ("NA",) if d["cfg"]["mode"] == "NA" else ("是", "否")),
    ]:
        if m.get(k) not in allowed:
            errors.append("请核对" + label)
    if (
        d["overall"] == "不合格"
        or "否" in [m.get(k) for k in ("clean", "level", "external", "internal")]
    ) and m.get("remark", "").strip() in ("", "无"):
        errors.append("请填写异常现象及处置说明")
    previous = -1
    for i, r in enumerate(d["rows"], 1):
        label = f"第 {i} 行"
        if not r["value"] or Decimal(r["value"]) == 0:
            errors.append(label + "缺有效示值")
        if not r["time"] or float(r["time"]) <= previous:
            errors.append(label + "视频位置缺失、重复或顺序错误")
        if r["time"]:
            previous = float(r["time"])
        if r.get("range") != r["expected_range"]:
            errors.append(label + "量程与砝码配置不符")
        if not r["sop"] and r.get("stable_checked") != "满3秒":
            errors.append(label + "须回看并确认连续稳定满 3 秒；无法确认时重新称量")
        if (not r["sop"] or r.get("check_range")) and not r.get(
            "verification", ""
        ).strip():
            errors.append(label + "请回看稳定时间和量程，记录核实依据")
    if not m.get("signed"):
        errors.append("校验人员须电子确认")
    return errors
