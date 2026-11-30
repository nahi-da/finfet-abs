"""リハイドレートした Blob を Archive 層に戻す（2026-11-30。依頼者の要望 R6）。

対象は、検索した時点で Archive 層にあり、本ツールでリハイドレートの完了を確認した Blob だけです
（`tier_at_search='Archive'` かつ `rehydrate_completed_detected_at` あり。まだ戻していないもの）。
複数のジョブの同じ Blob は、1 回だけ操作します。戻した Blob は、すべてのジョブの記録に戻した日時を記録し、
ほかのジョブから再び対象になることはありません。

戻す前に、Blob の情報を取得して確かめます。
- すでに Archive 層: 戻したものとして記録します（ほかの方法で戻されている）
- リハイドレート中: 戻しません（新しいリハイドレートの要求を取り消さないため）
- 最終更新日時が、ジョブの記録と違う: 戻しません（取得の後に内容が書き換えられた Blob を、Archive 層に移さないため）
- 見つからない: 戻しません

本ツールのどれかのジョブで処理中（ダウンロード待ちなど）の Blob は、対象にしません。
"""

from __future__ import annotations

import logging
from typing import Callable

from ..azure.backend import BackendError
from ..core.clock import to_iso

log = logging.getLogger(__name__)

#: 処理中の Blob の状態（これらの状態の記録がある Blob は、どのジョブからも戻しません。ダウンロード待ちなどを壊さないため）
_ACTIVE = "('pending','checking','rehydrate_queued','rehydrating','ready','downloading')"

#: 戻せる Blob の条件（job_items の別名 i）
ELIGIBLE = ("i.tier_at_search='Archive' AND i.rehydrate_completed_detected_at IS NOT NULL "
            f"AND i.rearchived_at IS NULL AND i.status NOT IN {_ACTIVE} "
            "AND NOT EXISTS (SELECT 1 FROM job_items o WHERE o.storage_account=i.storage_account "
            "AND o.endpoint_suffix=i.endpoint_suffix AND o.container=i.container AND o.blob_name=i.blob_name "
            f"AND o.status IN {_ACTIVE})")
MAX_LIST = 200  # 結果に含める、戻さなかった Blob の一覧の上限


def _key(r) -> tuple:
    return (r["storage_account"], r["endpoint_suffix"], r["container"], r["blob_name"])


def counts_by_job(db, job_ids: list[str] | None = None) -> dict[str, int]:
    """ジョブごとの、戻せる Blob の数。"""
    sql = f"SELECT i.job_id, COUNT(*) AS n FROM job_items i WHERE {ELIGIBLE}"
    params: list = []
    if job_ids is not None:
        if not job_ids:
            return {}
        sql += f" AND i.job_id IN ({','.join('?' * len(job_ids))})"
        params = list(job_ids)
    return {r["job_id"]: r["n"] for r in db.query(sql + " GROUP BY i.job_id", params)}


def _rows(db, job_ids: list[str]) -> list:
    if not job_ids:
        return []
    return db.query(f"SELECT i.*, j.name AS job_name FROM job_items i JOIN jobs j ON j.id=i.job_id WHERE {ELIGIBLE} "
                    f"AND i.job_id IN ({','.join('?' * len(job_ids))}) ORDER BY i.updated_at DESC", list(job_ids))


def preview(db, job_ids: list[str]) -> dict:
    """戻す前の確認に出す内容。"""
    rows = _rows(db, job_ids)
    blobs: dict[tuple, dict] = {}
    for r in rows:
        b = blobs.setdefault(_key(r), {"size": r["size"] or 0, "tier": r["rehydrate_target_tier"] or r["tier"] or ""})
        b.setdefault("jobs", set()).add(r["job_id"])
    by_tier: dict[str, int] = {}
    for b in blobs.values():
        by_tier[b["tier"] or "不明"] = by_tier.get(b["tier"] or "不明", 0) + 1
    return {"blobs": len(blobs), "items": len(rows), "jobs": len({r["job_id"] for r in rows}),
            "bytes": sum(b["size"] for b in blobs.values()), "by_tier": by_tier,
            "accounts": sorted({r["storage_account"] for r in rows})}


