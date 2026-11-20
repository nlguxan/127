"""离线读取仓库样例中的两类固定机位屏幕。"""

from pathlib import Path

import cv2
import numpy as np

SEGMENTS = dict(
    zip(
        [
            "1110111",
            "0010010",
            "1011101",
            "1011011",
            "0111010",
            "1101011",
            "1101111",
            "1010010",
            "1111111",
            "1111011",
        ],
        "0123456789",
    )
)
ROTATE = cv2.getRotationMatrix2D((270, 40), -1.2, 1)


def binary(image):
    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
    return cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY_INV | cv2.THRESH_OTSU)[1]


def components(mask):
    return cv2.connectedComponentsWithStats(mask)[2][1:].tolist()


def lcd(frame):
    strip = cv2.warpAffine(frame[640:730], ROTATE, (544, 90))
    mask = binary(strip[7:76, 96:435])
    boxes = components(mask)
    anchors = [
        (x, y)
        for x, y, w, h, area in boxes
        if 298 < x < 327 and 10 <= w <= 17 and 18 <= h <= 25 and 100 < area < 250
    ]
    if len(anchors) != 1:
        return None
    gx, gy = anchors[0]
    if gy < 30 or gy > 47:
        return None
    unit = (
        "mg"
        if any(
            gx - 38 < x < gx - 22 and 15 <= w <= 23 and 10 <= h <= 18
            for x, y, w, h, _ in boxes
        )
        else "g"
    )
    # 只查看符号中心，避免外框与符号在二值图上相连。
    sign_region = mask[gy - 18 : gy + 8, gx - 307 : gx - 296]
    sign_rows = np.flatnonzero(np.any(sign_region, axis=1))
    if not len(sign_rows) or np.max(np.sum(sign_region > 0, axis=1)) < 5:
        return None
    sign_height = sign_rows[-1] - sign_rows[0] + 1
    if 4 < sign_height < 8 or sign_height > 16:
        return None
    negative = sign_height <= 4
    digits = ""
    for k in reversed(range(-1, 7)):
        x = round(gx - 105 - 32.6 * k)
        if x < 0:
            continue
        tile = mask[gy - 30 : gy + 17, x : x + 35]
        # 七段顺序为上、左上、右上、中、左下、右下、下。
        probes = [(17, 5), (10, 14), (28, 14), (17, 23), (8, 32), (26, 32), (17, 41)]
        bits = "".join(
            "1" if tile[y - 2 : y + 3, p - 3 : p + 4].mean() > 77 else "0"
            for p, y in probes
        )
        if bits == "0000000" and (not digits or k == -1):
            continue
        if bits not in SEGMENTS:
            return None
        digits += SEGMENTS[bits]
        if np.count_nonzero(tile[38:46, 30:35]) >= 6:
            digits += "."
    if digits.count(".") != 1 or digits.startswith(".") or digits.endswith("."):
        return None
    return ("-" if negative else "") + digits, unit


def glyph(mask, box):
    x, y, w, h, _ = box
    return cv2.resize(
        mask[y : y + h, x : x + w], (24, 40), interpolation=cv2.INTER_AREA
    )


def color_parts(frame):
    mask = binary(frame[642:727, 65:435])
    boxes = sorted(components(mask))
    return (
        mask,
        [b for b in boxes if 40 < b[0] < 283 and 13 < b[2] < 33 and 35 <= b[3] <= 51],
        boxes,
    )


def color_read(frame, alphabet):
    mask, chars, boxes = color_parts(frame)
    if not (4 <= len(chars) <= 8):
        return None
    dots = [
        x
        for x, y, w, h, _ in boxes
        if 3 <= w <= 8
        and 3 <= h <= 9
        and abs(y + h - chars[0][1] - chars[0][3]) <= 4
        and chars[0][0] < x < chars[-1][0]
    ]
    units = [
        b for b in boxes if 290 < b[0] < 327 and 15 <= b[2] <= 26 and 24 <= b[3] <= 38
    ]
    if len(dots) != 1 or len(units) != 1:
        return None
    if (
        min(cv2.absdiff(glyph(mask, units[0]), ref).mean() for ref in alphabet["g"])
        > 45
    ):
        return None
    negative = any(
        chars[0][0] - 32 < x < chars[0][0] and 9 <= w <= 25 and 2 <= h <= 7
        for x, y, w, h, _ in boxes
    )
    result = "-" if negative else ""
    for i, b in enumerate(chars):
        sample = glyph(mask, b)
        errors = sorted(
            (min(cv2.absdiff(sample, ref).mean() for ref in refs), ch)
            for ch, refs in alphabet.items()
            if ch.isdigit()
        )
        if errors[0][0] > 49 or errors[1][0] - errors[0][0] < 4:
            return None
        result += errors[0][1]
        if i + 1 < len(chars) and b[0] < dots[0] < chars[i + 1][0]:
            result += "."
    return result, "g"


class Reader:
    def __init__(self):
        marker = Path(__file__).with_name("range-indicator.png").read_bytes()
        self.range_marker = cv2.imdecode(
            np.frombuffer(marker, np.uint8), cv2.IMREAD_GRAYSCALE
        )
        with np.load(Path(__file__).with_name("glyphs.npz")) as data:
            self.alphabet = dict(data)

    def indicator(self, frame):
        frame = cv2.resize(frame, (544, 960))
        area = cv2.cvtColor(frame[695:742, 140:225], cv2.COLOR_BGR2GRAY)
        score = cv2.matchTemplate(area, self.range_marker, cv2.TM_CCOEFF_NORMED).max()
        return bool(score >= 0.7)

    def read(self, frame):
        frame = cv2.resize(frame, (544, 960))
        strip = frame[668:705, 100:410].mean(axis=(0, 1))
        return (
            color_read(frame, self.alphabet) if strip[2] - strip[1] > 10 else lcd(frame)
        )
