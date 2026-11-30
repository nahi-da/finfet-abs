"""Blob 名からパスパターンを作る機能（search/infer.py）。"""

from __future__ import annotations

import re
import unittest

from finfet_abs.azure.backend import AccountRef, AuthRef, BlobInfo, ContainerRef
from finfet_abs.demo.memory import MemoryBackend
from finfet_abs.search import infer
from finfet_abs.search.pattern import compile_path  # noqa: F401（パスパターンとして正しいかの確認に使う）


def pats(names, sizes=None):
    return infer.infer([(n, (sizes or {}).get(n, 1)) for n in names])


class InferTest(unittest.TestCase):
    def test_resource_log_path(self) -> None:
        names = [f"resourceId=/subscriptions/0000/y=2026/m=11/d={d:02d}/h={h:02d}/m=00/PT1H.json"
                 for d in range(1, 4) for h in range(24)]
        c = pats(names)
        self.assertEqual(len(c), 1)
        self.assertEqual(c[0]["pattern"],
                         r"resourceId=/subscriptions/0000/y={{dt=YYYY}}/m={{dt=MM}}/d={{dt=DD}}/h={{dt=hh}}/m={{dt=mm}}/PT1H\.json")
        self.assertEqual(c[0]["count"], 72)
        self.assertEqual((c[0]["first"], c[0]["last"]), ("2026-11-01T00:00:00", "2026-11-03T23:00:00"))

    def test_plain_date_folders_and_compact(self) -> None:
        names = [f"logs/2026/11/{d:02d}/app_202611{d:02d}.log" for d in range(1, 10)]
        c = pats(names)
        # 同じ日時を 2 回書いた名前は、値が食い違わなければ 1 つの dt にまとめます
        self.assertEqual(c[0]["pattern"], r"logs/{{dt=YYYY}}/{{dt=MM}}/{{dt=DD}}/app_{{dt=YYYYMMDD}}\.log")
        self.assertEqual(c[0]["variables"], {"dt": {"type": "datetime"}})
        # 食い違う（フォルダーは 11 月、ファイル名は 10 月）なら別の日時の変数
        names = [f"logs/2026/11/{d:02d}/app_202610{d:02d}.log" for d in range(1, 5)]
        c = pats(names)
        self.assertEqual(c[0]["pattern"], r"logs/{{dt=YYYY}}/{{dt=MM}}/{{dt=DD}}/app_{{dt2=YYYYMMDD}}\.log")
        # まとめた場合は、細かい単位（時）まで期間に入ります
        names = [f"vm/{d:02d}/app_202611{d:02d}{h:02d}.log" for d in (20, 21) for h in (0, 9)]
        c = pats([f"x/2026/11/{n[3:]}" for n in names])
        self.assertEqual(c[0]["last"], "2026-11-21T09:00:00")

    def test_choices_and_classes(self) -> None:
        names = [f"{app}/server{n}.txt" for app in ("web", "api") for n in range(1, 8)]
        c = pats(names)
        # 値の種類が少ない項目は、項目の全体を選択肢の変数にします（server1 の 1 だけを選択肢にしない）
        self.assertEqual(c[0]["pattern"], r"{{v1}}/{{v2}}\.txt")
        self.assertEqual(c[0]["variables"]["v1"], {"type": "choice", "value": {"options": ["api", "web"], "selected": ["api", "web"]}})
        self.assertEqual(c[0]["variables"]["v2"]["value"]["options"], [f"server{n}" for n in range(1, 8)])
        many = [f"{w}/x.txt" for w in ("alpha", "beta", "gamma", "delta", "epsilon", "zeta")]
        self.assertEqual(pats(many)[0]["pattern"], r"{{v1}}/x\.txt")
        # 値の種類が多い階層は選択肢にしない
        ids = [f"data/{i:08x}-guid.bin" for i in range(150)]
        self.assertEqual(pats(ids)[0]["pattern"], r"data/[^/]+-guid\.bin")

    def test_fields_in_file_name_become_choices(self) -> None:
        # 依頼者の例: VM 名と「監査・調査」が、日時と区切りの間の項目。候補は 1 つにまとまり、項目ごとの選択肢の変数
        names = [f"{top}/custom-auditlog/2026/11/{d:02d}/{vm}_{kind}_202611{d:02d}.log"
                 for top in ("east", "west") for vm in ("VM1", "VM2", "VM3") for kind in ("監査", "調査") for d in (20, 21)]
        c = pats(names)
        self.assertEqual(len(c), 1)
        self.assertEqual(c[0]["pattern"], r"{{v1}}/custom-auditlog/{{dt=YYYY}}/{{dt=MM}}/{{dt=DD}}/{{v2}}_{{v3}}_{{dt=YYYYMMDD}}\.log")
        self.assertEqual(c[0]["variables"]["v2"]["value"]["options"], ["VM1", "VM2", "VM3"])
        self.assertEqual(c[0]["variables"]["v3"]["value"]["options"], ["監査", "調査"])
        # ハイフンを含む VM 名・一部が同じ VM 名は、名前の全体が選択肢（途中の違う部分だけにしない）
        names = [f"logs/{vm}_監査_20261121.log" for vm in ("vm-app-01", "vm-app-02", "vm-db-01")]
        c = pats(names)
        self.assertEqual(c[0]["pattern"], r"logs/{{v1}}_監査_{{dt=YYYYMMDD}}\.log")
        self.assertEqual(c[0]["variables"]["v1"]["value"]["options"], ["vm-app-01", "vm-app-02", "vm-db-01"])
        # 数字だけの項目で種類が多いもの（連番）は \d の形
        self.assertEqual(pats([f"seq/{i:06d}.log" for i in range(50)])[0]["pattern"], r"seq/\d{6}\.log")

    def test_choice_named_by_key_and_natural_order(self) -> None:
        names = [f"vm=web{n:02d}/2026/11/{d:02d}/app.log" for n in (1, 2, 10) for d in (1, 2)] + ["vm=db01/2026/11/03/app.log"]
        c = pats(names)
        self.assertEqual(len(c), 1)
        self.assertEqual(c[0]["pattern"], r"vm={{vm}}/{{dt=YYYY}}/{{dt=MM}}/{{dt=DD}}/app\.log")
        self.assertEqual(c[0]["variables"]["vm"]["value"]["options"], ["db01", "web01", "web02", "web10"])
        self.assertEqual((c[0]["first"], c[0]["last"]), ("2026-11-01T00:00:00", "2026-11-03T00:00:00"))

    def test_candidates_match_their_names(self) -> None:
        from datetime import datetime, timezone

        from finfet_abs.search import datetime_vars as dtv
        from finfet_abs.search.pattern import CompileContext
        ctx = CompileContext(now_utc=datetime(2026, 11, 22, tzinfo=timezone.utc), local_zone=dtv.FixedZone(9))
        sets = [
            [f"vm=web{n:02d}/2026/11/{d:02d}/app.log" for n in (1, 2, 10) for d in (1, 2)],
            [f"vm-logs/{vm}/2026/11/{d:02d}/app_202611{d:02d}{h:02d}.log" for vm in ("web01", "db01") for d in (20, 21) for h in (0, 9)],
            [f"logs/2026/11/{d:02d}/app_202610{d:02d}.log" for d in range(1, 5)],
            [f"{top}/custom-auditlog/2026/11/{d:02d}/{vm}_{kind}_202611{d:02d}.log"
             for top in ("east", "west") for vm in ("VM-1", "VM-2") for kind in ("監査", "調査") for d in (20, 21)],
            ["営業部/2025/10/報告書 #387 (確定版).pdf", "営業部/2025/11/報告書 #12 (確定版).pdf", "x/a b.c d.txt"],
            [f"logs/{h}_PT1H.json" for h in ("host-a", "host-b", "host-c")],
            [f"{app}/server{n}.txt" for app in ("web", "api") for n in range(1, 8)],
            [f"data/{i:08x}-guid.bin" for i in range(150)],
            [f"a/{i}.csv" for i in range(10)] + ["b/readme.md", "営業部/報告書 #1 (確定).pdf", "営業部/報告書 #2 (案).pdf"],
            [f"resourceId=/SUBSCRIPTIONS/0000/RESOURCEGROUPS/RG/PROVIDERS/MICROSOFT.COMPUTE/VIRTUALMACHINES/{vm}/y=2026/m=11/d=21/h={h:02d}/m=00/PT1H.json"
             for vm in ("VM-APP01", "VM-APP02", "VM-DB01") for h in range(3)],
        ]
        for names in sets:
            cands = pats(names)
            covered = 0
            for c in cands:
                defs = dict(c["variables"])
                for k, v in defs.items():
                    if v["type"] == "datetime":
                        defs[k] = {"type": "datetime", "value": {"mode": "any"}}
                cp = compile_path(c["pattern"], defs, ctx=ctx)
                hits = [n for n in names if cp.match(n) is not None]
                self.assertGreaterEqual(len(hits), c["count"], (c["pattern"], names[:2]))
                for ex in c["examples"]:
                    self.assertIsNotNone(cp.match(ex), (c["pattern"], ex))
                covered += c["count"]
            self.assertEqual(covered, len(names))

    def test_special_chars_escaped_and_valid(self) -> None:
        names = ["営業部/2025/10/報告書 #387 (確定版).pdf", "営業部/2025/11/報告書 #12 (確定版).pdf"]
        c = pats(names)
        p = c[0]["pattern"]
        self.assertIn(r"\(確定版\)\.pdf", p)
        self.assertEqual(c[0]["variables"]["v1"]["value"]["options"], ["#12", "#387"])  # 空白で区切った項目

    def test_groups_sorted_by_count(self) -> None:
        names = [f"a/{i}.csv" for i in range(10)] + ["b/readme.md"]
        c = pats(names)
        self.assertEqual([x["count"] for x in c], [10, 1])


