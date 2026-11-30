"""リハイドレートした Blob を Archive 層に戻す（2026-11-30）。"""

from __future__ import annotations

import unittest
from dataclasses import replace
from datetime import timedelta

from finfet_abs.jobs import rearchive

from .test_jobs import JobTestBase, blob


class RearchiveTest(JobTestBase):
    def setUp(self) -> None:
        super().setUp()
        self.add("logs", [blob(f"arc/{i}.log", tier="Archive") for i in (1, 2, 3)] + [blob("hot/4.log")])
        # 同じ Blob を、2 つのジョブでリハイドレートします（数件ずつのジョブに分けて実行した場合）
        self.jobs = [self.create(self.make_search(), method="rehydrate_only") for _ in range(2)]
        self.run_until(lambda: all(self.status(j) == "waiting_rehydrate" for j in self.jobs))
        for i in (1, 2, 3):
            self.be.complete_rehydration("stexample01", "logs", f"arc/{i}.log", when=self.clock.now())
        self.clock.advance(61 * 60)
        self.engine.poll()
        try:
            self.run_until(lambda: all(self.status(j) == "waiting_download" for j in self.jobs), timeout=5)
        except AssertionError:
            raise AssertionError([(self.status(j), [(r["blob_name"], r["status"], r["next_check_at"]) for r in self.items(j)]) for j in self.jobs]) from None

    def by_name(self) -> dict:
        return self.be.data[("stexample01", "core.windows.net")]["logs"][1]

    def test_preview_and_run(self) -> None:
        self.assertEqual(rearchive.counts_by_job(self.db), {j: 3 for j in self.jobs})
        self.assertEqual(self.svc.get(self.jobs[0])["rearchivable"], 3)
        p = rearchive.preview(self.db, self.jobs)
        self.assertEqual((p["blobs"], p["items"], p["jobs"]), (3, 6, 2))  # 同じ Blob は 1 件と数えます
        self.assertEqual(p["by_tier"], {"Hot": 3})
        # arc/2 は取得の後に書き換えられ、arc/3 はほかの方法で Archive に戻されています
        b = self.by_name()
        b["arc/2.log"] = replace(b["arc/2.log"], last_modified=b["arc/2.log"].last_modified + timedelta(hours=1))
        b["arc/3.log"] = replace(b["arc/3.log"], tier="Archive")
        steps = []
        before = len(self.be.requests)
        res = rearchive.run(self.engine, self.jobs, progress=lambda d, t: steps.append((d, t)))
        self.assertEqual((res["total"], res["done"], res["already"], res["skipped_count"], res["error_count"]), (3, 1, 1, 1, 0))
        self.assertIn("書き換え", res["skipped"][0]["reason"])
        self.assertEqual(steps[-1], (3, 3))
        self.assertEqual(self.by_name()["arc/1.log"].tier, "Archive")
        self.assertEqual(self.by_name()["arc/2.log"].tier, "Hot")
        tier_calls = [r for r in self.be.requests[before:] if r[0] == "tier"]
        self.assertEqual(tier_calls, [("tier", "logs", "arc/1.log")], "2 つのジョブにある同じ Blob は、1 回だけ操作します")
        # 戻した Blob は、両方のジョブの記録に残り、再び対象になりません
        self.assertEqual(rearchive.counts_by_job(self.db), {j: 1 for j in self.jobs})
        for j in self.jobs:
            its = {r["blob_name"]: r for r in self.items(j)}
            self.assertIsNotNone(its["arc/1.log"]["rearchived_at"])
            self.assertEqual(its["arc/1.log"]["tier"], "Archive")
            self.assertIsNone(its["arc/2.log"]["rearchived_at"])
            self.assertIn("書き換え", its["arc/2.log"]["rearchive_note"])
            self.assertIsNone(its["hot/4.log"]["rearchived_at"])

    def test_active_item_excluded(self) -> None:
        """どれかのジョブで処理中（ダウンロード待ちなど）の Blob は、対象にしません。"""
        jid = self.create(self.make_search(), method="download_only", start=False)
        self.assertEqual(rearchive.preview(self.db, self.jobs)["blobs"], 0)
        self.svc.cancel([jid])
        self.assertEqual(rearchive.preview(self.db, self.jobs)["blobs"], 3)

    def test_not_found_and_error(self) -> None:
        del self.by_name()["arc/1.log"]
        res = rearchive.run(self.engine, self.jobs[:1])
        self.assertEqual(res["done"], 2)
        self.assertEqual(res["skipped"][0]["reason"], "Blob が見つかりません")


if __name__ == "__main__":
    unittest.main()