def run(engine, job_ids: list[str], progress: Callable[[int, int], None] | None = None,
        cancelled: Callable[[], bool] | None = None) -> dict:
    """Archive 層に戻します。結果: done・already・skipped（一覧）・errors（一覧）。"""
    from .engine import JobLog, item_target
    db, clock = engine.db, engine.clock
    rows = _rows(db, job_ids)
    first: dict[tuple, object] = {}
    jobs_of: dict[tuple, set] = {}
    for r in rows:
        first.setdefault(_key(r), r)
        jobs_of.setdefault(_key(r), set()).add(r["job_id"])
    backend = engine.backend()
    done = already = 0
    skipped: list[dict] = []
    errors: list[dict] = []
    n_bad = {"skipped": 0, "errors": 0}
    total = len(first)
    log.info("Archive 層に戻す処理を始めます（Blob %d 件・ジョブ %d 件）", total, len(job_ids))

    def mark(key: tuple, note: str) -> None:
        now = to_iso(clock.now())
        db.execute("UPDATE job_items SET rearchived_at=?, rearchive_note=?, tier='Archive', archive_status=NULL, updated_at=? "
                   "WHERE storage_account=? AND endpoint_suffix=? AND container=? AND blob_name=? AND tier_at_search='Archive'",
                   (now, note, now, *key))

    def skip(r, reason: str, lst: list) -> None:
        n_bad["errors" if lst is errors else "skipped"] += 1
        if len(lst) < MAX_LIST:
            lst.append({"storage_account": r["storage_account"], "container": r["container"], "blob_name": r["blob_name"],
                        "job_name": r["job_name"], "reason": reason})
        db.execute("UPDATE job_items SET rearchive_note=? WHERE storage_account=? AND endpoint_suffix=? AND container=? "
                   "AND blob_name=? AND rearchived_at IS NULL", (reason, *_key(r)))

    for n, (key, r) in enumerate(first.items()):
        if cancelled and cancelled():
            break
        if progress:
            progress(n, total)
        target = item_target(r)
        try:
            with engine.limits.request(r["storage_account"]):
                info = backend.get_properties(target, r["blob_name"])
            if info.tier == "Archive" and not info.archive_status:
                mark(key, "すでに Archive 層でした")
                already += 1
                continue
            if info.archive_status:
                skip(r, "リハイドレート中のため、戻しませんでした", skipped)
                continue
            if r["last_modified"] and info.last_modified and to_iso(info.last_modified) != r["last_modified"]:
                skip(r, "取得の後に Blob が書き換えられているため、戻しませんでした", skipped)
                continue
            with engine.limits.request(r["storage_account"]):
                backend.set_tier(target, r["blob_name"], "Archive", None)
        except BackendError as exc:
            if exc.code == "BlobNotFound":
                skip(r, "Blob が見つかりません", skipped)
            else:
                skip(r, f"{exc.message}（{exc.code}）", errors)
            continue
        mark(key, "Archive 層に戻しました")
        done += 1
        for jid in jobs_of[key]:
            JobLog(engine.logs_dir, jid, clock).write("INFO", "Archive 層に戻しました", r["blob_name"])
    if progress:
        progress(total, total)
    for jid in {r["job_id"] for r in rows}:
        engine.service._publish(jid)
    log.info("Archive 層に戻す処理が終わりました（戻した %d 件・すでに Archive %d 件・戻さなかった %d 件・エラー %d 件）",
             done, already, n_bad["skipped"], n_bad["errors"])
    return {"total": total, "done": done, "already": already, "skipped": skipped, "errors": errors,
            "skipped_count": n_bad["skipped"], "error_count": n_bad["errors"]}