class MergeTest(unittest.TestCase):
    """規則性が一部崩れたコンテナーで、候補が割れないこと（2026-11-30。Issue #86）。"""

    def names(self) -> list[str]:
        out = []
        for d in range(1, 29):
            ymd, c = f"2026/02/{d:02d}", f"202602{d:02d}"
            for app in ("web", "api"):
                out.append(f"logs/{app}/{ymd}/{app}_{c}.log")
            if d % 5 == 0:
                out.append(f"logs/web/{ymd}/web_{c}.log.gz")
            if d % 7 == 0:
                out.append(f"logs/api/{ymd}/api_{c}_retry.log")
            if d % 9 == 0:
                out.append(f"logs/api/{ymd}/api_{c}_2049.log")
            if d % 11 == 0:
                out.append(f"logs/web/{ymd}/web_{c}.csv")
        return out

    def test_merge_tail(self) -> None:
        names = self.names()
        cands = infer.infer((n, 1) for n in names)
        self.assertEqual(len(cands), 1, [c["pattern"] for c in cands])
        c = cands[0]
        self.assertEqual(c["count"], len(names))
        self.assertEqual((c["first"][:10], c["last"][:10]), ("2026-02-01", "2026-02-28"))
        tail = [v for v in c["variables"].values() if v.get("label") == "ファイル名の末尾"]
        self.assertEqual(len(tail), 1)
        self.assertIn(".log.gz", tail[0]["value"]["options"])
        cp = infer_compile(c)
        self.assertEqual(sum(1 for n in names if cp.match(n)), len(names))

    def test_year_after_date(self) -> None:
        """日時の後の、月が続かない 4 桁は年にしません。"""
        toks = infer.tokenize("api_20261130_2049.log")
        self.assertEqual([t.fmt for t in toks if t.kind == "date"], ["YYYYMMDD"])
        toks = infer.tokenize("logs/2026/report_2026-11.csv")
        self.assertIn("YYYY", [t.fmt for t in toks if t.kind == "date"])

    def test_sequence_not_merged(self) -> None:
        """連番の項目がある末尾は、選択肢にまとめません。"""
        names = [f"x/2026/11/30/app_20261130_{i:03d}.log" for i in range(60)] + ["x/2026/11/30/app_20261130.csv"]
        cands = infer.infer((n, 1) for n in names)
        self.assertEqual(len(cands), 2)
        self.assertIn(r"\d{3}", cands[0]["pattern"])


