"""一覧の保存（2026-11-30。依頼者の要望 R5）: 期間が終わった範囲の一覧の保存と、次からの検索での利用。"""

from __future__ import annotations

import unittest
from datetime import datetime, timezone

from finfet_abs.azure.backend import BlobInfo
from finfet_abs.search.liststore import Cutter, ListStore
from finfet_abs.search.pattern import CompileContext

from .test_search import SearchTestBase, target

FETCHED = datetime(2026, 11, 30, 12, 0, tzinfo=timezone.utc)
DT_ANY = {"dt": {"type": "datetime", "value": {"mode": "any"}}}


def b(name: str, size: int = 1) -> BlobInfo:
    return BlobInfo(name, size=size, tier="Hot")


def cutter(pattern: str, margin: float = 48) -> Cutter:
    c = Cutter.build(pattern, DT_ANY, ignore_case=False, input_timezone="utc",
                     ctx=CompileContext(now_utc=FETCHED), fixed=None, margin_hours=margin)
    assert c is not None
    return c


class CutterTest(unittest.TestCase):
    def test_cuts_and_plan(self) -> None:
        c = cutter("y={{dt=YYYY}}/m={{dt=MM}}/d={{dt=DD}}/x\\.json")
        self.assertEqual([n for n, _ in c.cuts("y=2026/m=11/d=05/x.json")], [6, 11, 16])
        # 月の全体の期間が終わっている範囲は、そのまま 1 つの範囲にします
        self.assertEqual(c.plan("y=2026/m=10/", [b("y=2026/m=10/d=05/x.json")], FETCHED), ["y=2026/m=10/"])
        # 終わっていない月は、期間が終わった日だけ（余裕 48 時間・タイムゾーン 14 時間）
        items = [b(f"y=2026/m=11/d={d:02d}/x.json") for d in (5, 26, 27, 28, 30)]
        self.assertEqual(c.plan("y=2026/m=11/", items, FETCHED), ["y=2026/m=11/d=05", "y=2026/m=11/d=26"])
        # 余裕を 0 にすると、14 時間の見込みだけ
        self.assertIn("y=2026/m=11/d=28", cutter("y={{dt=YYYY}}/m={{dt=MM}}/d={{dt=DD}}/x\\.json", 0)
                      .plan("y=2026/m=11/", items, FETCHED))
        # パスパターンに一致しない名前は、範囲を決めません
        self.assertEqual(c.plan("", [b("other/readme.txt")], FETCHED), [])

    def test_unpadded_and_compact(self) -> None:
        c = cutter("{{dt=YYYY}}/{{dt=M}}/{{dt=D}}/x")
        # ゼロ埋めのない月・日は、後ろの区切りまで含めます（2026/1 が 2026/10 を含まないように）
        self.assertEqual([n for n, _ in c.cuts("2026/1/5/x")], [4, 7, 9])
        c = cutter("sales/{{s}}/{{dt=YYYYMMDD}}\\.csv".replace("{{s}}", "[^/]+"))
        self.assertEqual(c.plan("sales/", [b("sales/0001/20261105.csv"), b("sales/0002/20261129.csv")], FETCHED),
                         ["sales/0001/20261105"])

    def test_no_datetime(self) -> None:
        self.assertIsNone(Cutter.build("logs/.*\\.log", {}, ignore_case=False, input_timezone="utc",
                                       ctx=CompileContext(now_utc=FETCHED), fixed=None, margin_hours=48))


