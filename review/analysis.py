"""从视频提取读数候选，保留原始显示精度和视频时间。"""

from decimal import Decimal
from itertools import groupby
from math import isfinite

import cv2

from .reader import Reader

WEIGHTS = {"F001": (200, 50, 10), "F002": (100, 20, 2)}


def grams(value, unit):
    if unit not in ("g", "mg"):
        raise ValueError("单位应为 g 或 mg")
    number = Decimal(value)
    return number / 1000 if unit == "mg" else number


def judge(value, unit, nominal):
    mass = grams(value, unit)
    nominal = Decimal(nominal)
    tolerance = nominal * Decimal("0.0005")
    return abs(mass - nominal) <= tolerance


def analyze(path, device, weights=None, progress=None):
    with open(path, "rb") as stream:
        if stream.read(12)[4:8] != b"ftyp":
            raise ValueError("无法识别 MP4 容器，请使用样例格式的视频")
    capture = cv2.VideoCapture(str(path))
    fps = capture.get(cv2.CAP_PROP_FPS)
    count = capture.get(cv2.CAP_PROP_FRAME_COUNT)
    if (
        not capture.isOpened()
        or not isfinite(fps)
        or not 1 <= fps <= 240
        or not isfinite(count)
        or count < 1
    ):
        capture.release()
        raise ValueError("无法解码视频，请选择完整的 MP4 文件")
    fourcc = capture.get(cv2.CAP_PROP_FOURCC)
    if (
        not isfinite(fourcc)
        or not 0 <= fourcc <= 0xFFFFFFFF
        or int(fourcc).to_bytes(4, "little").lower() not in (b"h264", b"avc1")
    ):
        capture.release()
        raise ValueError("当前验收格式为 H.264/AVC 编码的 MP4")
    step = max(1, round(fps / 5))
    samples = []
    indicators = []
    reader = Reader()
    frame_index = 0
    try:
        while capture.grab():
            if frame_index % step == 0:
                ok, frame = capture.retrieve()
                if not ok:
                    raise ValueError("视频帧解码失败")
                reading = reader.read(frame)
                samples.append(reading)
                indicators.append(reader.indicator(frame) if reading else None)
                if progress:
                    progress(min(100, frame_index * 100 / count))
            frame_index += 1
    finally:
        capture.release()
    if frame_index < count - max(1, fps / 2) or not samples:
        raise ValueError("视频不完整，无法完成分析")

    intervals = []
    transitions = []
    gaps = []
    offset = 0
    for reading, group in groupby(samples):
        size = sum(1 for _ in group)
        start = offset * step / fps
        end = (offset + size - 1) * step / fps
        offset += size
        if reading is None:
            if end - start >= 2:
                gaps.append([round(start, 2), round(end, 2)])
            continue
        if end - start < 2 and Decimal(reading[0]) != 0:
            if transitions and start - transitions[-1][1] <= step / fps + 0.02:
                transitions[-1][1] = round(end, 2)
            else:
                transitions.append([round(start, 2), round(end, 2)])
        if end - start < 2 or Decimal(reading[0]) == 0:
            continue
        value, unit = reading
        intervals.append(
            {
                "start": round(start, 2),
                "end": round(end, 2),
                "value": value,
                "unit": unit,
                "sop": end - start >= 3,
                "grams": str(grams(value, unit)),
            }
        )
    # 仅用接近空载的示值区分称量轮次，所有非零稳定片段仍可供人工选择。
    threshold = min(Decimal(str(w)) for w in (weights or WEIGHTS[device])) / 100
    cycles = []
    current = []
    for i, reading in enumerate(samples):
        if reading and abs(grams(*reading)) < threshold:
            if current:
                cycles.append(current)
                current = []
        elif reading:
            current.append(i * step / fps)
    if current:
        cycles.append(current)
    selected = []
    for cycle in cycles:
        eligible = [
            n
            for n, r in enumerate(intervals)
            if cycle[0] - 0.01 <= r["start"] <= cycle[-1] + 0.01
            and abs(Decimal(r["grams"])) >= threshold
        ]
        if eligible:
            confirmed = [n for n in eligible if intervals[n]["sop"]]
            selected.append((confirmed or eligible)[-1])
    events = []
    for cycle in cycles:
        if cycle[-1] - cycle[0] >= 2:
            events.extend(
                [
                    (round(cycle[0], 2), "放入砝码候选"),
                    (round(cycle[-1], 2), "取出砝码候选"),
                ]
            )
    last_marker = None
    offset = 0
    for marker, group in groupby(indicators):
        size = sum(1 for _ in group)
        if marker is not None and size * step / fps >= 1:
            if last_marker is not None and marker != last_marker:
                events.append(
                    (
                        round(offset * step / fps, 2),
                        "量程标记 R1 出现" if marker else "量程标记 R1 消失",
                    )
                )
            last_marker = marker
        offset += size
    return {
        "events": sorted(events),
        "transitions": transitions,
        "intervals": intervals,
        "selected": selected,
        "gaps": gaps,
        "duration": round(frame_index / fps, 2),
    }