class RepeatedChoiceTest(unittest.TestCase):
    """繰り返し現れる値は、種類が多くても選択肢の変数にします（2026-11-30。検索で値を選べるように）。"""

    def test_repeated_values_become_choices(self) -> None:
        stores = [f"sales/{s:04d}/202611{d:02d}.csv" for d in range(1, 21) for s in range(1, 151)]
        hosts = [f"syslog/{r}-{n:02d}/2026/11/{d:02d}/messages.log" for d in range(1, 6) for r in ("web", "db", "app") for n in range(1, 41)]
        for names, n_opt in ((stores, 150), (hosts, 120)):
            c = infer.infer((n, 1) for n in names)[0]
            self.assertNotIn("[^/]", c["pattern"])
            self.assertNotIn(r"\d", c["pattern"])
            ch = [v for v in c["variables"].values() if v.get("type") == "choice"]
            self.assertEqual([len(v["value"]["options"]) for v in ch], [n_opt])
            cp = infer_compile(c)
            self.assertTrue(all(cp.match(n) for n in names))

    def test_unique_values_stay_regex(self) -> None:
        """名前ごとに違う値（連番・GUID）は、正規表現のままにします。"""
        import uuid
        seq = [f"backup/202611{d:02d}/db_{i:06d}.bak" for i, d in enumerate([x % 28 + 1 for x in range(200)])]
        c = infer.infer((n, 1) for n in seq)[0]
        self.assertIn(r"\d{6}", c["pattern"])
        guids = [f"exports/2026-11-{d:02d}/{uuid.UUID(int=(d * 7919 + k) * 104729)}.json" for d in range(1, 29) for k in range(9)]
        cands = infer.infer((n, 1) for n in guids)
        self.assertEqual(len(cands), 1)  # GUID の先頭の数字（12ab… など）を時と見なして、候補が割れない
        self.assertIn("[^/]+", cands[0]["pattern"])

    def test_year_month_folder(self) -> None:
        toks = infer.tokenize("docs/a/202601/report_20260105.pdf")
        self.assertEqual([t.fmt for t in toks if t.kind == "date"], ["YYYYMM", "YYYYMMDD"])
        # 日時の後の 6 桁（時分秒など）は、年月にしません
        toks = infer.tokenize("db_20260101_201201.bak")
        self.assertEqual([t.fmt for t in toks if t.kind == "date"], ["YYYYMMDD"])
        names = [f"docs/部署{k}/2026{m:02d}/報告_2026{m:02d}{d:02d}.pdf" for k in range(3) for m in (1, 2) for d in (1, 15)]
        c = infer.infer((n, 1) for n in names)[0]
        self.assertIn("{{dt=YYYYMM}}", c["pattern"])
        self.assertTrue(all(infer_compile(c).match(n) for n in names))