class ListStoreTest(unittest.TestCase):
    def test_save_lookup_replace(self) -> None:
        st = ListStore(None)
        self.addCleanup(st.close)
        k = ("stexample01", "core.windows.net", "c", "entra_user", "", False)
        st.save(k, "a/2026/11/05", [b("a/2026/11/05/x"), b("a/2026/11/05/y")], FETCHED.timestamp())
        items, at = st.lookup(k, "a/2026/11/05/x")
        self.assertEqual([i.name for i in items], ["a/2026/11/05/x"])
        self.assertEqual(at, FETCHED.timestamp())
        self.assertEqual(items[0].tier, "Hot")
        self.assertIsNone(st.lookup(k, "a/2026/11/"))  # 広い範囲は、保存した範囲に含まれない
        # 広い範囲を保存すると、含まれる狭い範囲は置き換えます
        st.save(k, "a/2026/11", [b("a/2026/11/05/x"), b("a/2026/11/06/x")], FETCHED.timestamp())
        self.assertEqual(st.summary()["targets"][0]["ranges"], 1)
        self.assertEqual(st.invalidate("stexample01", "core.windows.net", "c", "a/2026/11/06/x"), 1)
        self.assertIsNone(st.find(k, "a/2026/11/05"))
        st.save(k, "b/1", [b("b/1/x")], FETCHED.timestamp())
        self.assertEqual(st.clear("stexample01", "core.windows.net", "c"), 1)
        self.assertEqual(st.summary()["targets"], [])

    def test_trim(self) -> None:
        st = ListStore(None)
        self.addCleanup(st.close)
        k = ("s", "core.windows.net", "c")
        for i in range(5):
            st.save(k, f"p{i}/", [b(f"p{i}/{j:05d}-{i}") for j in range(2000)], FETCHED.timestamp(), max_bytes=10_000)
        self.assertLessEqual(st.summary()["bytes"], 10_000 + 20_000)
        self.assertIsNotNone(st.find(k, "p4/"))  # 新しい範囲は残ります


def blobs_by_day() -> list[BlobInfo]:
    out = []
    for m, days in ((10, 31), (11, 20)):
        for d in range(1, days + 1):
            out += [b(f"y=2026/m={m:02d}/d={d:02d}/h{h}.json") for h in range(3)]
    return out


def dcond(start: str, end: str) -> dict:
    return {"targets": [target("c9")], "path_pattern": "y={{dt=YYYY}}/m={{dt=MM}}/d={{dt=DD}}/h\\d\\.json",
            "variables": {"dt": {"type": "datetime", "value": {"mode": "period", "start": start, "end": end}}},
            "input_timezone": "utc"}


