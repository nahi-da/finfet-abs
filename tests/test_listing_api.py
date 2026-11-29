"""v1.6.0 の API: [Azure から候補を取得] の修正、[すべての Blob を確認]、一覧の保持の状態と件数の見込み、フルスキャンの制御。"""

from __future__ import annotations

import tempfile
import time
import unittest
from pathlib import Path

from finfet_abs.azure.backend import AccountRef, AuthRef, ContainerRef
from finfet_abs.search import formats
from finfet_abs.services import setup_services

from .helpers import Client, make_app, quiet_logs

TARGET = {"storage_account": "stexample01", "container": "applogs", "auth_kind": "account_key"}
PATTERN = r"vm-logs/{{v1}}/{{dt=YYYY}}/{{dt=MM}}/{{dt=DD}}/app_{{dt=YYYYMMDDhh}}\.log"
VMS = ["batch01", "db01", "web01", "web02", "web03"]


class ListingApiTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        quiet_logs()
        cls.app = make_app(Path(tempfile.mkdtemp()), demo=True)
        setup_services(cls.app)
        cls.done: list[dict] = []
        cls.app.events.subscribe(lambda ev: cls.done.append(ev["data"]) if ev["type"] == "task.done" else None)
        cls.c = Client(cls.app.build_wsgi())
        cls.c.login(cls.app.security)

    @classmethod
    def tearDownClass(cls) -> None:
        cls.app.stop()

    def run_task(self, path: str, body: dict) -> dict:
        r = self.c.post(path, body)
        self.assertEqual(r.status, 202, r.text)
        tid = r.json()["task_id"]
        end = time.time() + 30
        while time.time() < end and not any(d["id"] == tid for d in self.done):
            time.sleep(0.05)
        res = next(d for d in self.done if d["id"] == tid)
        self.assertTrue(res["ok"], res)
        return res["result"]

    def lists(self) -> int:
        return len([r for r in self.app.services["backend"].requests if r[0] == "list"])

    def test_0_known_format_discover(self) -> None:
        # 既知の形式の入力（サブスクリプション ID・リソースグループ・リソース名）を、コンテナーの階層から取得します（v1.8.2）
        t = {"storage_account": "stexample01", "container": "insights-logs-auditevent", "auth_kind": "account_key"}
        r = self.run_task("/api/v1/known-formats/resource-logs/discover", {"target": t, "inputs": {"category": "AuditEvent", "rtype": "keyvault"}})
        self.assertEqual(r["container"], "insights-logs-auditevent")
        ins = r["inputs"]
        self.assertEqual(len(ins["sub"]["values"]), 1)
        self.assertEqual(ins["rg"]["values"], ["RG-EXAMPLE"])
        self.assertEqual(ins["resource"]["values"], ["KV-EXAMPLE"])
        # ログのカテゴリが空欄でも、コンテナー名から補います
        r3 = self.run_task("/api/v1/known-formats/resource-logs/discover", {"target": t, "inputs": {"rtype": "keyvault"}})
        self.assertEqual(r3["from_container"], {"category": "auditevent"})
        self.assertEqual(r3["inputs"]["resource"]["values"], ["KV-EXAMPLE"])
        # 入力済みの値はたどりません（その値で絞り込みます）
        r2 = self.run_task("/api/v1/known-formats/resource-logs/discover",
                           {"target": t, "inputs": {"category": "AuditEvent", "rtype": "keyvault", "rg": "RG-EXAMPLE"}})
        self.assertNotIn("rg", r2["inputs"])
        self.assertEqual(r2["inputs"]["resource"]["values"], ["KV-EXAMPLE"])

    def test_0_case_narrow_search(self) -> None:
        # 大文字・小文字が混ざった診断ログ（実環境の形）でも、空欄の入力（任意の変数）をたどって日時まで絞り込みます（v1.8.3）
        from datetime import datetime, timedelta, timezone
        from finfet_abs.azure.backend import BlobInfo
        be = self.app.services["backend"]
        now = datetime.now(timezone.utc)
        names = []
        for k in range(72):
            t = now - timedelta(hours=k)
            tail = f"y={t:%Y}/m={t:%m}/d={t:%d}/h={t:%H}/m=00/PT1H.json"
            names.append("resourceId=/subscriptions/00000000-0000-0000-0000-00000000000a/resourceGroups/Rg-Mixed/"
                         f"providers/Microsoft.KeyVault/vaults/kv-mixed/{tail}")
            names.append("resourceId=/SUBSCRIPTIONS/00000000-0000-0000-0000-00000000000B/RESOURCEGROUPS/RG-UPPER/"
                         f"PROVIDERS/MICROSOFT.KEYVAULT/VAULTS/KV-UPPER/{tail}")
        be.add_blobs("stexample01", "insights-logs-casemix", [BlobInfo(n, size=1, last_modified=now) for n in names])
        b = formats.build("resource-logs", {"category": "casemix", "rtype": "keyvault"})
        b["variables"]["dt"] = {"type": "datetime", "path_timezone": "utc", "value": {"mode": "relative", "kind": "today"}}
        cond = {"targets": [{"storage_account": "stexample01", "endpoint_suffix": "core.windows.net",
                             "container": "insights-logs-casemix", "auth_kind": "account_key"}],
                "path_pattern": b["path_pattern"], "variables": b["variables"], "input_timezone": "utc"}
        be.requests.clear()
        # 1 ページを小さくし、共通の prefix（resourceId=/）の 1 ページで終わらないようにします（終わる場合は分けません）
        settings = self.app.settings
        size = settings.get("search.page_size")
        settings.update({"search.page_size": 10})
        try:
            sid = self.c.post("/api/v1/searches", {"condition": cond}).json()["search_id"]
            end = time.time() + 30
            while time.time() < end and self.c.get(f"/api/v1/searches/{sid}").json()["status"] == "running":
                time.sleep(0.05)
        finally:
            settings.update({"search.page_size": size})
        st = self.c.get(f"/api/v1/searches/{sid}").json()
        today = f"y={now:%Y}/m={now:%m}/d={now:%d}/"
        expect = [n for n in names if today in n]
        self.assertEqual(st["matched_count"], len(expect))
        lists = [r[2] for r in be.requests if r[0] == "list" and r[1] == "insights-logs-casemix"]
        # 最初の 1 ページは共通の prefix（listing.list_target の試しの取得）。その後は、両方の表記の今日の階層だけを取得します
        self.assertEqual(lists[0], "resourceId=/")
        self.assertTrue(lists[1:] and all(today in pfx for pfx in lists[1:]), lists)
        self.assertTrue(any(pfx.startswith("resourceId=/subscriptions/") for pfx in lists), lists)
        self.assertTrue(any(pfx.startswith("resourceId=/SUBSCRIPTIONS/") for pfx in lists), lists)

    def test_0_level_walk_search(self) -> None:
        # VM が任意でも、日時が「今日」なら、VM ごとの今日の階層だけを取得します（v1.8.3）。結果は変わりません
        from finfet_abs.search.pattern import compile_path
        be = self.app.services["backend"]
        t = ContainerRef(AccountRef("stexample01", "core.windows.net", AuthRef("account_key")), "applogs")
        all_names, token = [], None
        while True:
            page = be.list_blobs_page(t, "", token, 5000)
            all_names += [b.name for b in page.items]
            token = page.continuation
            if not token:
                break
        variables = {"v1": {"type": "string", "value": {"mode": "any"}},
                     "dt": {"type": "datetime", "value": {"mode": "relative", "kind": "today"}}}
        cond = {"targets": [{"storage_account": "stexample01", "endpoint_suffix": "core.windows.net", "container": "applogs",
                             "auth_kind": "account_key"}], "path_pattern": PATTERN, "variables": variables, "input_timezone": "utc"}
        full = compile_path(PATTERN, variables, ctx=self.app.services["search"].ctx(), input_timezone="utc")
        expect = [n for n in all_names if full.match(n) is not None]
        self.assertTrue(expect)
        be.requests.clear()
        settings = self.app.settings
        size = settings.get("search.page_size")
        settings.update({"search.page_size": 10})
        try:
            sid = self.c.post("/api/v1/searches", {"condition": cond}).json()["search_id"]
            end = time.time() + 30
            while time.time() < end and self.c.get(f"/api/v1/searches/{sid}").json()["status"] == "running":
                time.sleep(0.05)
        finally:
            settings.update({"search.page_size": size})
        st = self.c.get(f"/api/v1/searches/{sid}").json()
        self.assertEqual(st["matched_count"], len(expect))
        walks = [r[2] for r in be.requests if r[0] == "walk" and r[1] == "applogs"]
        lists = [r[2] for r in be.requests if r[0] == "list" and r[1] == "applogs"]
        self.assertEqual(walks, ["vm-logs/"])
        # 最初の 1 ページは共通の prefix（vm-logs/）。その後は VM ごとの今日の階層
        self.assertEqual(lists[0], "vm-logs/")
        self.assertTrue(lists[1:] and all(p.count("/") >= 5 for p in lists[1:]), lists)
        # 画面の表示: 検索のときにさらに絞り込む見込み
        r = self.c.post("/api/v1/pattern/analyze", {"path_pattern": PATTERN, "variables": variables, "input_timezone": "utc"})
        self.assertEqual(r.status, 200, r.text)
        self.assertTrue(r.json()["walk_narrow"])
        r = self.c.post("/api/v1/pattern/analyze", {"path_pattern": r"vm-logs/{{v1}}/.*", "variables": variables, "input_timezone": "utc"})
        self.assertFalse(r.json()["walk_narrow"])

    def test_0_known_format_detect_type(self) -> None:
        # リソースの種類を、Azure にある階層から判定します（v1.8.4。依頼 2026-11-29（6））
        kv = {"storage_account": "stexample01", "container": "insights-logs-auditevent", "auth_kind": "account_key"}
        r = self.run_task("/api/v1/known-formats/resource-logs/discover", {"target": kv, "inputs": {"rtype": "storage-blob"}})
        self.assertEqual(r["selects"]["rtype"], {"matches": ["keyvault"], "chosen": "keyvault"})
        self.assertEqual(r["inputs"]["resource"]["values"], ["KV-EXAMPLE"])
        # 画面で選び直した種類（fixed）は変えません
        r = self.run_task("/api/v1/known-formats/resource-logs/discover",
                          {"target": kv, "inputs": {"rtype": "storage-blob"}, "fixed": ["rtype"]})
        self.assertEqual(r["selects"], {})
        self.assertEqual(r["inputs"].get("resource", {}).get("values", []), [])
        # ストレージアカウントのログ（ARM の表記）は、Blob のまま
        st = {"storage_account": "stexample01", "container": "insights-logs-storageread", "auth_kind": "account_key"}
        r = self.run_task("/api/v1/known-formats/resource-logs/discover", {"target": st, "inputs": {}})
        self.assertEqual(r["selects"]["rtype"]["chosen"], "storage-blob")
        self.assertEqual(r["inputs"]["rg"]["values"], ["rg-example"])

    def test_0_miss_note(self) -> None:
        # 種類が違うと 0 件。その理由（一致しなかった階層と、ある名前）を、接続先の結果に表示します（v1.8.4）
        b = formats.build("resource-logs", {"category": "auditevent", "rtype": "storage-blob"})
        b["variables"]["dt"] = {"type": "datetime", "value": {"mode": "relative", "kind": "today"}}
        cond = {"targets": [{"storage_account": "stexample01", "endpoint_suffix": "core.windows.net",
                             "container": "insights-logs-auditevent", "auth_kind": "account_key"}],
                "path_pattern": b["path_pattern"], "variables": b["variables"], "input_timezone": "utc"}
        sid = self.c.post("/api/v1/searches", {"condition": cond}).json()["search_id"]
        end = time.time() + 30
        while time.time() < end and self.c.get(f"/api/v1/searches/{sid}").json()["status"] == "running":
            time.sleep(0.05)
        st = self.c.get(f"/api/v1/searches/{sid}").json()
        self.assertEqual((st["status"], st["matched_count"]), ("completed", 0))
        t = st["targets"][0]
        self.assertEqual(t["status"], "completed")
        self.assertTrue(t["error"]["note"])
        self.assertIn("「PROVIDERS/」の下に、パスパターンの「Microsoft.Storage」に一致する名前がありません", t["error"]["message"])
        self.assertIn("MICROSOFT.KEYVAULT/", t["error"]["message"])

    def test_1_suggest_values_from_names(self) -> None:
        # 前の変数（日時）が「任意」でも、年の階層ではなく VM の名前を返します
        v = {"v1": {"type": "choice", "value": {"options": ["web01"], "selected": ["web01"]}},
             "dt": {"type": "datetime", "value": {"mode": "any"}}}
        r = self.run_task("/api/v1/suggest/values", {"target": TARGET, "name": "v1", "path_pattern": PATTERN, "variables": v})
        self.assertEqual(r["values"], VMS)
        # ファイル名の途中の変数は、その部分だけを返します
        p2 = r"vm-logs/web01/{{dt=YYYY}}/{{dt=MM}}/{{dt=DD}}/{{kind}}_{{dt=YYYYMMDDhh}}\.log"
        r2 = self.run_task("/api/v1/suggest/values", {"target": TARGET, "name": "kind", "path_pattern": p2,
                                                      "variables": {"dt": v["dt"]}})
        self.assertEqual(r2["values"], ["app"])

    def test_2_full_scan_then_held(self) -> None:
        r = self.run_task("/api/v1/pattern/infer", {"target": TARGET, "mode": "all", "refresh": True})
        self.assertTrue(r["complete"])
        n = self.lists()
        cond = {"targets": [TARGET], "path_pattern": PATTERN, "input_timezone": "utc",
                "variables": {"v1": {"type": "choice", "value": {"options": VMS, "selected": ["web01", "web02"]}},
                              "dt": {"type": "datetime", "value": {"mode": "any"}}}}
        st = self.c.post("/api/v1/listing/status", {"condition": cond}).json()
        self.assertTrue(st["held"])
        self.assertEqual(st["count"], 24 * 30 * 2)
        self.assertTrue(st["fetched_at"])
        # すべての Blob を確認: 保持した一覧を使います（要求なし）
        sc = self.run_task("/api/v1/pattern/scan", {"target": TARGET, "path_pattern": PATTERN, "names": ["v1", "dt"],
                                                    "variables": cond["variables"], "input_timezone": "utc"})
        self.assertEqual(sc["choices"]["v1"], VMS)
        self.assertTrue(sc["found"]["dt"]["first"] < sc["found"]["dt"]["last"])
        self.assertEqual(self.lists(), n)
        # 保持していない接続先は、件数の見込みを出しません
        other = dict(cond, targets=[{**TARGET, "container": "backup"}])
        self.assertFalse(self.c.post("/api/v1/listing/status", {"condition": other}).json()["held"])

    def test_3_decide(self) -> None:
        self.assertEqual(self.c.post("/api/v1/pattern/infer/x/decide", {"action": "bad"}).status, 400)
        self.assertFalse(self.c.post("/api/v1/pattern/infer/x/decide", {"action": "stop"}).json()["ok"])


if __name__ == "__main__":
    unittest.main()