def infer_compile(c: dict):
    from datetime import datetime, timezone

    from finfet_abs.search.pattern import CompileContext
    vars_ = {k: (v if v.get("type") != "datetime" else {"type": "datetime", "value": {"mode": "any"}})
             for k, v in c["variables"].items()}
    return compile_path(c["pattern"], vars_, input_timezone="utc",
                        ctx=CompileContext(now_utc=datetime(2026, 11, 30, tzinfo=timezone.utc)))


class CollectTest(unittest.TestCase):
    def setUp(self) -> None:
        self.be = MemoryBackend()
        blobs = [BlobInfo(f"y=2026/m=11/d={d:02d}/h={h:02d}/PT1H.json", size=10) for d in range(1, 29) for h in range(24)]
        blobs += [BlobInfo("readme.txt", size=5)]
        self.be.add_blobs("stexample01", "c", blobs)
        self.t = ContainerRef(AccountRef("stexample01", "core.windows.net", AuthRef("account_key")), "c")

    def test_modes(self) -> None:
        allx, info = infer.collect(self.be, self.t, mode="all")
        self.assertEqual(len(allx), 28 * 24 + 1)
        first, info = infer.collect(self.be, self.t, mode="first", limit=50)
        self.assertEqual(len(first), 50)
        self.assertTrue(info["truncated"])
        # 1 ページ（5,000 件）に収まるコンテナーは、1 回の要求ですべて（大きさも分かる）
        sample, info = infer.collect(self.be, self.t, mode="sample", per_level=3)
        self.assertEqual(len(sample), 28 * 24 + 1)
        self.assertEqual(info["requests"], 1)
        self.assertTrue(info["complete"] and info["sizes_known"] and not info["truncated"])
        c = infer.infer(sample)
        self.assertEqual(c[0]["pattern"], r"y={{dt=YYYY}}/m={{dt=MM}}/d={{dt=DD}}/h={{dt=hh}}/PT1H\.json")

    def test_sample_large(self) -> None:
        # 1 ページに収まらない: 1 ページに含まれた階層はたどらず、残りの階層から見本を集める
        be = MemoryBackend()
        blobs = [BlobInfo(f"y=2026/m=11/d={d:02d}/h={h:02d}/m={m:02d}/PT05M.json", size=1)
                 for d in range(1, 22) for h in range(24) for m in range(0, 60, 5)]
        blobs += [BlobInfo(f"zz/{i:05d}.log", size=1) for i in range(6000)]
        be.add_blobs("stexample01", "big", blobs)
        t = ContainerRef(AccountRef("stexample01", "core.windows.net", AuthRef("account_key")), "big")
        sample, info = infer.collect(be, t, mode="sample", per_level=3)
        self.assertLess(info["requests"], 30)
        self.assertFalse(info["complete"])
        self.assertFalse(info["truncated"])
        pats = [c["pattern"] for c in infer.infer(sample)]
        self.assertIn(r"y={{dt=YYYY}}/m={{dt=MM}}/d={{dt=DD}}/h={{dt=hh}}/m={{dt=mm}}/PT05M\.json", pats)
        self.assertTrue(any(p.startswith("zz/") for p in pats), pats)
        self.assertEqual(len({n for n, _ in sample}), len(sample))  # 重複なし
        # 要求の上限
        _, info = infer.collect(be, t, mode="sample", per_level=3, max_requests=3)
        self.assertLessEqual(info["requests"], 3)
        self.assertTrue(info["truncated"] and not info["complete"])

    def test_cancel(self) -> None:
        import threading
        ev = threading.Event()
        ev.set()
        with self.assertRaises(infer.Cancelled):
            infer.collect(self.be, self.t, mode="sample", cancel=ev)


