"""実行中の処理（上部のバーの表示。2026-12-02）。

検索・ダウンロード（実行中のジョブ）・リハイドレートの完了の確認の進み具合を、1 つにまとめて返します。
画面は、開いた時点の状態をセッションの API（`activity`）か `GET /api/v1/activity` で読み、その後はイベント `activity` で更新します。
届いたイベント（出来事）だけに頼らず、サーバーの今の状態から作るため、画面を開いたのが処理の前でも後でも同じに出ます。
"""

from __future__ import annotations

import json
import logging

from .history.condition import targets_summary

log = logging.getLogger(__name__)

#: この種類のイベントが出たら、実行中の処理をまとめ直します
TRIGGERS = frozenset({"search.progress", "search.done", "job.progress", "job.changed", "jobs.deleted", "rehydrate.checking"})


class ActivityTracker:
    def __init__(self, *, db, events, search=None, job_engine=None) -> None:
        self.db = db
        self.events = events
        self.search = search
        self.job_engine = job_engine
        events.subscribe(self._on_event)

    def _on_event(self, ev: dict) -> None:
        if ev["type"] in TRIGGERS:
            # まとめ直すのは発行の直前（最大 0.5 秒後）。その時点の状態を出します
            self.events.publish_coalesced("activity", "all", self._event_data)

    def _event_data(self) -> dict:
        return {"activity": self.overview()}

    def overview(self) -> dict | None:
        """実行中の処理。なければ None。

        downloads: 実行中のジョブ（id・name・url・done・total・bytes_done・bytes_total）。speed は全体の速度（バイト/秒）。
        searches: 実行中の検索（id・name・url・matched・listed）。checking: 完了の確認（JobEngine.check_overview）。"""
        try:
            downloads = self._downloads()
            searches = self._searches()
            checking = self.job_engine.check_overview() if self.job_engine is not None else None
        except Exception:  # noqa: BLE001
            log.exception("実行中の処理をまとめられませんでした")
            return None
        if not downloads and not searches and not checking:
            return None
        speed = self.job_engine.speed.rate() if (downloads and self.job_engine is not None) else 0.0
        return {"downloads": downloads, "speed": speed, "searches": searches, "checking": checking}

    def _downloads(self) -> list[dict]:
        out = []
        for r in self.db.query("SELECT id, name, counts_json FROM jobs WHERE status='running' ORDER BY queue_order"):
            c = json.loads(r["counts_json"]) if r["counts_json"] else {}
            by = c.get("by_status") or {}
            n = lambda k: (by.get(k) or [0])[0]  # noqa: E731
            out.append({"id": r["id"], "name": r["name"], "url": f"/jobs/{r['id']}",
                        "done": n("completed") + n("skipped"), "total": c.get("total") or 0,
                        "bytes_done": c.get("bytes_downloaded") or 0, "bytes_total": c.get("bytes") or 0})
        return out

    def _searches(self) -> list[dict]:
        if self.search is None:
            return []
        out = []
        for run in self.search.running_runs():
            with run.lock:
                listed = sum(t.get("listed") or 0 for t in run.targets.values())
                matched = run.matched
            out.append({"id": run.id, "name": targets_summary(run.cond) or "検索", "url": f"/searches/{run.id}",
                        "matched": matched, "listed": listed})
        return out
