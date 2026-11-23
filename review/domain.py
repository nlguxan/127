"""同一组规则用于页面、复核和正式归档。"""

import json
from datetime import datetime, timedelta
from decimal import Decimal

from .analysis import grams, judge

ACTIONS = ("手动清零", "开仓", "关仓", "放入砝码", "取出砝码", "量程切换")
STATUSES = ("草稿", "待复核", "已退回", "已确认")


def details(rec):
    rows = []
    meta = {}
    cfg = {}
    tpl = {}
    try:
        rows = json.loads(rec["rows"] or "[]")
        cfg = json.loads(rec["config"] or "{}") or {}
        meta = json.loads(rec["meta"] or "{}") or {}
        tpl = json.loads(rec["template"] or "{}") or {}
        analysis = json.loads(rec["analysis"] or "{}")
        history = json.loads(rec["history"] or "[]")
        if not all(
            isinstance(v, dict) for v in (cfg, meta, tpl, analysis)
        ) or not isinstance(history, list):
            raise ValueError
        if (
            not isinstance(rows, list)
            or len(rows) != 9
            or not all(isinstance(r, dict) for r in rows)
        ):
            raise ValueError
        # 可选列表允许旧版本省略或写 null；非空但结构损坏的记录仅供核对。
        for key in ("intervals", "events", "transitions", "gaps"):
            seq = analysis.get(key)
            if seq is None:
                seq = []
            if not isinstance(seq, list):
                raise ValueError(key)
            for item in seq:
                if key == "intervals":
                    if not isinstance(item, dict):
                        raise ValueError(key)
                elif (
                    not isinstance(item, list)
                    or len(item) != 2
                    or not isinstance(item[0], (int, float))
                    or (key != "events" and not isinstance(item[1], (int, float)))
                ):
                    raise ValueError(key)
            analysis[key] = seq
        if analysis.get("cards") is None:
            analysis["cards"] = {}
        if not isinstance(analysis["cards"], dict):
            raise ValueError("cards")
        analysis["unstable"] = float(analysis.get("unstable") or 10)
        meta["size"] = int(meta.get("size") or 0)
        meta["remark"] = meta.get("remark") or ""
        if not isinstance(meta["remark"], str):
            raise ValueError("remark")
        actions = meta.get("actions") or []
        if not isinstance(actions, list) or any(
            not isinstance(x, list) or len(x) != 2 for x in actions
        ):
            raise ValueError("actions")
        for event in history:
            if not isinstance(event, dict):
                raise ValueError("history")
            changes = event.get("changes") or []
            if not isinstance(changes, list) or any(
                not isinstance(c, dict)
                or not all(isinstance(c.get(k), dict) for k in ("before", "after"))
                for c in changes
            ):
                raise ValueError("changes")
            event["changes"] = changes
        result = calculate(rows, cfg, meta, tpl, analysis, rec["state"])
        result.update(analysis=analysis, history=history)
        return result
    except (ValueError, KeyError, TypeError, IndexError, ArithmeticError):
        return dict(
            rows=rows if isinstance(rows, list) else [],
            cfg=cfg,
            meta=meta,
            tpl=tpl,
            overall="记录不完整",
            release="无法判定",
        )


def calculate(rows, cfg, meta, tpl, analysis, state):
    if (
        not {
            "uid",
            "department",
            "revision",
            "box",
            "weights",
            "groups",
            "ranges",
            "limits",
            "divisions",
            "mode",
        }
        <= cfg.keys()
    ):
        return dict(
            rows=rows,
            cfg=cfg,
            meta=meta,
            tpl=tpl,
            overall="配置缺失",
            release="无法判定",
        )
    if not {"title", "revision", "layout", "extra", "note_label"} <= tpl.keys():
        raise ValueError("缺少记录模板")
    if (
        not isinstance(analysis.get("duration"), (int, float))
        or analysis["duration"] <= 0
    ):
        raise ValueError("缺少原片时长")
    start = datetime.fromisoformat(meta["start"]) if meta.get("start") else None
    for i, row in enumerate(rows):
        for field in ("value", "unit", "time", "verification"):
            row[field] = str(row.get(field) or "")
        if type(row.get("sop", False)) is not bool:
            raise ValueError("稳定性字段无效")
        row.setdefault("sop", False)
        group = i // 3
        row["nominal"] = cfg["weights"][group]
        row["limits"] = cfg["limits"][group]
        row["expected_range"] = cfg["ranges"][cfg["groups"][group]]
        if row["value"] and row["unit"] in ("g", "mg"):
            row["mass"] = grams(row["value"], row["unit"])
            row["passed"] = judge(row["value"], row["unit"], row["nominal"])
            resolution = Decimal(1).scaleb(Decimal(row["value"]).as_tuple().exponent)
            row["check_range"] = grams(str(resolution), row["unit"]) * 1000 > Decimal(
                cfg["divisions"][cfg["groups"][group]]
            )
        if row["time"] and not 0 <= float(row["time"]) <= analysis["duration"]:
            raise ValueError("测量时间不在原片内")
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
        tpl=tpl,
        overall=overall,
        release="可使用"
        if release and state == "已确认"
        else "不可使用"
        if state == "已确认"
        else "待复核",
    )


def problems(rec):
    d = details(rec)
    if d["overall"] == "记录不完整":
        return ["记录不完整：请核对九次测量及原片资料后重新导入"]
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
    detected = d["analysis"]["cards"]
    if any(detected.get(k) != m.get(k) for k in ("person", "card")) and not m.get(
        "identity_reason"
    ):
        errors.append("识别卡缺失或不一致，请对照原片填写人工核对原因")
    for k, label, allowed in [
        ("clean", "清洁", ("是", "否", "异常")),
        ("level", "水平调节", ("是", "否")),
        ("external", "外部校正", ("是", "否")),
        ("internal", "内部校正", ("NA",) if d["cfg"]["mode"] == "NA" else ("是", "否")),
    ]:
        if m.get(k) not in allowed:
            errors.append("请核对" + label)
    if (
        d["overall"] == "不合格"
        or m.get("clean") == "异常"
        or "否" in [m.get(k) for k in ("clean", "level", "external", "internal")]
    ) and m.get("remark", "").strip() in ("", "无"):
        errors.append("请填写异常现象及处置说明")
    previous = -1
    for i, r in enumerate(d["rows"], 1):
        label = f"第 {i} 行"
        if not r["value"] or "passed" not in r or Decimal(r["value"]) == 0:
            errors.append(label + "缺有效示值")
        supported = d["cfg"].get("screen_unit_supported")
        if (
            supported in ("g", "mg")
            and r["unit"] in ("g", "mg")
            and r["unit"] != supported
        ):
            errors.append(label + "示值单位与设备档案不符")
        if r["unit"] not in ("g", "mg"):
            errors.append(label + "缺有效单位")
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
    if rec["state"] == "已确认" and not all(
        m.get(k) for k in ("reviewer", "reviewed_at", "signed_at", "opinion")
    ):
        errors.append("确认记录缺少签名或确认时间")
    if not m.get("signed"):
        errors.append("校验人员须电子确认")
    return errors