class NameCacheTest(unittest.TestCase):
    def test_reuse_and_expiry(self) -> None:
        now = [1000.0]
        c = infer.NameCache(ttl=3600, clock=lambda: now[0])
        tk = ("stexample01", "core.windows.net", "c", "account_key", None, None)
        items = [(f"a/{i:03d}.log", 1) for i in range(100)] + [(f"b/{i:03d}.log", 1) for i in range(50)]
        info = {"requests": 1, "truncated": False, "complete": True, "sizes_known": True}
        self.assertIsNone(c.get(tk, "all", "", 10000))
        c.put(tk, "all", "", 10000, items, info)
        self.assertEqual(len(c.get(tk, "all", "", 10000)[1]), 150)
        # 「すべて」から: より狭い prefix、先頭から N 件、見本
        self.assertEqual(len(c.get(tk, "all", "b/", 10000)[1]), 50)
        t, sub, inf = c.get(tk, "first", "a/", 10)
        self.assertEqual((len(sub), inf["truncated"], inf["complete"]), (10, True, False))
        self.assertTrue(c.get(tk, "sample", "", 10000)[2]["complete"])
        # 別の接続先には使わない
        self.assertIsNone(c.get(tk[:2] + ("other",) + tk[3:], "all", "", 10000))
        # 期限が過ぎたら使わない
        now[0] += 3601
        self.assertIsNone(c.get(tk, "all", "", 10000))
        # 取得し直し（clear_target）
        c.put(tk, "first", "", 10, items[:10], info)
        c.clear_target(tk)
        self.assertIsNone(c.get(tk, "first", "", 10))