class SearchStoreTest(SearchTestBase):
    """検索での利用（いまの時刻は 2026-11-20 12:00 UTC）。"""

    def setUp(self) -> None:
        super().setUp()
        self.be.add_blobs("stexample01", "c9", blobs_by_day())
        self.svc.store = ListStore(self.tmp / "listings.db")

    def tearDown(self) -> None:
        super().tearDown()
        self.svc.store.close()

    def lists(self) -> int:
        return len([r for r in self.be.requests if r[0] == "list"])

    def forget_memory(self) -> None:
        self.svc.listing.clear(("stexample01",))

    def targets(self, sid: str) -> list[dict]:
        import json
        return [json.loads(r["listing_json"] or "{}") for r in
                self.db.query("SELECT listing_json FROM search_targets WHERE search_id=? ORDER BY target_no", (sid,))]

    def test_save_and_reuse(self) -> None:
        self.settings.update({"listing.store": "save"})
        sid = self.svc.start(dcond("2026-10-01", "2026-11-20"))
        r1 = self.wait_done(sid)
        self.assertEqual(r1["matched_count"], (31 + 20) * 3)
        self.assertGreater(self.targets(sid)[0]["saved"], 0)
        self.forget_memory()
        n = self.lists()
        sid2 = self.svc.start(dcond("2026-10-01", "2026-11-20"))
        r2 = self.wait_done(sid2)
        self.assertEqual(r2["matched_count"], r1["matched_count"])
        # 10 月は保存した一覧を使い、要求は認証の確認と 11 月の取得だけ
        self.assertEqual(self.lists() - n, 2)
        info = self.targets(sid2)[0]
        self.assertTrue(info["stored_at"])
        self.assertGreaterEqual(info["stored_ranges"], 1)
        # 期間が終わった日だけの検索は、認証の確認の 1 回だけ
        self.forget_memory()
        n = self.lists()
        r3 = self.wait_done(self.svc.start(dcond("2026-11-02", "2026-11-10")))
        self.assertEqual(r3["matched_count"], 9 * 3)
        self.assertEqual(self.lists() - n, 1)
        # [最新の情報で検索し直す] は、保存した一覧を使いません
        self.forget_memory()
        sid4 = self.svc.start(dcond("2026-11-02", "2026-11-10"), refresh=True)
        self.assertEqual(self.wait_done(sid4)["matched_count"], 9 * 3)
        self.assertNotIn("stored_at", self.targets(sid4)[0])

    def test_empty_days_saved(self) -> None:
        """Blob が 1 件もない日も、期間が終わっていれば 0 件として保存し、次からは取得しません。"""
        self.settings.update({"listing.store": "save"})
        self.be.add_blobs("stexample01", "c8", [b(f"y=2026/m=10/d={d:02d}/h0.json") for d in range(10, 21) if d not in (13, 14)])
        c = dcond("2026-10-10", "2026-10-20")
        c["targets"] = [target("c8")]
        # 1 日ずつの prefix で取得します（まとめて取得しない）
        self.settings.update({"search.merge_trial_pages": 1, "search.page_size": 1})
        sid = self.svc.start(c)
        self.assertEqual(self.wait_done(sid)["matched_count"], 9)
        self.forget_memory()
        n = self.lists()
        sid2 = self.svc.start(c)
        self.assertEqual(self.wait_done(sid2)["matched_count"], 9)
        self.assertEqual(self.lists() - n, 1)

    def test_ask_then_save(self) -> None:
        sid = self.svc.start(dcond("2026-10-01", "2026-10-31"))
        self.wait_done(sid)
        info = self.targets(sid)[0]
        self.assertEqual(info["savable"], 31 * 3)
        self.assertEqual(self.svc.store.summary()["targets"], [])  # 確かめるまでは保存しません
        r = self.svc.store_decide(sid, True)
        self.assertEqual(r["saved"], 31 * 3)
        self.assertEqual(self.settings.get("listing.store"), "save")
        self.forget_memory()
        n = self.lists()
        self.wait_done(self.svc.start(dcond("2026-10-01", "2026-10-31")))
        self.assertEqual(self.lists() - n, 1)

    def test_off(self) -> None:
        self.settings.update({"listing.store": "off"})
        sid = self.svc.start(dcond("2026-10-01", "2026-10-31"))
        self.wait_done(sid)
        self.assertEqual(self.targets(sid)[0], {})
        self.assertFalse((self.tmp / "listings.db").exists())


class PartialReuseTest(unittest.TestCase):
    def test_remaining_prefixes_only(self) -> None:
        """一部の prefix だけ保持していれば、残りだけを取得し、同じ Blob を 2 回渡しません。"""
        from finfet_abs.azure.backend import AccountRef, AuthRef, ContainerRef
        from finfet_abs.demo.memory import MemoryBackend
        from finfet_abs.search.listing import ListingCache, list_target
        be = MemoryBackend()
        be.add_blobs("stexample01", "c", [b(f"{p}/{i}") for p in "abc" for i in range(3)])
        t = ContainerRef(AccountRef("stexample01", "core.windows.net", AuthRef("account_key")), "c")
        cache = ListingCache()
        cache.put(t.key, "b/", [b(f"b/{i}") for i in range(3)])
        got: list[str] = []
        list_target(be, t, ["a/", "b/", "c/"], on_items=lambda items: got.extend(x.name for x in items), cache=cache)
        self.assertEqual(sorted(got), sorted(f"{p}/{i}" for p in "abc" for i in range(3)))


if __name__ == "__main__":
    unittest.main()
