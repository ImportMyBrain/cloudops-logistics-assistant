"""离线验收，不访问外部接口，数据写入临时目录。"""

from datetime import datetime, timedelta
from io import BytesIO
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient
from openpyxl import load_workbook
import requests

import app
from assistant_query import interpret
from business import demo, evaluate, query, FMT, PICK, TRANSIT, OK, DELIVERY
from sheets import write_table

NOW = datetime(2026, 12, 18, 16, 30)
ASK = "昨天北京仓发出的订单，超过24小时没揽收的有多少，按快递公司分组并生成催办单"
FOLLOW = "其中顺丰的订单有哪些？帮我单独导出来。"


class Rules(unittest.TestCase):
    def test_cutoffs(self):
        for name, hours, kind in [
            ("待揽收", 24, PICK),
            ("运输中", 48, TRANSIT),
            ("派送中", 48, TRANSIT),
        ]:
            for extra in [-1, 0, 1]:
                start = (NOW - timedelta(hours=hours, minutes=extra)).strftime(FMT)
                rows = [dict(status=name, shipped=start, updated=start)]
                self.assertEqual(next(evaluate(rows, NOW))["kind"], kind if extra > 0 else OK)
        for name, kind in [("已签收", OK), ("派送异常", DELIVERY)]:
            self.assertEqual(next(evaluate([dict(status=name, updated=start)], NOW))["kind"], kind)

    def test_custom_hours(self):
        rows = demo(NOW)
        self.assertGreater(len(query(rows, {"kind": PICK, "hours": 2}, NOW)), 42)
        self.assertEqual(len(query(rows, {"kind": PICK, "hours": 200}, NOW)), 0)

    def test_offline(self):
        rows = demo(NOW)
        config = patch.dict(os.environ, DEEPSEEK_API_KEY="offline")
        with config, patch("assistant_query.llm", side_effect=requests.Timeout):
            f, act, src = interpret(ASK, {}, rows, NOW, True)
            self.assertIn("本地规则", src)
            self.assertEqual(len(query(rows, f, NOW)), 12)
            self.assertEqual(act, "催办")
            follow, act, _ = interpret(FOLLOW, f, rows, NOW, True)
            self.assertEqual(len(query(rows, follow, NOW)), 5)
            self.assertEqual(act, "导出")

    def test_bad_intent(self):
        for bad in ("谢谢", "帮我查月球仓的异常", "帮我拦截 SO45678"):
            with self.assertRaises(ValueError):
                interpret(bad, {}, demo(NOW), NOW, False)

    def test_model_only_paraphrase(self):
        rows = demo(NOW)
        result = dict(warehouse="北京仓", day="2026-12-17", kind=PICK, action="查询")
        config = patch.dict(os.environ, DEEPSEEK_API_KEY="offline")
        with config, patch("assistant_query.llm", return_value=result):
            f, _, _ = interpret("帝都的库前一天发出去的包裹，快递一直没取走", {}, rows, NOW, True)
            self.assertEqual(len(query(rows, f, NOW)), 12)

    def test_average_keeps_current_scope(self):
        rows = demo(NOW)
        question = "最近三天比较北京仓和上海仓的平均停留时间"
        for kind in ("全部", "异常"):
            other = "异常" if kind == "全部" else "全部"
            fake = {"action": "查询", "kind": other, "reset": True, "carrier": "全部"}
            with patch.dict(os.environ, DEEPSEEK_API_KEY="offline"), patch(
                "assistant_query.llm", return_value=fake
            ):
                current = {"kind": kind, "carrier": "中通快递"}
                result, _, _ = interpret(question, current, rows, NOW, True)
                self.assertEqual(result["kind"], kind)
                self.assertEqual(result["carrier"], "中通快递")
        explicit, _, _ = interpret(question + "，包括正常订单", {}, rows, NOW, False)
        self.assertEqual(explicit["kind"], "全部")