class InferApiTest(unittest.TestCase):
    def test_api(self) -> None:
        import tempfile
        import time
        from pathlib import Path

        from finfet_abs.services import setup_services

        from .helpers import Client, make_app, quiet_logs
        quiet_logs()
        tmp = Path(tempfile.mkdtemp())
        app = make_app(tmp, demo=True)
        app.settings.update({"demo.blob_count": 1000})
        setup_services(app)
        try:
            done: list[dict] = []
            app.events.subscribe(lambda ev: done.append(ev["data"]) if ev["type"] == "task.done" else None)
            c = Client(app.build_wsgi())
            c.login(app.security)
            body = {"target": {"storage_account": "stexample01", "container": "backup", "auth_kind": "account_key"},
                    "mode": "first", "limit": 500}
            def run(b):
                r = c.post("/api/v1/pattern/infer", b)
                self.assertEqual(r.status, 202)
                tid = r.json()["task_id"]
                end = time.time() + 15
                while time.time() < end and not any(d["id"] == tid for d in done):
                    time.sleep(0.05)
                res = next(d for d in done if d["id"] == tid)
                self.assertTrue(res["ok"], res)
                return res["result"]
            res = run(body)
            self.assertGreater(res["names"], 0)
            self.assertTrue(res["candidates"])
            self.assertFalse(res["from_cache"])
            # 2 回目は保持した名前を使う（要求 0 回）。refresh で取得し直す
            again = run(body)
            self.assertTrue(again["from_cache"])
            self.assertEqual(again["requests"], 0)
            self.assertEqual(again["fetched_at"], res["fetched_at"])
            fresh = run({**body, "refresh": True})
            self.assertFalse(fresh["from_cache"])
            self.assertGreater(fresh["requests"], 0)
            self.assertEqual(c.post("/api/v1/pattern/infer", {**body, "mode": "bad"}).status, 400)
        finally:
            app.stop()



class AzureNamesTest(unittest.TestCase):
    """診断ログのリソース ID の部分の変数の名前（v1.8.2。依頼 2026-11-29（3））。"""

    def test_resource_id_parts(self) -> None:
        names = []
        for sub in ("00000000-0000-0000-0000-000000000001", "00000000-0000-0000-0000-000000000002"):
            for rg in ("RG-WEB", "RG-DB"):
                for res in ("stweb01", "stdb01"):
                    names.append((f"resourceId=/SUBSCRIPTIONS/{sub}/RESOURCEGROUPS/{rg}/PROVIDERS/MICROSOFT.STORAGE/"
                                  f"STORAGEACCOUNTS/{res}/BLOBSERVICES/DEFAULT/y=2026/m=11/d=01/h=00/m=00/PT1H.json", 1))
        c = infer.infer(names)[0]
        self.assertIn("/SUBSCRIPTIONS/{{sub}}/RESOURCEGROUPS/{{rg}}/", c["pattern"])
        self.assertIn("/STORAGEACCOUNTS/{{resource}}/", c["pattern"])
        v = c["variables"]
        self.assertEqual((v["sub"]["label"], v["rg"]["label"], v["resource"]["label"]), ("サブスクリプション ID", "リソースグループ", "リソース名"))
        self.assertEqual(v["rg"]["value"]["options"], ["RG-DB", "RG-WEB"])

    def test_other_paths_keep_names(self) -> None:
        names = [(f"vm-logs/{vm}/app.log", 1) for vm in ("web01", "web02", "db01")]
        c = infer.infer(names)[0]
        self.assertEqual(list(c["variables"]), ["v1"])

