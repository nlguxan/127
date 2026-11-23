"""独立临时数据目录中的角色、版本、归档和灾备验收。"""

import json
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from review.app import SAMPLES, app, record
from review.domain import details
from review.maintenance import restore
from review.security import create_user
from review.store import DEFAULT_TEMPLATE, database, dump, seed_config, transaction


class SystemTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.folder = Path(temp.name)
        self.addCleanup(temp.cleanup)
        cfg = patch.dict(app.config, DATA=self.folder / "data", TESTING=True)
        cfg.start()
        self.addCleanup(cfg.stop)
        ctx = app.app_context()
        ctx.push()
        self.addCleanup(ctx.pop)
        rows = [
            dict(
                value=str(w),
                unit="g",
                time=str(i * 10 + 5),
                sop=True,
                range="220",
                verification="对照测试画面确认",
            )
            for i, w in enumerate([200] * 3 + [50] * 3 + [10] * 3)
        ]
        result = dict(
            duration=270,
            selected=list(range(9)),
            cards={"person": "JY001", "card": "F001"},
            intervals=[],
            gaps=[],
        )
        meta = dict(
            start="2026-11-16T09:00:00",
            clean="是",
            level="是",
            internal="是",
            external="是",
            person="JY001",
            card="F001",
            box="FM2512920",
            remark="无",
        )
        with transaction() as db:
            for code, role in [
                ("ADMIN", "admin"),
                ("JY001", "operator"),
                ("FH001", "reviewer"),
            ]:
                create_user(db, code, code, role, "仅供测试test1234")
            path = next(SAMPLES.glob("295*.mp4"))
            db.execute(
                """INSERT INTO records(id,name,path,device,analysis,rows,history,version,owner,meta,config,template)
                         VALUES('test',?,?,'F001',?,?,'[]',0,'JY001',?,?,?)""",
                (
                    path.name,
                    str(path),
                    dump(result),
                    dump(rows),
                    dump(meta),
                    dump(seed_config("F001")),
                    dump(DEFAULT_TEMPLATE),
                ),
            )
        self.operator = self.login("JY001")
        self.reviewer = self.login("FH001")
        self.admin = self.login("ADMIN")
        self.url = "/records/test"

    def login(self, code):
        client = app.test_client()
        client.get("/login")
        response = self.post(client, "/login", code=code, password="仅供测试test1234")
        self.assertEqual(response.status_code, 302)
        client.get("/", follow_redirects=True)
        return client

    def post(self, client, url, *, confirm=True, **values):
        with client.session_transaction() as sess:
            csrf = sess["_csrf"]
        form = {"_csrf": csrf, **values}
        response = client.post(url, data=form)
        if confirm and response.status_code == 200 and response.mimetype == "text/html":
            import re

            challenge = re.search(
                r'name="confirmation" value="([^"]+)"', response.get_data(as_text=True)
            )
            if challenge:
                return client.post(url, data={**form, "confirmation": challenge[1]})
        return response

    def edit(self, **kwargs):
        kwargs.setdefault("version", str(record("test")["version"]))
        return self.post(self.operator, self.url + "/save", **kwargs)

    def decision(self, name, **kwargs):
        kwargs.setdefault("version", str(record("test")["version"]))
        return self.post(self.reviewer, self.url + "/review", decision=name, **kwargs)

    def test_accounts_permissions_and_configuration(self):
        self.assertEqual(app.test_client().get(self.url + "/video").status_code, 302)
        self.assertEqual(self.operator.get("/admin").status_code, 403)
        self.assertEqual(self.admin.get(self.url).status_code, 403)
        self.assertEqual(self.reviewer.get("/config").status_code, 200)
        self.assertEqual(
            self.post(
                self.admin,
                "/admin",
                kind="profile",
                epoch="0",
                code="JY001",
                name="一",
                role="operator",
            ).status_code,
            302,
        )
        self.assertEqual(self.operator.get(self.url + "/video").status_code, 302)
        c = seed_config("F002")
        form = {k: v for k, v in c.items() if isinstance(v, str)}
        form.update(
            weights="100,20,2",
            ranges="120,40",
            divisions="0.1,0.01",
            groups="1,2,2",
            version="1",
            active="on",
        )
        self.assertEqual(
            self.post(self.reviewer, "/config", **form, limits="1,2").status_code, 400
        )
        self.assertEqual(self.post(self.reviewer, "/config", **form).status_code, 302)
        self.assertEqual(self.post(self.reviewer, "/config", **form).status_code, 409)
        disable = dict(form, version="2", active="off")
        preview = self.post(self.reviewer, "/config", confirm=False, **disable)
        self.assertIn("再次确认操作", preview.get_data(as_text=True))
        with closing(database()) as db:
            self.assertEqual(
                db.execute(
                    "SELECT max(revision) FROM configs WHERE code='F002'"
                ).fetchone()[0],
                2,
            )
        self.assertEqual(
            self.post(
                self.reviewer,
                "/config",
                kind="template",
                version="1",
                layout="横向",
                title="实验室用表",
                extra="湿度",
                note_label="处置",
            ).status_code,
            302,
        )
        self.assertEqual(details(record("test"))["tpl"]["revision"], 1)
        with closing(database()) as db:
            self.assertGreater(
                db.execute(
                    "SELECT count(*) FROM audit WHERE action LIKE '拒绝%'"
                ).fetchone()[0],
                0,
            )
            self.assertEqual(
                db.execute(
                    "SELECT max(revision) FROM configs WHERE code='F002'"
                ).fetchone()[0],
                2,
            )

    def test_box_lifecycle_and_audit(self):
        form = dict(kind="box", code="FM2512920", weights="200,50,10", version="1")
        first = self.post(self.reviewer, "/config", confirm=False, **form)
        self.assertIn("再次确认操作", first.get_data(as_text=True))
        with closing(database()) as db:
            self.assertEqual(
                db.execute(
                    "SELECT max(revision) FROM boxes WHERE code=?", (form["code"],)
                ).fetchone()[0],
                1,
            )
        self.assertEqual(
            self.post(
                self.reviewer,
                "/config",
                kind="box",
                code="FM2512920",
                weights="200,50,10",
                version="1",
            ).status_code,
            302,
        )
        self.assertEqual(self.edit(intent="submit", signed="on").status_code, 400)
        self.assertEqual(
            self.post(
                self.reviewer,
                "/config",
                kind="box",
                code="FM2512920",
                weights="200,50,10",
                version="2",
                active="on",
            ).status_code,
            302,
        )
        self.assertEqual(
            self.post(
                self.admin, "/admin", kind="medium", medium="测试U盘", event="接入"
            ).status_code,
            302,
        )
        self.assertEqual(self.post(self.admin, "/rehearsal").status_code, 302)
        self.assertIn(
            "恢复演练通过", self.admin.get("/admin?log=恢复演练").get_data(as_text=True)
        )
        self.assertEqual(self.edit(intent="submit", signed="on").status_code, 302)
        self.assertEqual(
            self.operator.get("/reports").get_data(as_text=True).count("<svg"), 0
        )

    def test_required_fields_ranges_and_release(self):
        for fields in [
            dict(person="JY002"),
            dict(card="F002"),
            dict(box="X"),
            dict(range0="40"),
            dict(clean="否"),
            dict(time1="5", reason="校对"),
            dict(internal="NA"),
            dict(start=""),
            dict(signed=""),
        ]:
            data = dict(intent="submit", signed="on")
            data.update(fields)
            with self.subTest(fields=fields):
                self.assertEqual(self.edit(**data).status_code, 400)
        self.assertEqual(
            self.edit(
                intent="submit",
                signed="on",
                reason="称量超限",
                value0="201.0000",
                stable_checked0="满3秒",
                verification0="已回看",
                remark="已停用并报修",
            ).status_code,
            302,
        )
        self.assertEqual(
            self.decision("确认", opinion="已核对超限，停用").status_code, 302
        )
        d = details(record("test"))
        self.assertEqual((d["overall"], d["release"]), ("不合格", "不可使用"))

    def test_review_export_statistics_and_restore(self):
        self.assertEqual(self.reviewer.get(self.url + "/pdf").status_code, 409)
        self.assertEqual(
            self.edit(
                intent="submit",
                signed="on",
                action_kind="开仓",
                action_time="2",
                receipt0="测试票号",
                lims0="测试来源",
            ).status_code,
            302,
        )
        self.assertEqual(self.decision("退回", opinion="").status_code, 400)
        self.assertEqual(self.decision("退回", opinion="补充处置说明").status_code, 302)
        self.assertEqual(
            self.edit(intent="submit", signed="on", remark="已对照原片").status_code,
            302,
        )
        self.assertEqual(self.edit(remark="重新核对").status_code, 302)
        self.assertEqual(record("test")["state"], "草稿")
        self.assertEqual(self.decision("确认", opinion="复核").status_code, 409)
        self.assertEqual(self.edit(intent="submit", signed="on").status_code, 302)
        self.assertEqual(self.decision("确认", opinion="复核测试").status_code, 302)
        self.assertEqual(self.edit(value0="999").status_code, 409)
        self.assertEqual(self.operator.get(self.url + "/pdf").status_code, 403)
        with patch("review.reports.pdf_bytes", side_effect=OSError("测试生成失败")):
            self.assertEqual(self.reviewer.get(self.url + "/pdf").status_code, 503)
        self.assertEqual(record("test")["state"], "已确认")
        pdf = self.reviewer.get(self.url + "/pdf").data
        self.assertTrue(pdf.startswith(b"%PDF"))
        self.assertEqual(pdf, self.reviewer.get(self.url + "/pdf").data)
        self.assertEqual(self.reviewer.get("/pdf?from=2030-01-01").status_code, 404)
        self.assertEqual(
            self.reviewer.get(
                "/pdf?device=F001&from=2026-11-16&to=2026-11-16"
            ).status_code,
            200,
        )
        page = self.operator.get("/reports?device=F001&week=2026-11-18").get_data(
            as_text=True
        )
        self.assertEqual(page.count("<svg"), 3)
        self.assertIn("2026-11-20", page)
        self.assertIn("可使用", page)
        week_pdf = self.reviewer.get("/reports?device=F001&week=2026-11-16&format=pdf")
        self.assertTrue(week_pdf.data.startswith(b"%PDF"))
        self.assertEqual(self.operator.get("/reports?format=pdf").status_code, 403)
        self.assertIn(
            "inline",
            self.reviewer.get(self.url + "/pdf?preview=1").headers[
                "Content-Disposition"
            ],
        )
        parent = record("test")
        corr = self.post(
            self.operator,
            self.url + "/correct",
            reason="演示更正版",
            version=str(parent["version"]),
        )
        self.assertEqual(corr.status_code, 302)
        self.assertEqual(record(corr.location.split("/")[-1])["parent"], "test")
        self.assertEqual(
            self.post(
                self.operator,
                self.url + "/correct",
                reason="重复",
                version=str(parent["version"]),
            ).status_code,
            409,
        )
        with self.post(self.admin, "/backup") as response:
            archive = self.folder / "archive.zip"
            archive.write_bytes(response.data)
        dest = self.folder / "restore"
        restore(archive, dest)
        with patch.dict(app.config, DATA=dest), closing(database()) as db:
            self.assertEqual(db.execute("PRAGMA integrity_check").fetchone()[0], "ok")
            self.assertTrue(Path(record("test")["path"]).is_file())
            self.assertEqual(
                pdf,
                db.execute("SELECT pdf FROM archives WHERE id='test'").fetchone()[0],
            )
            self.assertEqual(json.loads(record("test")["meta"])["reviewer"], "FH001")

    def test_password_and_profile_are_separate(self):
        with transaction() as db:
            db.execute("UPDATE users SET active=0 WHERE code='JY001'")
        self.assertEqual(
            self.post(
                self.admin,
                "/admin",
                kind="password",
                code="JY001",
                password="新口令test12345",
            ).status_code,
            302,
        )
        self.assertEqual(
            self.post(
                self.admin,
                "/admin",
                kind="password",
                code="JY010",
                password="新口令test12345",
            ).status_code,
            404,
        )
        self.assertEqual(
            self.post(
                self.admin,
                "/admin",
                kind="create",
                code="JY001",
                name="重名",
                role="operator",
                password="重复test12345",
            ).status_code,
            409,
        )
        with closing(database()) as db:
            u = db.execute("SELECT * FROM users WHERE code='JY001'").fetchone()
            self.assertEqual(
                (u["name"], u["role"], u["active"]), ("JY001", "operator", 0)
            )
            from werkzeug.security import check_password_hash

            self.assertTrue(check_password_hash(u["password"], "新口令test12345"))
            self.assertIsNone(
                db.execute("SELECT 1 FROM users WHERE code='JY010'").fetchone()
            )

    def test_repeat_ranges_and_incomplete_draft(self):
        c = seed_config("F002")
        form = {k: v for k, v in c.items() if isinstance(v, str)}
        form.update(
            weights="100,20,2",
            ranges="120,120.00",
            divisions="0.1,0.01",
            groups="1,2,2",
            version="1",
            active="on",
        )
        self.assertIn(
            "各量程上限必须不同",
            self.post(self.reviewer, "/config", **form).get_data(as_text=True),
        )
        self.assertEqual(
            self.post(
                self.operator, self.url + "/correct", version="0", reason="已填写"
            ).status_code,
            409,
        )
        self.assertEqual(
            self.edit(value2="", time2="", reason="待核对").status_code, 302
        )
        page = self.operator.get(self.url).get_data(as_text=True)
        self.assertIn("第 4 次 · 35 秒", page)
        self.assertNotIn("第 3 次 · 35 秒", page)

    def test_second_confirmation_and_exports(self):
        from io import BytesIO
        from urllib.parse import unquote

        from openpyxl import load_workbook

        self.edit(intent="submit", signed="on")
        response = self.decision("确认", opinion="检查", confirm=False)
        self.assertIn("再次确认操作", response.get_data(as_text=True))
        self.assertEqual(record("test")["state"], "待复核")
        self.assertEqual(self.decision("确认", opinion="检查").status_code, 302)
        self.assertEqual(
            self.post(
                self.operator,
                self.url + "/correct",
                version=str(record("test")["version"]),
                reason="检查",
                confirm=False,
            ).status_code,
            200,
        )
        with closing(database()) as db:
            self.assertEqual(
                db.execute("SELECT count(*) FROM records").fetchone()[0], 1
            )
        pdf = self.reviewer.get(self.url + "/pdf")
        self.assertIn("校验记录_test.pdf", unquote(pdf.headers["Content-Disposition"]))
        week = self.reviewer.get("/reports?device=F001&week=2026-11-18&format=pdf")
        self.assertIn(
            "F001_2026-11-16.pdf", unquote(week.headers["Content-Disposition"])
        )
        xlsx = self.reviewer.get("/excel?from=2026-11-16&to=2026-11-16")
        book = load_workbook(BytesIO(xlsx.data))
        rows = list(book.active.values)
        self.assertEqual(len(rows), 10)
        self.assertEqual(
            rows[1][:7], ("test", "F001", "2026-11-16 09:00", 1, "200", "200", "g")
        )
        self.assertEqual(self.operator.get("/excel").status_code, 403)
        self.assertEqual(self.reviewer.get("/excel?from=2035-01-01").status_code, 404)
        with transaction() as db:
            db.execute("""INSERT INTO records SELECT 'second',name,path,device,analysis,rows,history,version,owner,state,
                       json_set(meta,'$.start','2026-11-17T10:00'),config,template,parent FROM records WHERE id='test'""")
        batch = self.reviewer.get("/pdf")
        self.assertIn(
            "2026-11-16至2026-11-17_2条.pdf",
            unquote(batch.headers["Content-Disposition"]),
        )

    def test_legacy_upgrade(self):
        import sqlite3

        legacy = self.folder / "legacy"
        legacy.mkdir()
        with closing(sqlite3.connect(legacy / "reviews.sqlite")) as db:
            db.execute(
                "CREATE TABLE records(id TEXT PRIMARY KEY,name TEXT,path TEXT,device TEXT,analysis TEXT,rows TEXT,history TEXT,version INTEGER)"
            )
            for device in ["F001", "F002", "F003"]:
                db.execute(
                    "INSERT INTO records VALUES(?,?,?,?,?,?,?,0)",
                    (
                        device,
                        "video",
                        "sample",
                        device,
                        '{"duration":12}',
                        dump([dict(value="1", unit="g", time="1", sop=True)] * 9),
                        "[]",
                    ),
                )
            db.execute(
                "CREATE TABLE users(code TEXT PRIMARY KEY,name TEXT,role TEXT,password TEXT,active INTEGER)"
            )
            db.execute(
                "INSERT INTO users VALUES('old','原用户','reviewer','old-hash',0)"
            )
            db.execute("CREATE TABLE settings(name TEXT PRIMARY KEY,value TEXT)")
            db.execute("INSERT INTO settings VALUES('timeout','22')")
            db.execute(
                "UPDATE records SET rows=NULL, analysis=NULL WHERE device='F002'"
            )
            db.execute("ALTER TABLE records ADD COLUMN config TEXT")
            db.execute("ALTER TABLE records ADD COLUMN template TEXT")
            snapshot = dump(dict(seed_config("F001"), revision=7))
            template = dump(dict(DEFAULT_TEMPLATE, revision=4))
            db.execute(
                "UPDATE records SET config=?, template=? WHERE id='F001'",
                (snapshot, template),
            )
            db.commit()
        with patch.dict(app.config, DATA=legacy), transaction() as db:
            kept = db.execute(
                "SELECT config, template FROM records WHERE id='F001'"
            ).fetchone()
            self.assertEqual(tuple(kept), (snapshot, template))
            self.assertEqual(
                tuple(
                    db.execute(
                        "SELECT password,active,epoch FROM users WHERE code='old'"
                    ).fetchone()
                ),
                ("old-hash", 0, 0),
            )
            self.assertEqual(
                db.execute(
                    "SELECT value FROM settings WHERE name='timeout'"
                ).fetchone()[0],
                "22",
            )
            self.assertEqual(
                details(db.execute("SELECT * FROM records WHERE id='F002'").fetchone())[
                    "overall"
                ],
                "记录不完整",
            )
            for code in ("F001", "F002", "F003"):
                d = details(
                    db.execute("SELECT * FROM records WHERE id=?", (code,)).fetchone()
                )
                self.assertEqual(d["overall"] == "配置缺失", code == "F003")
                self.assertEqual(d["tpl"]["revision"], 4 if code == "F001" else 1)
            create_user(db, "JY001", "测试", "operator", "仅供测试test1234")
        with patch.dict(app.config, DATA=legacy):
            client = self.login("JY001")
            self.assertIn(
                "历史记录缺少配置", client.get("/records/F003").get_data(as_text=True)
            )
            self.assertEqual(client.get("/?result=配置缺失").status_code, 200)

    def test_record_integrity_at_each_gate(self):
        original = json.loads(record("test")["rows"])
        for n in (0, 8, 10):
            rows = (original + original)[:n]
            with self.subTest(n=n):
                with transaction() as db:
                    db.execute(
                        "UPDATE records SET rows=?,state='草稿' WHERE id='test'",
                        (dump(rows),),
                    )
                self.assertIn(
                    "记录不完整", self.operator.get(self.url).get_data(as_text=True)
                )
                self.assertEqual(
                    self.edit(intent="submit", signed="on").status_code, 409
                )
                with transaction() as db:
                    db.execute("UPDATE records SET state='待复核'")
                self.assertEqual(self.decision("确认", opinion="核对").status_code, 409)
                with transaction() as db:
                    db.execute("UPDATE records SET state='已确认'")
                for endpoint in (self.url + "/pdf", "/pdf", "/excel", "/reports"):
                    self.assertEqual(self.reviewer.get(endpoint).status_code, 409)
                self.assertEqual(json.loads(record("test")["rows"]), rows)
        original[0].pop("sop")
        with transaction() as db:
            db.execute("UPDATE records SET rows=?,state='草稿'", (dump(original),))
        self.assertIn(
            "须回看", self.edit(intent="submit", signed="on").get_data(as_text=True)
        )

    def test_backup_failure_audit_and_exports(self):
        with transaction() as db:
            db.execute("UPDATE records SET path=''")
        response = self.post(self.admin, "/backup")
        self.assertEqual(response.status_code, 503)
        self.assertIn("test 缺少原片", response.get_data(as_text=True))
        response = self.admin.get("/admin/audit.csv?log=备份失败")
        self.assertIn("test 缺少原片", response.data.decode("utf-8-sig"))
        self.assertEqual(self.operator.get("/admin/audit.csv").status_code, 403)
        self.assertNotIn(
            "下载演示 Excel", self.reviewer.get("/?state=待复核").get_data(as_text=True)
        )

    def test_invalid_optional_fields(self):
        for col, field, value in [
            ("analysis", "cards", None),
            ("analysis", "cards", []),
            ("meta", "size", "unknown"),
            ("meta", "actions", "invalid"),
            ("meta", "remark", None),
            *(
                ("analysis", k, None)
                for k in ("intervals", "events", "transitions", "gaps")
            ),
        ]:
            with self.subTest(field=field, value=value):
                original = record("test")[col]
                with transaction() as db:
                    db.execute(
                        f"UPDATE records SET {col}=?",
                        (dump(dict(json.loads(original), **{field: value})),),
                    )
                self.assertEqual(self.operator.get(self.url).status_code, 200)
                with transaction() as db:
                    db.execute(f"UPDATE records SET {col}=?", (original,))
        with transaction() as db:
            db.execute("UPDATE records SET history=?", (dump([dict(changes=None)]),))
        self.assertEqual(self.operator.get(self.url).status_code, 200)

    def test_draft_privacy_and_unknown_unit(self):
        with transaction() as db:
            db.execute("UPDATE records SET owner='OTHER'")
        for client in (self.reviewer, self.operator):
            for query in ("", "?scope=lab", "?device=F001", "?state=草稿"):
                self.assertNotIn(
                    'href="/records/test"',
                    client.get("/" + query).get_data(as_text=True),
                )
            for suffix in ("", "/video", "/photo/0", "/keyframe/0"):
                self.assertEqual(client.get(self.url + suffix).status_code, 403)
        rows = json.loads(record("test")["rows"])
        rows[0]["unit"] = ""
        with transaction() as db:
            db.execute("UPDATE records SET owner='JY001', rows=?", (dump(rows),))
        self.assertIn("待核对", self.operator.get(self.url).get_data(as_text=True))

    def test_broken_review_queue_and_export(self):
        with transaction() as db:
            db.execute("UPDATE records SET rows='[]',state='待复核'")
        self.assertIn("退回修正", self.reviewer.get(self.url).get_data(as_text=True))
        self.assertEqual(self.decision("退回", opinion="重新采集").status_code, 302)
        self.assertEqual(record("test")["state"], "已退回")
        self.assertIn("重新采集", self.operator.get(self.url).get_data(as_text=True))
        with transaction() as db:
            db.execute("UPDATE records SET state='已确认'")
        self.assertNotIn(
            "下载演示 Excel", self.reviewer.get("/").get_data(as_text=True)
        )
        self.assertEqual(self.reviewer.get("/excel").status_code, 409)

    def test_invalid_catalog_and_settings(self):
        with transaction() as db:
            for table in ("configs", "templates", "boxes"):
                db.execute(f"UPDATE {table} SET body='bad record'")
            db.execute("UPDATE settings SET value=NULL WHERE name='timeout'")
            db.execute(
                "UPDATE settings SET value='invalid' WHERE name IN ('unstable','confidence')"
            )
        self.assertEqual(app.test_client().get("/login").status_code, 200)
        self.assertEqual(self.operator.get("/").status_code, 200)
        page = self.reviewer.get("/config")
        self.assertEqual(page.status_code, 200)
        for table in ("configs", "templates", "boxes"):
            self.assertIn(table, page.get_data(as_text=True))

    def test_missing_photo_and_keyframe_permissions(self):
        rows = json.loads(record("test")["rows"])
        rows[0]["photo"] = "missing-id"
        with transaction() as db:
            db.execute("UPDATE records SET rows=? WHERE id='test'", (dump(rows),))
        self.assertEqual(self.operator.get(self.url + "/photo/0").status_code, 404)
        frame = self.operator.get(self.url + "/keyframe/0")
        self.assertEqual(frame.mimetype, "image/jpeg")
        self.assertTrue(frame.data.startswith(bytes.fromhex("ffd8")))
        self.assertEqual(self.operator.get(self.url + "/keyframe/0").data, frame.data)

    def test_judgment_snapshot(self):
        self.assertEqual(self.edit(intent="submit", signed="on").status_code, 302)
        self.assertEqual(self.decision("确认", opinion="复核通过").status_code, 302)
        result = json.loads(record("test")["meta"])["judgment"]
        self.assertEqual(
            (result["overall"], result["release"], len(result["measurements"])),
            ("合格", "可使用", 9),
        )
        self.assertTrue(all(r["passed"] for r in result["measurements"]))