class Web(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = TemporaryDirectory()
        cls.db = patch.object(app, "DB", Path(cls.temp.name) / "db.sqlite")
        cls.now = patch.object(app, "clock", return_value=NOW)
        cls.db.start()
        cls.now.start()
        cls.client = TestClient(app.app, headers={"X-CloudOps": "1"})
        cls.client.post(
            "/api/setup", json={"username": "unit-test", "password": "test-only-password"}
        ).raise_for_status()

    @classmethod
    def tearDownClass(cls):
        cls.client.close()
        cls.db.stop()
        cls.now.stop()
        cls.temp.cleanup()

    def setUp(self):
        self.batch = self.client.post("/api/rehearse").json()["batch"]

    def send(self, path, **kw):
        result = self.client.post("/api/" + path, json=dict(batch=self.batch, **kw))
        self.assertEqual(result.status_code, 200, result.text[:200])
        return result.json()

    def test_demo(self):
        s = self.client.get("/api/state").json()
        self.assertEqual(len(s["rows"]), 1286)
        self.assertEqual(
            [sum(r["kind"] == k for r in s["rows"]) for k in (PICK, TRANSIT, DELIVERY)], [42, 28, 16]
        )
        self.assertEqual(len(self.send("query", text="查一下运输停滞超过 48 小时的订单")["rows"]), 28)
        self.assertEqual(len(self.send("query", text="汇总各快递公司的派送异常")["rows"]), 16)
        self.assertEqual(len(self.send("query", text=s["rows"][-1]["waybill"])["rows"]), 1)
        self.assertEqual(len(self.send("query", text="查订单 SO00000")["rows"]), 0)

    def test_flow(self):
        res = self.send("query", text=ASK)
        self.assertEqual(len(res["rows"]), 12)
        res = self.send("query", text=FOLLOW, filters=res["filters"])
        selection = dict(filters=res["filters"], ids=[r["id"] for r in res["rows"]])
        self.assertEqual(len(selection["ids"]), 5)
        group = self.send("preview", **selection)
        self.assertEqual(len(group), 1)
        self.assertEqual(group[0]["carrier"], "顺丰速运")
        self.assertEqual(self.send("tickets", **selection)["count"], 5)
        self.assertEqual(self.send("tickets", **selection)["count"], 0)
        self.assertFalse(self.send("preview", **selection))
        ticket = self.client.get("/api/state", params={"batch": self.batch}).json()["tickets"][0]
        self.send("progress", ticket=ticket["ticket"], done=True)
        exported = self.client.post("/api/export", json=dict(batch=self.batch, **selection))
        wb = load_workbook(BytesIO(exported.content))
        self.assertEqual(wb.sheetnames, ["订单明细", "分组统计"])
        rows = list(wb.active.values)[1:]
        self.assertEqual(len(rows), 5)
        self.assertTrue(
            all(r[2] == "北京仓" and r[3] == "顺丰速运" and r[7] == PICK and r[8] > 1440 for r in rows)
        )
        self.assertEqual(sum(r[10] == "已完成" for r in rows), 1)
        self.assertEqual(wb.worksheets[1]["D2"].value, 5)
        self.assertEqual(self.client.get("/api/state").json()["tickets"], [])

    def test_export_rechecks_scope(self):
        res = self.send("query", text=ASK)
        for path in ("export", "tickets", "preview"):
            result = self.client.post(
                "/api/" + path,
                json=dict(batch=self.batch, filters={"kind": TRANSIT}, ids=[res["rows"][0]["id"]]),
            )
            self.assertEqual(result.status_code, 409)

    def test_template(self):
        data = self.client.get("/api/template").content
        self.batch = self.client.post("/api/import", content=data).json()["batch"]
        with patch("assistant_query.llm", side_effect=AssertionError("external call")):
            res = self.send("query", text="查揽收超时的订单", ai=True)
        self.assertEqual(len(res["rows"]), 3)
        self.assertEqual(res["source"], "本地规则")

    def test_import_rejects_invalid_data(self):
        for field, bad in [
            ("id", "=1+1"),
            ("waybill", ""),
            ("status", "未知"),
            ("shipped", "2030-01-01 00:00"),
            ("id", "repeat"),
        ]:
            data = demo(NOW)[:2]
            data[0][field] = bad if bad != "repeat" else data[1][field]
            r = self.client.post("/api/import", content=write_table(data, NOW, True))
            self.assertEqual(r.status_code, 400)
        self.assertEqual(self.client.post("/api/import", content=b"not an xlsx").status_code, 400)

    def test_empty_followed_by_longest(self):
        first = self.send("query", text=ASK)

        def follow(prev, text):
            return self.send("query", text=text, filters=prev["filters"], chat=prev["chat"])

        zt = follow(first, "有没有中通的")
        none = follow(zt, "其中超时48小时以上的")
        top = follow(none, "那把目前中通里超时时长最长的一单发给我")
        self.assertEqual([len(r["rows"]) for r in [first, zt, none, top]], [12, 3, 0, 1])
        highest = max(zt["rows"], key=lambda r: r["minutes"])
        self.assertEqual(top["rows"][0]["id"], highest["id"])
        self.assertIn(highest["waybill"], top["analysis"]["summary"])
        self.assertIn("默认时限", top["analysis"]["notice"])
        self.assertFalse(follow(none, "只看超过48小时里最长的一单")["rows"])
        self.assertFalse(follow(none, "其中最长的一单")["rows"])
        selection = dict(filters=top["filters"], ids=[highest["id"]])
        self.assertEqual(len(self.send("preview", **selection)[0]["ids"]), 1)
        downloaded = self.client.post("/api/export", json=dict(batch=self.batch, **selection))
        self.assertEqual(load_workbook(BytesIO(downloaded.content)).active.max_row, 2)
        self.assertEqual(
            self.client.post(
                "/api/tickets",
                json=dict(batch=self.batch, filters=top["filters"], ids=[zt["rows"][-1]["id"]]),
            ).status_code,
            409,
        )

    def test_multiple_groups(self):
        top = self.send("query", text="每家快递停留最久的两单")
        self.assertEqual(len(top["rows"]), 10)
        self.assertEqual(set(top["analysis"]["chart"].values()), {2})
        pair = self.send("query", text="上海仓和北京仓的订单")
        self.assertEqual({r["warehouse"] for r in pair["rows"]}, {"上海仓", "北京仓"})
        compare = self.send("query", text="最近三天比较北京仓和上海仓的平均停留时间")
        self.assertEqual(compare["analysis"]["unit"], "小时")
        self.assertEqual(set(compare["analysis"]["chart"]), {"上海仓", "北京仓"})
        self.assertTrue(all(r["shipped"][:10] >= "2026-12-16" for r in compare["rows"]))
        answers = self.send("query", text="中通和顺丰各有多少异常订单？")
        self.assertEqual(set(answers["analysis"]["chart"]), {"顺丰速运", "中通快递"})

    def test_comparison_answer_and_followup(self):
        with patch.object(app, "clock", return_value=datetime(2026, 12, 18, 11, 18)):
            self.setUp()
            result = self.send("query", text="最近三天比较北京仓和上海仓的平均停留时间。")
            self.assertEqual(len(result["rows"]), 29)
            summary = result["analysis"]["summary"]
            self.assertIn("上海仓（16 单）平均停留 40 小时 08 分", summary)
            self.assertIn("北京仓（13 单）平均停留 30 小时 10 分", summary)
            self.assertIn("比北京仓长约 9 小时 57 分", summary)
            self.assertIn("35 小时 40 分", summary)
            follow = self.send(
                "query", text="那它们相差多久？", chat=result["chat"], filters=result["filters"]
            )
            self.assertEqual(summary, follow["analysis"]["summary"])
            turns = self.client.get("/api/chats/" + result["chat"]).json()["turns"]
            self.assertEqual(turns[-1]["answer"]["analysis"]["summary"], summary)

    def test_rate(self):
        res = self.send("query", text="各仓库的异常率是多少？")
        for name, value in res["analysis"]["chart"].items():
            rows = [r for r in evaluate(demo(NOW), NOW) if r["warehouse"] == name]
            self.assertEqual(value, round(sum(r["kind"] != OK for r in rows) * 100 / len(rows), 2))

    def test_status_and_followup(self):
        signed = self.send("query", text="北京仓已签收的订单有多少")
        pending = self.send("query", text="那未签收的呢", chat=signed["chat"], filters=signed["filters"])
        self.assertGreater(len(signed["rows"]), 0)
        self.assertTrue(all(r["status"] == "已签收" for r in signed["rows"]))
        self.assertTrue(all(r["status"] != "已签收" for r in pending["rows"]))
        self.assertEqual(
            len(signed["rows"]) + len(pending["rows"]),
            sum(r["warehouse"] == "北京仓" for r in demo(NOW)),
        )
        changed = self.send("query", text="改看运输停滞订单", filters=signed["filters"])
        self.assertNotIn("status", changed["filters"])
        self.assertGreater(len(changed["rows"]), 0)
        with self.assertRaisesRegex(ValueError, "独立签收时间"):
            interpret("已签收订单里停留最久的一单", {}, demo(NOW), NOW, False)

    def test_no_anomalies_vs_no_data(self):
        answer = self.send("query", text="已签收订单的异常率是多少")
        self.assertIn("异常率 0.00%", answer["analysis"]["summary"])
        empty = self.send("query", text="2025-01-01 的异常率是多少")
        self.assertIn("无法计算", empty["analysis"]["summary"])

    def test_exclude_and_group(self):
        res = self.send("query", text="北京仓排除中通和顺丰，其他快递按停留时长取前三单")
        self.assertEqual(len(res["rows"]), 3)
        self.assertTrue(
            all(
                r["warehouse"] == "北京仓" and r["carrier"] not in {"中通快递", "顺丰速运"}
                for r in res["rows"]
            )
        )

    def test_unconfirmed_handoff(self):
        unsafe = {"action": "解答", "text": "您的包裹已交付中通快递等待揽收。"}
        with patch.dict(os.environ, DEEPSEEK_API_KEY="offline"), patch(
            "assistant_query.llm", return_value=unsafe
        ):
            answer = self.send("query", text="帮我写两句回复客户", filters={"kind": PICK}, ai=True)
        self.assertNotIn("已交付", answer["reply"])
        self.assertIn("需要核实", answer["reply"])

    def test_unverified_pickup_and_promises(self):
        from assistant_query import check_reply

        for line in ("包裹正在等待中通快递上门揽收。", "我们会持续跟进并及时同步进展。"):
            self.assertIn("需要核实", check_reply(line, "回复客户", {"kind": PICK}))
        safe = "目前还未看到揽收扫描，可能存在同步延迟。"
        self.assertEqual(check_reply(safe, "回复客户", {"kind": PICK}), safe)

    def test_general_question_keeps_scope(self):
        a = self.send("query", text=ASK)
        general = self.send(
            "query", text="为什么出库了快递还没揽收？", chat=a["chat"], filters=a["filters"]
        )
        self.assertIn("扫描", general["reply"])
        self.assertFalse(general["rows"])
        self.assertEqual(general["filters"], a["filters"])
        with patch.dict(os.environ, DEEPSEEK_API_KEY="offline"), patch("requests.Session.post") as post:
            post.return_value.json.return_value = {
                "choices": [{"message": {"content": "请核实交接记录。"}}]
            }
            info = self.send(
                "query", text="帮我写一段更短的回复", ai=True, chat=a["chat"], filters=general["filters"]
            )
            self.assertEqual(info["reply"], "请核实交接记录。")
            self.assertNotIn("tools", post.call_args.kwargs["json"])
            self.assertNotIn("_background", info["trace"])

    def test_normal_orders_skipped(self):
        r = self.send("query", filters={"kind": OK})["rows"][0]
        self.assertEqual(self.send("tickets", filters={"kind": "全部"}, ids=[r["id"]])["count"], 0)

    def test_access_control(self):
        guest = TestClient(app.app, headers={"X-CloudOps": "1"})
        for route in ["state", "history", "chats", "template"]:
            self.assertEqual(guest.get("/api/" + route).status_code, 401)
        for route in ["query", "tickets", "rehearse", "import", "preview", "export", "progress"]:
            self.assertEqual(guest.post("/api/" + route, json={}).status_code, 401)
        creds = {"username": "unit-test", "password": "test-only-password"}
        self.assertEqual(guest.post("/api/setup", json=creds).status_code, 409)
        self.assertEqual(
            guest.post("/api/login", json=dict(creds, password="wrong-pass")).status_code, 401
        )
        self.assertEqual(guest.post("/api/login", json=creds).status_code, 200)
        self.assertEqual(guest.get("/api/account").json()["username"], "unit-test")
        guest.post("/api/logout")
        self.assertEqual(guest.get("/api/state").status_code, 401)
        guest.close()

    def test_conversation(self):
        res = self.send("query", text=ASK)
        key = res["chat"]
        path = "/api/chats/" + key
        self.send("query", text=FOLLOW, chat=key, filters=res["filters"])
        self.client.post(path, json={"title": "北京仓查单"}).raise_for_status()
        saved = self.client.get(path).json()
        self.assertEqual(saved["title"], "北京仓查单")
        self.assertEqual([item["answer"]["stats"]["count"] for item in saved["turns"]], [12, 5])
        self.assertEqual(saved["turns"][-1]["answer"]["trace"]["previous"]["warehouse"], "北京仓")
        other = self.client.post("/api/rehearse").json()["batch"]
        self.assertEqual(
            self.client.post("/api/query", json=dict(text=ASK, batch=other, chat=key)).status_code, 409
        )
        self.client.post(path, json={"delete": True}).raise_for_status()
        self.assertEqual(self.client.get(path).status_code, 404)

    def test_sample_age(self):
        rows = self.send("query", filters={"kind": "异常"})["rows"]
        ages = [r["minutes"] for r in rows]
        self.assertGreaterEqual(min(ages), 1440)
        self.assertLess(max(ages), 96 * 60)
        self.assertGreater(max(ages), 72 * 60)
        self.assertLess(min(ages), 30 * 60)

    def test_followup(self):
        order = self.send("query", text=ASK)
        sel = dict(filters=order["filters"], ids=[order["rows"][0]["id"]])
        self.send("tickets", **sel)
        ticket = self.send("query", text=ASK)["rows"][0]["ticket"]
        self.send("progress", ticket=ticket, comment="等待网点补扫")
        rec = self.send("query", text=ASK)["rows"][0]
        self.assertEqual(rec["followups"][0]["author"], "unit-test")
        exported = self.client.post("/api/export", json=dict(batch=self.batch, **sel))
        self.assertIn("等待网点补扫", load_workbook(BytesIO(exported.content)).active["N2"].value)

    def test_tool_trace(self):
        tool = {
            "name": "query_orders",
            "arguments": '{"action":"查询","kind":"揽收超时","warehouse":"上海仓"}',
        }
        with patch.dict(os.environ, DEEPSEEK_API_KEY="offline"), patch("requests.Session.post") as post:
            post.return_value.json.return_value = {
                "choices": [{"message": {"tool_calls": [{"function": tool}]}}],
                "usage": {"total_tokens": 123},
            }
            result = self.send("query", text="北京仓未揽收订单", ai=True)
        self.assertEqual(result["trace"]["arguments"]["warehouse"], "上海仓")
        self.assertEqual(result["filters"]["warehouse"], "北京仓")
        self.assertEqual(result["trace"]["tokens"], 123)
        self.assertNotIn("offline", str(result["trace"]))


if __name__ == "__main__":
    unittest.main()