class QuickScanTest(unittest.TestCase):
    """クイックスキャン（v1.8.0 で作り直し。依頼 2026-11-29 の 5）。"""

    def setUp(self) -> None:
        from datetime import date, timedelta
        self.be = MemoryBackend()
        blobs = []
        d0 = date(2026, 9, 1)
        for i in range(40):
            for k in range(60):
                d = d0 + timedelta(days=k)
                for h in range(0, 24, 6):
                    blobs.append(BlobInfo(f"vm-logs/vm{i:02d}/{d:%Y/%m/%d}/app_{d:%Y%m%d}{h:02d}.log", size=1))
        for sub in ("s1", "s2"):
            for k in range(30):
                d = d0 + timedelta(days=k)
                blobs.append(BlobInfo(f"resourceId=/SUBSCRIPTIONS/{sub}/y={d:%Y}/m={d:%m}/d={d:%d}/PT1H.json", size=1))
        self.n = len(blobs)
        self.be.add_blobs("stexample01", "big", blobs)
        self.t = ContainerRef(AccountRef("stexample01", "core.windows.net", AuthRef("account_key")), "big")

    def test_few_requests_and_full_range(self) -> None:
        # page_size を小さくして、最初の 1 ページに収まらない大きいコンテナーを模します
        items, info = infer.collect(self.be, self.t, mode="sample", page_size=50, per_level=3)
        self.assertLess(info["requests"], 60, info)
        self.assertFalse(info["complete"])
        self.assertFalse(info["truncated"])
        self.assertLess(len(items), self.n // 20)
        cands = {c["pattern"]: c for c in infer.infer(items)}
        vm = next(c for p, c in cands.items() if p.startswith("vm-logs/"))
        # VM の名前は、たどらなかったものも選択肢になります
        choice = next(v for v in vm["variables"].values() if v["type"] == "choice")
        self.assertEqual(choice["value"]["options"], [f"vm{i:02d}" for i in range(40)])
        # 日時の範囲は、最初と最後をたどって分かります
        self.assertTrue(vm["first"].startswith("2026-09-01"), vm["first"])
        self.assertTrue(vm["last"].startswith("2026-10-30"), vm["last"])
        self.assertIn("{{dt=", vm["pattern"])
        rid = next(c for p, c in cands.items() if p.startswith("resourceId="))
        self.assertTrue(rid["first"].startswith("2026-09-01") and rid["last"].startswith("2026-09-30"), rid)

    def test_time_limit(self) -> None:
        _, info = infer.collect(self.be, self.t, mode="sample", page_size=50, time_limit=0)
        self.assertTrue(info["truncated"])
        self.assertLessEqual(info["requests"], 1)

    def test_progress_has_level(self) -> None:
        seen = []
        infer.collect(self.be, self.t, mode="sample", page_size=50, per_level=3,
                      progress=lambda n, r, level=None: seen.append(level))
        self.assertGreaterEqual(max(x for x in seen if x), 5)

    def test_date_ish(self) -> None:
        self.assertTrue(infer._date_ish(["2025", "2026"]))
        self.assertTrue(infer._date_ish(["y=2025", "y=2026"]))
        self.assertTrue(infer._date_ish(["01", "02", "31"]))
        self.assertTrue(infer._date_ish(["20261128", "20261129"]))
        self.assertTrue(infer._date_ish(["2026-11-28", "2026-11-29"]))
        self.assertFalse(infer._date_ish(["vm01", "vm02"]))
        self.assertFalse(infer._date_ish(["001", "120"]))
        self.assertFalse(infer._date_ish(["70", "99"]))
        self.assertFalse(infer._date_ish(["2026"]))
        self.assertFalse(infer._date_ish(["12345678", "87654321"]))

if __name__ == "__main__":
    unittest.main()
