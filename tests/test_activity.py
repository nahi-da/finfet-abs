"""実行中の処理（上部のバー。2026-12-02）。

- 検索・ダウンロード（実行中のジョブ）・完了の確認を、サーバーの今の状態からまとめること
- イベント activity は、発行する時点の状態を出すこと（まとめた後に変わった状態も反映する）
- 検索が終わったと伝えるとき（search.done）には、実行中の一覧から外れていること
"""

from __future__ import annotations

import json
import threading
import time
import unittest

from finfet_abs.activity import ActivityTracker
from finfet_abs.core.events import EventBus
from finfet_abs.services import setup_services

from .helpers import Client, TempDirMixin, make_app, quiet_logs


class FakeSpeed:
    def rate(self) -> float:
        return 2048.0


class FakeEngine:
    def __init__(self) -> None:
        self.speed = FakeSpeed()
        self.checking = None

    def check_overview(self):
        return self.checking


class FakeRun:
    def __init__(self, sid: str, cond: dict, matched: int, listed: list[int]) -> None:
        self.id = sid
        self.cond = cond
        self.lock = threading.Lock()
        self.matched = matched
        self.targets = {i: {"listed": n} for i, n in enumerate(listed)}


class FakeSearch:
    def __init__(self) -> None:
        self.runs: list[FakeRun] = []

    def running_runs(self):
        return list(self.runs)


def add_job(db, jid: str, status: str, order: float, counts: dict | None) -> None:
    db.execute("INSERT INTO jobs(id, name, source, status, queue_order, options_json, counts_json) VALUES(?,?,?,?,?,?,?)",
               (jid, f"ジョブ {jid}", "search", status, order, "{}", json.dumps(counts) if counts else None))


class TrackerTest(TempDirMixin):
    def setUp(self) -> None:
        super().setUp()
        quiet_logs()
        self.app = make_app(self.tmp)
        self.events = EventBus()
        self.engine = FakeEngine()
        self.search = FakeSearch()
        self.tracker = ActivityTracker(db=self.app.db, events=self.events, search=self.search, job_engine=self.engine)

    def tearDown(self) -> None:
        self.app.stop()
        super().tearDown()

    def test_nothing_running(self) -> None:
        add_job(self.app.db, "j0", "completed", 1, None)
        self.assertIsNone(self.tracker.overview())

    def test_overview(self) -> None:
        counts = {"by_status": {"completed": [3, 300], "skipped": [1, 0], "downloading": [2, 200], "pending": [4, 400]},
                  "total": 10, "bytes": 900, "bytes_downloaded": 350}
        add_job(self.app.db, "j2", "running", 2, None)
        add_job(self.app.db, "j1", "running", 1, counts)
        add_job(self.app.db, "j3", "waiting_rehydrate", 3, counts)
        self.search.runs.append(FakeRun("s1", {"targets": [{"storage_account": "stexample01", "container": "logs"},
                                                            {"storage_account": "stexample02", "container": "logs"}]}, 5, [40, 60]))
        self.engine.checking = {"jobs": 1, "waiting": 0, "done": 2, "total": 7, "reason": "manual"}
        o = self.tracker.overview()
        self.assertEqual([d["id"] for d in o["downloads"]], ["j1", "j2"])  # キューの順
        self.assertEqual(o["downloads"][0], {"id": "j1", "name": "ジョブ j1", "url": "/jobs/j1", "done": 4, "total": 10,
                                             "bytes_done": 350, "bytes_total": 900})
        self.assertEqual(o["downloads"][1]["total"], 0)  # 件数がまだない
        self.assertEqual(o["speed"], 2048.0)
        self.assertEqual(o["searches"], [{"id": "s1", "name": "stexample01/logs ほか1件", "url": "/searches/s1",
                                          "matched": 5, "listed": 100}])
        self.assertEqual(o["checking"], self.engine.checking)

    def test_only_checking(self) -> None:
        self.engine.checking = {"jobs": 0, "waiting": 1, "done": 0, "total": 0, "reason": None}
        o = self.tracker.overview()
        self.assertEqual((o["downloads"], o["searches"], o["speed"]), ([], [], 0.0))

    def test_event_has_state_at_publish(self) -> None:
        seen = []
        self.events.subscribe(lambda ev: seen.append(ev["data"]) if ev["type"] == "activity" else None)
        self.events.publish("job.changed", {"id": "j1"})
        self.events.publish("settings.changed", {})  # 関係のないイベントでは、まとめ直しません
        add_job(self.app.db, "j1", "running", 1, None)  # まとめ直しを受け付けた後に変わった状態
        self.events.flush()
        self.assertEqual(len(seen), 1)
        self.assertEqual([d["id"] for d in seen[0]["activity"]["downloads"]], ["j1"])
        self.events.flush()
        self.assertEqual(len(seen), 1)  # 自分のイベント（activity）では、まとめ直しません

    def test_coalesced_callable_error(self) -> None:
        seen = []
        self.events.subscribe(lambda ev: seen.append(ev["type"]))

        def bad():
            raise RuntimeError("x")
        self.events.publish_coalesced("a", "k", bad)
        self.events.publish_coalesced("b", "k", {"ok": 1})
        self.events.flush()
        self.assertEqual(seen, ["b"])


class ActivityApiTest(TempDirMixin):
    def setUp(self) -> None:
        super().setUp()
        quiet_logs()
        self.app = make_app(self.tmp, demo=True)
        setup_services(self.app)
        self.c = Client(self.app.build_wsgi())
        self.c.login(self.app.security)

    def tearDown(self) -> None:
        self.app.stop()
        super().tearDown()

    def test_api_and_search_lifecycle(self) -> None:
        self.assertEqual(self.c.get("/api/v1/activity").json(), {"activity": None})
        self.assertIsNone(self.c.get("/api/v1/session").json()["activity"])
        search = self.app.services["search"]
        at_done = []
        self.app.events.subscribe(lambda ev: at_done.append(search.running(ev["data"]["id"]))
                                  if ev["type"] == "search.done" else None)
        activity = []
        self.app.events.subscribe(lambda ev: activity.append(ev["data"]["activity"]) if ev["type"] == "activity" else None)
        cond = {"targets": [{"storage_account": "stexample01", "endpoint_suffix": "core.windows.net",
                             "container": "applogs", "auth_kind": "account_key"}],
                "path_pattern": ".*", "variables": {}, "input_timezone": "utc"}
        sid = self.c.post("/api/v1/searches", {"condition": cond}).json()["search_id"]
        end = time.time() + 30
        while time.time() < end and not at_done:
            time.sleep(0.05)
        self.assertEqual(at_done, [False])  # 終わったと伝えるときには、実行中の一覧から外れています
        self.app.events.flush()
        self.assertTrue(any(a and any(s["id"] == sid for s in a["searches"]) for a in activity), activity[:3])
        self.assertIsNone(activity[-1])  # 最後は「実行中の処理なし」
        self.assertEqual(self.c.get("/api/v1/activity").json(), {"activity": None})


if __name__ == "__main__":
    unittest.main()
