"""读取内嵌拍摄时间和片头的印刷编号，所有模型来自本地安装包。"""

import re
import struct
from collections import Counter
from datetime import datetime, timedelta, timezone
from threading import Lock

import cv2
from rapidocr_onnxruntime import RapidOCR


def capture_time(path):
    with open(path, "rb") as f:

        def boxes(end):
            while f.tell() + 8 <= end:
                start = f.tell()
                size, tag = struct.unpack(">I4s", f.read(8))
                if size == 1:
                    if f.tell() + 8 > end:
                        return
                    size = struct.unpack(">Q", f.read(8))[0]
                stop = start + size if size else end
                if not f.tell() <= stop <= end or stop <= start:
                    return
                if tag == b"moov":
                    found = boxes(stop)
                    if found:
                        return found
                elif tag == b"mvhd":
                    raw = f.read(min(12, stop - f.tell()))
                    if len(raw) >= 12:
                        seconds = int.from_bytes(
                            raw[4:12] if raw[0] == 1 else raw[4:8], "big"
                        )
                        if 3000000000 < seconds < 6500000000:
                            return (
                                (
                                    datetime(1904, 1, 1, tzinfo=timezone.utc)
                                    + timedelta(seconds=seconds)
                                )
                                .astimezone()
                                .strftime("%Y-%m-%dT%H:%M:%S")
                            )
                f.seek(stop)

        f.seek(0, 2)
        size = f.tell()
        f.seek(0)
        return boxes(size) or ""


class CardReader:
    def __init__(self):
        self.engine = None
        self.lock = Lock()

    def scan(self, path, confidence):
        hits = {"person": Counter(), "card": Counter()}
        capture = cv2.VideoCapture(str(path))
        try:
            with self.lock:
                if self.engine is None:
                    self.engine = RapidOCR(
                        intra_op_num_threads=2, inter_op_num_threads=1
                    )
                for t in range(7, 32, 2):
                    capture.set(cv2.CAP_PROP_POS_MSEC, t * 1000)
                    ok, frame = capture.read()
                    if not ok:
                        break
                    results, _ = self.engine(cv2.resize(frame, (408, 720)))
                    for _, txt, score in results or []:
                        if float(score) < confidence:
                            continue
                        code = re.sub(r"\s", "", txt.upper())
                        if re.fullmatch(r"JY\d{3,8}", code):
                            hits["person"][code] += 1
                        if re.fullmatch(r"F\d{3,8}", code):
                            hits["card"][code] += 1
                    if all(
                        group and group.most_common(1)[0][1] >= 2
                        for group in hits.values()
                    ):
                        break
        finally:
            capture.release()
        return {k: v.most_common(1)[0][0] for k, v in hits.items() if v}


cards = CardReader()
