"""起動時の確認の始め方と、確認中の状態の表示（2026-12-02）。

- 起動の途中（画面の API を組み立てる前）に出たお知らせも残ること（時間で待たずに、順番で決める）
- 起動時の確認は、start_startup_check を呼んだときに始まること（エンジンの開始だけでは始まらない）
- 確認中の全体の状態（上部のバー）を、セッションの API・専用の API・イベントで返すこと
"""

from __future__ import annotations

import time

from finfet_abs.services import setup_services

from .helpers import Client, TempDirMixin, make_app, quiet_logs


class StartupCheckOrderTest(TempDirMixin):
    def setUp(self) -> None:
        super().setUp()
        quiet_logs()
        self.app = make_app(self.tmp, demo=True)

    def tearDown(self) -> None:
        self.app.stop()
        super().tearDown()

    def test_notice_before_routes_is_kept(self) -> None:
        # 画面の API を組み立てる前に出たお知らせ（以前は残らなかった）
        self.app.events.publish("notify", {"level": "info", "text": "起動の途中のお知らせ"})
        setup_services(self.app)
        c = Client(self.app.build_wsgi())
        c.login(self.app.security)
        s = c.get("/api/v1/session").json()
        self.assertIn("起動の途中のお知らせ", [n["text"] for n in s["notices"]])
        self.assertIsNone(s["rehydrate_checking"])
        r = c.post("/api/v1/notices/read", {"seq": s["notices"][0]["seq"]}).json()
        self.assertEqual(c.get("/api/v1/session").json()["notices_read_seq"], r["read_seq"])

    def test_startup_check_starts_only_when_asked(self) -> None:
        setup_services(self.app)
        engine = self.app.services["job_engine"]
        seen = []
        self.app.events.subscribe(lambda ev: seen.append(ev) if ev["type"] == "rehydrate.checking" else None)
        time.sleep(0.3)
        self.assertEqual(engine._check_requests, {})  # エンジンの開始だけでは、起動時の確認を受け付けません
        self.assertTrue(engine.start_startup_check())
        end = time.time() + 5
        while time.time() < end and engine._check_requests:
            time.sleep(0.05)
        self.assertEqual(engine._check_requests, {})  # すぐに取り出されます（時間で待ちません）

    def test_overview_api(self) -> None:
        setup_services(self.app)
        engine = self.app.services["job_engine"]
        c = Client(self.app.build_wsgi())
        c.login(self.app.security)
        self.assertEqual(c.get("/api/v1/jobs/checking").json(), {"checking": None})
        with engine._check_lock:
            engine._checks["j1"] = {"state": "running", "done": 3, "total": 10, "reason": "startup", "started_at": None}
            engine._checks["j2"] = {"state": "running", "done": 1, "total": 5, "reason": "startup", "started_at": None}
            engine._checks["j3"] = {"state": "waiting", "done": 0, "total": 7, "reason": "manual", "started_at": None}
        expected = {"jobs": 2, "waiting": 1, "done": 4, "total": 15, "reason": "startup"}
        self.assertEqual(c.get("/api/v1/jobs/checking").json()["checking"], expected)
        self.assertEqual(c.get("/api/v1/session").json()["rehydrate_checking"], expected)
        with engine._check_lock:
            engine._checks.clear()


if __name__ == "__main__":
    import unittest
    unittest.main()
