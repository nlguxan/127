import itertools
import json
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path

import cv2

from review.analysis import grams, judge
from review.app import SAMPLES, app, record
from review.reader import Reader

# 每个预期值均对照原片的选中时间段核过。保持原显示的小数位。
EXPECTED = {
    "13d9": (
        "F002",
        [
            "100.0003",
            "100.0004",
            "100.0004",
            "20000.2",
            "20000.1",
            "20000.1",
            "2000.08",
            "2000.06",
            "2000.04",
        ],
        ["g"] * 3 + ["mg"] * 6,
    ),
    "295e": (
        "F001",
        [
            "200.0009",
            "200.0008",
            "200.0009",
            "50.0003",
            "50.0002",
            "50.0003",
            "10.0001",
            "10.0001",
            "10.0001",
        ],
        ["g"] * 9,
    ),
    "63bb": (
        "F002",
        [
            "100.0003",
            "100.0004",
            "100.0004",
            "20.0002",
            "20.0002",
            "20.0002",
            "2.0001",
            "2.0001",
            "2.0001",
        ],
        ["g"] * 9,
    ),
}


class VideoReviewTest(unittest.TestCase):
    def test_unknown_fourcc(self):
        from unittest.mock import MagicMock, patch

        from review.analysis import analyze

        video = next(SAMPLES.glob("*.mp4"))
        for codec in (-1, 2**32, float("nan"), int.from_bytes(b"mp4v", "little")):
            capture = MagicMock()
            capture.get.side_effect = [30, 300, codec]
            with (
                self.subTest(codec=codec),
                patch("review.analysis.cv2.VideoCapture", return_value=capture),
            ):
                with self.assertRaisesRegex(ValueError, "H.264"):
                    analyze(video, "F001")
                capture.release.assert_called_once()

    def test_limits(self):
        self.assertEqual(grams("2000.08", "mg"), Decimal("2.00008"))
        for v in ("199.9000", "200.1000"):
            self.assertTrue(judge(v, "g", 200))
        for v in ("199.8999", "200.1001", "-200.0000"):
            self.assertFalse(judge(v, "g", 200))

    def test_negative_lcd(self):
        cap = cv2.VideoCapture(str(next(SAMPLES.glob("13d9*.mp4"))))
        try:
            cap.set(cv2.CAP_PROP_POS_MSEC, 204000)
            ok, frame = cap.read()
            self.assertTrue(ok)
            self.assertEqual(Reader().read(frame), ("-0.1", "mg"))
        finally:
            cap.release()

    def test_sample_workflow(self):
        with tempfile.TemporaryDirectory() as folder:
            from unittest.mock import patch

            with (
                patch.dict(app.config, DATA=Path(folder), TESTING=True),
                app.app_context(),
            ):
                client = app.test_client()
                from review.security import create_user
                from review.store import transaction

                with transaction() as db:
                    create_user(
                        db, "JY001", "测试校验", "operator", "Test-Password-Only"
                    )
                client.get("/login")
                with client.session_transaction() as sess:
                    csrf = sess["_csrf"]
                client.post(
                    "/login",
                    data={
                        "_csrf": csrf,
                        "code": "JY001",
                        "password": "Test-Password-Only",
                    },
                )
                client.get("/")
                with client.session_transaction() as sess:
                    csrf = sess["_csrf"]
                for prefix, (device, values, units) in EXPECTED.items():
                    path = next(SAMPLES.glob(prefix + "*.mp4"))
                    with self.subTest(sample=prefix):
                        response = client.post(
                            "/import",
                            data={
                                "_csrf": csrf,
                                "device": device,
                                "sample": path.name,
                                "job": prefix,
                            },
                        )
                        self.assertEqual(response.status_code, 302)
                        url = response.location
                        retry = client.post(
                            "/import",
                            data={
                                "_csrf": csrf,
                                "device": device,
                                "sample": path.name,
                                "job": prefix,
                            },
                        )
                        self.assertEqual(retry.location, url)
                        key = url.rsplit("/", 1)[1]
                        rec = record(key)
                        rows = json.loads(rec["rows"])
                        self.assertEqual([r["value"] for r in rows], values)
                        self.assertEqual([r["unit"] for r in rows], units)
                        analysis = json.loads(rec["analysis"])
                        self.assertTrue(analysis["transitions"])
                        self.assertTrue(
                            any("放入" in event for _, event in analysis["events"])
                        )
                        if prefix == "13d9":
                            self.assertTrue(
                                any("R1" in event for _, event in analysis["events"])
                            )
                        cards = analysis["cards"]
                        self.assertEqual(cards["card"], device)
                        self.assertEqual(
                            cards["person"], "JY002" if prefix == "63bb" else "JY001"
                        )
                        self.assertTrue(
                            all(
                                float(a["time"]) < float(b["time"])
                                for a, b in itertools.pairwise(rows)
                            )
                        )
                        if prefix == "63bb":
                            self.assertFalse(rows[0]["sop"])
                        self.assertEqual(client.get(url).status_code, 200)
                        with client.get(
                            url + "/video", headers={"Range": "bytes=0-99"}
                        ) as stream:
                            self.assertEqual(stream.status_code, 206)
                        form = {
                            field + str(i): r[field]
                            for i, r in enumerate(rows)
                            for field in ("value", "time", "unit")
                        }
                        form.update(_csrf=csrf, version="0", value0="99.9999")
                        self.assertEqual(
                            client.post(url + "/save", data=form).status_code, 400
                        )
                        form["reason"] = "逐帧核对测试"
                        self.assertEqual(
                            client.post(url + "/save", data=form).status_code, 302
                        )
                        self.assertEqual(
                            client.post(url + "/save", data=form).status_code, 409
                        )
                        self.assertEqual(
                            json.loads(record(key)["history"])[0]["changes"][0][
                                "before"
                            ]["value"],
                            values[0],
                        )
                import io

                response = client.post(
                    "/import",
                    data={
                        "device": "F001",
                        "_csrf": csrf,
                        "video": (io.BytesIO(b"broken"), "bad.mp4"),
                    },
                )
                self.assertEqual(response.status_code, 400)
                self.assertFalse(list((Path(folder) / "videos").iterdir()))
