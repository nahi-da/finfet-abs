"""検索の実行と検索結果の保存（3.2.10、5.3.6）。

検索は、ジョブのキューとは別にすぐに実行します（同時に 2 つまで。3つ目は前の検索が終わるまで待ちます）。
受け取ったページはすぐにフィルターし、一致した Blob だけをまとめて SQLite に書き込みます（7.4 の I9）。
"""

from __future__ import annotations

import json
import logging
import re
import threading
import time
import uuid
from contextlib import nullcontext
from datetime import datetime, timedelta, timezone
from typing import Callable

from ..azure.backend import AccountRef, AuthRef, BackendError, ContainerRef
from ..core.clock import SYSTEM_CLOCK, Clock, to_iso
from ..core.errors import AppError, NotFound
from . import caseresolve, levelwalk
from . import datetime_vars as dtv
from .listing import Cancelled, LimitReached, ListingCache, ListingView, ListStats, SharedListing, list_target, normalize
from .pattern import CompileContext, PatternError, compile_path, container_literal_prefix, expand_containers
from .sortkey import sort_key

log = logging.getLogger(__name__)

MAX_CONCURRENT = 2
FLUSH_ROWS = 500
FLUSH_SECONDS = 1.0

TARGET_LABELS = {"waiting": "待機中", "listing": "取得中", "completed": "完了", "error": "エラー", "skipped": "スキップ",
                 "cancelled": "中止"}


def miss_note(miss: dict) -> dict:
    """たどった階層に一致する名前がなかったときの、接続先の結果の注記（v1.8.4。依頼 2026-11-29（6））。

    例: 「PROVIDERS/」の下に、パスパターンの「Microsoft.Storage」に一致する名前がありません（ある名前: MICROSOFT.NETWORK/）。
    """
    if not miss:
        return {"code": "NO_MATCHING_LEVEL", "note": True, "message": "パスパターンに一致する階層がありません。"}
    level = re.sub(r"\\(.)", r"\1", miss.get("level", ""))  # 「\.」などのエスケープを外して表示します
    at = miss.get("at", "")
    parent = at.rstrip("/").rsplit("/", 1)[-1] + "/" if at else "（コンテナーの先頭）"
    seen = "、".join(miss.get("seen") or [])
    if miss.get("more"):
        seen += f" ほか {miss['more']} 個"
    msg = f"「{parent}」の下に、パスパターンの「{level}」に一致する名前がありません"
    msg += f"（ある名前: {seen}）。" if seen else "（下に階層がありません）。"
    msg += "既知の形式の種類（リソースの種類など）や、入力した値を確かめてください。"
    return {"code": "NO_MATCHING_LEVEL", "note": True, "message": msg, "at": at}


def finish_message(status: str, matched: int, listed: int, n_err: int, truncated: bool, elapsed_ms: int) -> tuple[str, str]:
    """検索の終了のお知らせの（レベル, 文）。"""
    sec = f"・{elapsed_ms / 1000:.1f} 秒" if elapsed_ms else ""
    if status == "cancelled":
        return "info", f"検索を中止しました（それまでの一致 {matched:,} 件）"
    if status == "failed":
        return "error", "検索に失敗しました。詳細で、接続先ごとのエラーを確認してください"
    if n_err:
        return "warn", f"検索が終了しました（一致 {matched:,} 件{sec}）。{n_err} 件の接続先でエラーが発生しました"
    if truncated:
        return "warn", f"一致した Blob が上限の {matched:,} 件に達したため、検索を打ち切りました"
    if matched == 0:
        return "warn", (f"一致する Blob はありませんでした（一覧した Blob {listed:,} 件{sec}）" if listed
                        else f"一致する Blob はありませんでした（一覧の範囲に Blob がありません{sec}）")
    return "ok", f"検索が終了しました（一致 {matched:,} 件{sec}）"


class SearchRun:
    """1つの検索の実行中の状態。"""

    def __init__(self, sid: str, cond: dict) -> None:
        self.id = sid
        self.cond = cond
        self.cancel = threading.Event()
        self.lock = threading.Lock()
        self.matched = 0
        self.limit_hit = False
        self.targets: dict[int, dict] = {}
        self.started = time.monotonic()
        self.thread: threading.Thread | None = None
        self.history_id: str | None = None
        self.refresh = False  # [最新の情報で検索し直す]: 保存した一覧を使いません（2026-11-30）
        self.pending: list[tuple] = []  # 保存できる範囲（設定 listing.store が ask のとき）


class SearchService:
    def __init__(self, *, db, events, settings, backend: Callable[[], object], history=None, clock: Clock = SYSTEM_CLOCK,
                 local_zone=None, connection: Callable[[], object] | None = None, store=None) -> None:
        self.db = db
        self.events = events
        self.settings = settings
        self._backend = backend
        self.history = history
        self.clock = clock
        self.local_zone = local_zone or dtv.LocalZone()
        #: 一覧の保持（v1.6.0。検索とパスパターンの自動生成で共有します）
        self.listing = SharedListing()
        #: 一覧の保存（2026-11-30。liststore.ListStore。None なら保存しません）
        self.store = store
        #: 保存できる範囲（設定 listing.store が ask のとき。検索の ID → 範囲の一覧。最後の数件だけ残します）
        self._pending: dict[str, list[tuple]] = {}
        self.connection = connection
        self._sem = threading.Semaphore(MAX_CONCURRENT)
        self._runs: dict[str, SearchRun] = {}
        self._lock = threading.Lock()
        self._hns: dict[tuple, bool] = {}

    # ------------------------------------------------------------ 開始

    def ctx(self) -> CompileContext:
        from .holidays import HolidayCalendar
        return CompileContext(now_utc=self.clock.now(), local_zone=self.local_zone,
                              max_prefixes=int(self.settings.get("search.max_prefixes")),
                              holidays=HolidayCalendar.from_settings(str(self.settings.get("holidays.extra") or ""),
                                                                     str(self.settings.get("holidays.not_holiday") or "")))

    def shared_listing(self) -> SharedListing:
        """設定を反映した一覧の保持（v1.6.0）。"""
        self.listing.configure(ttl=int(self.settings.get("listing.ttl_minutes")) * 60.0,
                               max_items=int(self.settings.get("listing.max_items")),
                               enabled=bool(self.settings.get("listing.reuse")))
        return self.listing

    @staticmethod
    def listing_extra(t: dict, hns: bool = False) -> tuple:
        """一覧の保持のキーに加える、認証とメタデータの有無。"""
        return (t.get("auth_kind") or "entra_user", (t.get("account") or "").lower(), bool(hns))

    def start(self, cond: dict, refresh: bool = False) -> str:
        """検索を始め、検索の ID を返します。refresh なら、接続先の一覧の保持を消してから取得します（v1.6.0）。"""
        if not cond.get("targets"):
            raise AppError("NO_TARGETS", "接続先を追加してください。")
        for i, t in enumerate(cond["targets"]):
            if not t.get("auth_kind"):
                raise AppError("AUTH_REQUIRED", "認証方式を選択してください。", extra={"target_index": i})
            if not t.get("container"):
                raise AppError("CONTAINER_REQUIRED", "コンテナー名を入力してください。", extra={"target_index": i})
        try:
            compile_path(cond.get("path_pattern", ""), cond.get("variables") or {}, ignore_case=cond.get("ignore_case", False),
                         input_timezone=cond.get("input_timezone", "local"), ctx=self.ctx())
        except PatternError as exc:
            raise AppError("PATTERN_INVALID", "パスパターンに誤りがあります。",
                           extra={"issues": [i.to_json() for i in exc.issues]}) from None
        sid = str(uuid.uuid4())
        now = to_iso(self.clock.now())
        run = SearchRun(sid, cond)
        run.refresh = refresh
        if refresh:
            for t in cond["targets"]:
                head = (t["storage_account"], t.get("endpoint_suffix") or "core.windows.net")
                self.listing.clear(head if "{{" in t["container"] else head + (t["container"],))

        def fn(c):
            c.execute("INSERT INTO searches(id, condition_json, status, started_at) VALUES(?,?,?,?)",
                      (sid, json.dumps(cond, ensure_ascii=False), "running", now))
            for i, t in enumerate(cond["targets"]):
                c.execute("INSERT INTO search_targets(search_id, target_no, storage_account, endpoint_suffix, container, "
                          "auth_kind, credential_id, tenant_id, account, status) VALUES(?,?,?,?,?,?,?,?,?,?)",
                          (sid, i, t["storage_account"], t.get("endpoint_suffix") or "core.windows.net", t["container"],
                           t.get("auth_kind"), t.get("credential_id"), t.get("tenant"), t.get("account"), "waiting"))
        self.db.write(fn)
        for i, t in enumerate(cond["targets"]):
            run.targets[i] = {"no": i, "status": "waiting", "listed": 0, "matched": 0, "requests": 0, "error": None,
                              "storage_account": t["storage_account"], "container": t["container"]}
        if self.history is not None:
            try:
                run.history_id = self.history.record(cond)
            except Exception:  # noqa: BLE001
                log.exception("検索履歴に記録できませんでした")
        with self._lock:
            self._runs[sid] = run
        self._progress(run)  # 実行中の処理（上部のバー）に、始まった検索を出すため
        log.info("検索を開始しました（接続先 %s 件）", len(cond["targets"]))
        run.thread = threading.Thread(target=self._run, args=(run,), name=f"search-{sid[:8]}", daemon=True)
        run.thread.start()
        self._cleanup()
        return sid

    def _cleanup(self) -> None:
        """検索結果を残す数を超えたら、古い検索から削除します（3.2.10.2）。"""
        keep = int(self.settings.get("search.keep_recent"))
        with self._lock:
            running = set(self._runs)

        def fn(c):
            rows = c.execute("SELECT id FROM searches ORDER BY started_at DESC").fetchall()
            for r in rows[keep:]:
                if r[0] not in running:
                    c.execute("DELETE FROM searches WHERE id=?", (r[0],))
        self.db.submit(fn)

    # ------------------------------------------------------------ 実行

    def _run(self, run: SearchRun, only: list[int] | None = None) -> None:
        with self._sem:
            try:
                nos = sorted(run.targets) if only is None else only
                for no in nos:
                    if run.cancel.is_set():
                        break
                    if run.limit_hit:
                        self._set_target(run, no, status="skipped", error={"message": "上限件数に達したため、取得を中止しました。"})
                        continue
                    self._run_target(run, no)
            except Exception:  # noqa: BLE001
                log.exception("検索でエラーが発生しました")
            finally:
                self._mark_cancelled(run)
                self._finish(run)

    def _mark_cancelled(self, run: SearchRun) -> None:
        """中止したとき、まだ取得を始めていない接続先を「中止」にします。"""
        if not run.cancel.is_set():
            return
        with run.lock:
            waiting = [no for no, t in run.targets.items() if t["status"] in ("waiting", "listing")]
        for no in waiting:
            self._set_target(run, no, status="cancelled")

    def _set_target(self, run: SearchRun, no: int, **kw) -> None:
        with run.lock:
            run.targets[no].update(kw)
            t = dict(run.targets[no])
        err = json.dumps(t["error"], ensure_ascii=False) if t.get("error") else None
        self.db.submit(lambda c: c.execute(
            "UPDATE search_targets SET status=?, listed_count=?, matched_count=?, request_count=?, error_json=?, container=? "
            "WHERE search_id=? AND target_no=?", (t["status"], t["listed"], t["matched"], t["requests"], err,
                                                   t["container"], run.id, no)))
        self._progress(run)

    def _progress(self, run: SearchRun) -> None:
        with run.lock:
            targets = [dict(t) for t in run.targets.values()]
            matched = run.matched
        self.events.publish_coalesced("search.progress", run.id, {
            "id": run.id, "matched": matched, "listed": sum(t["listed"] for t in targets),
            "targets": [{"no": t["no"], "status": t["status"], "label": TARGET_LABELS.get(t["status"], ""),
                         "listed": t["listed"], "matched": t["matched"], "requests": t["requests"],
                         "storage_account": t["storage_account"], "container": t["container"], "error": t["error"],
                         "reused_at": t.get("reused_at"), "stored_at": t.get("stored_at")}
                        for t in sorted(targets, key=lambda x: x["no"])]})

    def _auth(self, t: dict) -> AuthRef:
        return AuthRef(t.get("auth_kind") or "entra_user", credential_id=t.get("credential_id"), tenant_id=t.get("tenant"),
                       account=t.get("account"))

    def _containers(self, run: SearchRun, t: dict, account: AccountRef) -> list[tuple[str, dict]]:
        """コンテナー名の変数を展開します（3.2.8）。列挙できなければ、コンテナーの一覧を取得してフィルターします。"""
        cond = run.cond
        expanded = expand_containers(t["container"], cond.get("variables") or {}, input_timezone=cond.get("input_timezone", "local"),
                                     ctx=self.ctx())
        if expanded is not None:
            return expanded
        flt = compile_path(t["container"], cond.get("variables") or {}, input_timezone=cond.get("input_timezone", "local"),
                           ctx=self.ctx(), literal=True)
        names = self._backend().list_containers(account, container_literal_prefix(t["container"]))
        out = []
        for n in names:
            vals = flt.match(n)
            if vals is None:
                continue
            fixed = {}
            for k, v in vals.items():
                fixed[k] = {dtv.UNITS.index(u): x for u, x in v.items()} if isinstance(v, dict) else v
            out.append((n, fixed))
        if len(out) > 100:
            raise AppError("TOO_MANY_CONTAINERS", f"一致するコンテナーが多すぎます（{len(out)} 件。上限 100 件）。")
        return out

    def _run_target(self, run: SearchRun, no: int) -> None:
        cond = run.cond
        t = dict(cond["targets"][no])
        backend = self._backend()
        account = AccountRef(t["storage_account"], t.get("endpoint_suffix") or "core.windows.net", self._auth(t))
        self._set_target(run, no, status="listing", error=None)
        started = time.monotonic()
        try:
            containers = self._containers(run, t, account)
        except (BackendError, AppError, PatternError) as exc:
            self._set_target(run, no, status="error", error=self._err(exc))
            return
        if not containers:
            self._set_target(run, no, status="completed", error={"message": "一致するコンテナーが見つかりません。"})
            return
        # 展開したコンテナーごとに、接続先の行を加えます（最初のものは元の行を使います）
        rows = []
        for k, (name, fixed) in enumerate(containers):
            if k == 0:
                rows.append((no, name, fixed))
                self._set_target(run, no, container=name)
                continue
            with run.lock:
                new_no = max(run.targets) + 1
                run.targets[new_no] = {"no": new_no, "status": "waiting", "listed": 0, "matched": 0, "requests": 0,
                                       "error": None, "storage_account": t["storage_account"], "container": name}
            self.db.write(lambda c, n=new_no, name=name: c.execute(
                "INSERT INTO search_targets(search_id, target_no, storage_account, endpoint_suffix, container, auth_kind, "
                "credential_id, tenant_id, account, status) VALUES(?,?,?,?,?,?,?,?,?,?)",
                (run.id, n, t["storage_account"], account.endpoint_suffix, name, t.get("auth_kind"), t.get("credential_id"),
                 t.get("tenant"), t.get("account"), "waiting")))
            rows.append((new_no, name, fixed))
        for target_no, name, fixed in rows:
            if run.cancel.is_set() or run.limit_hit:
                break
            self._list_one(run, target_no, account, name, fixed, backend, t)
        self.db.submit(lambda c: c.execute("UPDATE search_targets SET elapsed_ms=? WHERE search_id=? AND target_no=?",
                                           (int((time.monotonic() - started) * 1000), run.id, no)))

    def _list_one(self, run: SearchRun, no: int, account: AccountRef, container: str, fixed: dict, backend, t: dict) -> None:
        cond = run.cond
        self._set_target(run, no, status="listing", error=None)
        target = ContainerRef(account, container)
        stats = ListStats()
        pattern = cond.get("path_pattern", "")
        try:
            compiled = compile_path(pattern, cond.get("variables") or {},
                                    ignore_case=cond.get("ignore_case", False),
                                    input_timezone=cond.get("input_timezone", "local"), ctx=self.ctx(), fixed=fixed)
        except PatternError as exc:
            self._set_target(run, no, status="error", error={"message": exc.issues[0].message})
            return
        try:
            # 必要な prefix がすべて、保持・保存した一覧にあれば、階層をたどりません（要求を増やさないため。2026-11-30）
            narrowed = None if self._all_held(run, t, account, target, compiled.prefixes) else                 self._narrow(pattern, cond, fixed, backend, target, stats)
        except BackendError as exc:
            self._set_target(run, no, status="error", error=self._err(exc))
            return
        if isinstance(narrowed, dict):
            # たどった階層に、条件に合う名前がない: 一致する Blob はありません。その場所を、理由として表示します（v1.8.4）
            with run.lock:
                run.targets[no]["requests"] = stats.requests
            self._set_target(run, no, status="completed", error=miss_note(narrowed))
            return
        if narrowed:
            # 一覧を保存する設定では、階層をたどって外れた prefix（Blob のない日など）も取得し、0 件として保存します。
            # 次からの検索で、保存だけで足りるようにし、階層をたどる要求を省くためです（2026-11-30）
            extra = []
            if self.store_mode() != "off" and not run.refresh:
                from .listing import normalize
                orig = normalize(compiled.prefixes or [""])
                extra = [p for p in orig if p and not any(n.startswith(p) or p.startswith(n) for n in narrowed)]
                if len(extra) > self.ctx().max_prefixes:
                    extra = []
            compiled.prefixes = narrowed + extra
        hns = False
        if self.settings.get("search.exclude_adls_directories"):
            key = (account.account, account.endpoint_suffix)
            if key not in self._hns:
                try:
                    self._hns[key] = bool(backend.account_info(account).get("is_hns_enabled"))
                except Exception:  # noqa: BLE001
                    self._hns[key] = False
            hns = self._hns[key]
        done = self._downloaded(account.account, container)
        max_results = int(self.settings.get("search.max_results"))
        now = self.clock.now()
        writing_after = now - timedelta(hours=1)
        buf: list[tuple] = []
        last_flush = [time.monotonic()]

        def flush() -> None:
            if not buf:
                return
            rows = list(buf)
            buf.clear()
            self.db.submit(lambda c: c.executemany(
                "INSERT INTO search_results(search_id, target_no, storage_account, endpoint_suffix, container, blob_name, "
                "blob_name_lower, sort_key, blob_type, size, etag, content_md5, creation_time, last_modified, "
                "access_tier_change_time, tier, archive_status, rehydrate_priority, vars_json, notes_json) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", rows))
            last_flush[0] = time.monotonic()

        def on_items(items) -> None:
            matched_here = 0
            for b in items:
                if hns and b.is_directory:
                    continue
                vals = compiled.match(b.name)
                if vals is None:
                    continue
                notes = []
                if b.archive_status and b.archive_status.startswith("rehydrate-pending"):
                    notes.append({"code": "rehydrating"})
                if b.name in done:
                    notes.append({"code": "downloaded", "at": done[b.name]})
                if b.last_modified and b.last_modified > writing_after:
                    notes.append({"code": "writing"})
                buf.append((run.id, no, account.account, account.endpoint_suffix, container, b.name, b.name.lower(),
                            sort_key(b.name), b.blob_type, b.size, b.etag, b.content_md5, to_iso(b.creation_time),
                            to_iso(b.last_modified), to_iso(b.access_tier_change_time), b.tier, b.archive_status,
                            b.rehydrate_priority, json.dumps(vals, ensure_ascii=False) if vals else None,
                            json.dumps(notes, ensure_ascii=False) if notes else None))
                matched_here += 1
                with run.lock:
                    run.matched += 1
                    hit = run.matched >= max_results
                if hit:
                    run.limit_hit = True
                    break
            with run.lock:
                run.targets[no]["matched"] += matched_here
                run.targets[no]["listed"] = stats.listed
                run.targets[no]["requests"] = stats.requests
            if len(buf) >= FLUSH_ROWS or time.monotonic() - last_flush[0] >= FLUSH_SECONDS:
                flush()
            self._progress(run)
            if run.limit_hit:
                raise LimitReached()

        status, error = "completed", None
        listing = self.shared_listing()
        view = self._view(run, t, hns, pattern, fixed, backend, target, stats) if listing.enabled else self._cache(run)
        try:
            list_target(backend, target, compiled.prefixes, on_items=on_items, cancel=run.cancel,
                        trial_pages=int(cond.get("options", {}).get("merge_trial_pages") or
                                        self.settings.get("search.merge_trial_pages")),
                        concurrency=int(self.settings.get("search.list_concurrency")), cache=view,
                        stats=stats, include_metadata=hns, connection=self.connection,
                        page_size=int(self.settings.get("search.page_size")))
        except LimitReached:
            status = "completed"
        except Cancelled:
            status = "cancelled"
        except BackendError as exc:
            status, error = "error", self._err(exc)
        except Exception as exc:  # noqa: BLE001
            log.exception("一覧の取得でエラーが発生しました")
            status, error = "error", self._err(exc)
        flush()
        with run.lock:
            run.targets[no]["listed"] = stats.listed
            run.targets[no]["requests"] = stats.requests
            if isinstance(view, ListingView) and view.reused_at is not None:
                run.targets[no]["reused_at"] = to_iso(datetime.fromtimestamp(view.reused_at, timezone.utc))
            if isinstance(view, ListingView):
                self._record_view(run, no, view, status)
        self._set_target(run, no, status=status, error=error)
        log.info("一覧を取得しました: %s/%s（取得 %s 件・一致 %s 件・要求 %s 回）", account.account, container, stats.listed,
                 run.targets[no]["matched"], stats.requests)

    def _narrow(self, pattern: str, cond: dict, fixed: dict, backend, target: ContainerRef,
                stats: ListStats) -> list[str] | None:
        """階層をたどって、一覧の取得の範囲（prefix）を狭くします。

        1. 先頭の大文字・小文字を区別しない部分（`(?i:…)`）の実際の表記を求めます（caseresolve。v1.8.0〜）
        2. 値が決まらない階層（任意の変数・正規表現）の後ろに値の決まる部分があれば、その階層の名前を取得して
           たどります（levelwalk。v1.8.3）

        戻り値: prefix の一覧。一致する階層がなければ、その場所（caseresolve・levelwalk の miss）。たどらない場合は None
        （パスパターンから求めた prefix のまま）。
        """
        variables = cond.get("variables") or {}
        ignore_case = bool(cond.get("ignore_case"))
        opts = dict(input_timezone=cond.get("input_timezone", "local"), ctx=self.ctx(), fixed=fixed)
        max_paths = self.ctx().max_prefixes
        limit = 5000

        def walk(prefix: str) -> list[str]:
            with (self.connection or nullcontext)():
                stats.add(requests=1)
                return backend.walk_prefixes(target, prefix, limit)

        def rest_prefixes(text: str) -> list[str]:
            return compile_path(text, variables, **opts).prefixes

        start: list[str] | None = None
        rest = pattern
        case_info = ""
        if not ignore_case and "(?i:" in pattern and caseresolve.find(pattern) is not None:
            res = caseresolve.narrow(pattern, lambda src: compile_path(src, variables, ignore_case=True, **opts), walk,
                                     walk_limit=limit)
            if res is not None:
                if not res.paths:
                    log.info("大文字・小文字を区別しない部分に一致する階層がありません: %s", target.container)
                    return res.miss or {}
                start = [res.head + p for p in res.paths]
                rest = res.rest
                case_info = f"表記の確認 {res.levels} 階層・要求 {res.requests} 回"
        planner = self.planner(rest, variables, ignore_case=ignore_case, input_timezone=opts["input_timezone"], fixed=fixed)
        walked = levelwalk.narrow(planner, walk, start=start, walk_limit=limit)
        if walked is not None:
            if not walked.prefixes:
                log.info("たどった階層に、条件に合う名前がありません: %s", target.container)
                return walked.miss or {}
            log.info("階層をたどって、一覧の取得の範囲を狭くしました: %s（%s%s 階層・要求 %s 回・prefix %s 個）", target.container,
                     f"{case_info}、" if case_info else "", walked.levels, walked.requests, len(walked.prefixes))
            return walked.prefixes
        if start is None:
            return None
        try:
            tail = rest_prefixes(rest) if rest else [""]
        except PatternError:
            tail = [""]
        out = normalize([p + r for p in start for r in tail])
        if len(out) > max_paths:
            out = normalize(start)
        log.info("大文字・小文字を区別しない部分の表記を確かめました: %s（%s・prefix %s 個）", target.container, case_info, len(out))
        return out

    def planner(self, pattern: str, variables: dict, *, ignore_case: bool, input_timezone: str,
                fixed: dict | None = None) -> levelwalk.Planner:
        """階層をたどるかどうかを調べるもの（levelwalk.Planner）を作ります。"""
        opts = dict(input_timezone=input_timezone, ctx=self.ctx(), fixed=fixed)
        # 変数をすべて任意にしたもの（たどる効果の判定に使います）
        relaxed = {n: ({"type": "datetime", "path_timezone": (d or {}).get("path_timezone", "utc"), "value": {"mode": "any"}}
                       if (d or {}).get("type") == "datetime" else {"type": "string", "value": {"mode": "any"}})
                   for n, d in variables.items()}
        return levelwalk.Planner(
            pattern, lambda src: compile_path(src, variables, ignore_case=ignore_case, **opts),
            lambda text: compile_path(text, variables, **opts).prefixes,
            lambda text: compile_path(text, relaxed, **{**opts, "fixed": {}}).prefixes,
            ignore_case=ignore_case, max_paths=self.ctx().max_prefixes)

    def may_narrow(self, pattern: str, variables: dict, *, ignore_case: bool, input_timezone: str) -> bool:
        """検索のときに、階層をたどって一覧の取得の範囲をさらに狭くする見込みがあるか（要求なし。画面の表示用）。"""
        if not ignore_case and "(?i:" in pattern and caseresolve.find(pattern) is not None:
            return True
        try:
            return self.planner(pattern, variables, ignore_case=ignore_case, input_timezone=input_timezone).plan_walks()
        except Exception:  # noqa: BLE001
            return False

    # ------------------------------------------------------------ 一覧の保存（2026-11-30）

    def store_mode(self) -> str:
        if self.store is None:
            return "off"
        return str(self.settings.get("listing.store") or "ask")

    def _view(self, run: SearchRun, t: dict, hns: bool, pattern: str, fixed: dict, backend, target: ContainerRef,
              stats: ListStats) -> ListingView:
        """接続先の、保持・保存した一覧の使い方。"""
        from contextlib import nullcontext

        from .liststore import Cutter
        mode = self.store_mode()
        cutter = None
        if mode != "off":
            cond = run.cond
            cutter = Cutter.build(pattern, cond.get("variables") or {}, ignore_case=cond.get("ignore_case", False),
                                  input_timezone=cond.get("input_timezone", "local"), ctx=self.ctx(), fixed=fixed,
                                  margin_hours=float(self.settings.get("listing.store_margin_hours")))

        def verify() -> None:
            with (self.connection() if self.connection else nullcontext()):
                backend.list_blobs_page(target, "", None, 1, False)
            stats.add(1, 0)
        return ListingView(self.listing, self.listing_extra(t, hns), store=self.store, cutter=cutter, mode=mode,
                           use_store=not run.refresh, verify=verify, now=self.clock.now,
                           max_bytes=int(self.settings.get("listing.store_max_mb")) * 1024 * 1024,
                           max_pending=int(self.settings.get("listing.max_items")))

    def _all_held(self, run: SearchRun, t: dict, account: AccountRef, target: ContainerRef, prefixes: list[str]) -> bool:
        """prefix がすべて、保持した一覧か保存した一覧に含まれるか（保存した一覧を使う設定のとき）。"""
        if self.store is None or run.refresh or self.store_mode() != "save" or not self.listing.enabled:
            return False
        hns = self._hns.get((account.account, account.endpoint_suffix), False)             if self.settings.get("search.exclude_adls_directories") else False
        key = target.key + self.listing_extra(t, hns)
        from .listing import normalize
        return all(self.listing.lookup(key, p) is not None or self.store.find(key, p) is not None
                   for p in normalize(prefixes or [""]))

    def _record_view(self, run: SearchRun, no: int, view: ListingView, status: str) -> None:
        """接続先の、保存した一覧の使い方を記録します（検索結果の画面に表示します）。run.lock の中で呼びます。"""
        info = {}
        if view.reused_at is not None:
            info["reused_at"] = to_iso(datetime.fromtimestamp(view.reused_at, timezone.utc))
        if view.stored_at is not None:
            info["stored_at"] = to_iso(datetime.fromtimestamp(view.stored_at, timezone.utc))
            info["stored_ranges"] = view.stored_ranges
        if view.saved:
            info["saved"] = view.saved
        if view.savable and status == "completed":
            info["savable"] = view.savable
            run.pending.extend(view.pending)
        run.targets[no].update({k: v for k, v in info.items() if k != "reused_at"})
        text = json.dumps(info, ensure_ascii=False) if info else None
        self.db.submit(lambda c: c.execute("UPDATE search_targets SET listing_json=? WHERE search_id=? AND target_no=?",
                                           (text, run.id, no)))

    def store_decide(self, sid: str, save: bool) -> dict:
        """一覧を保存するかの選択（設定 listing.store が ask のとき、検索結果の画面で確かめます）。

        選んだ内容を設定にし、保存する場合は、その検索で保存できた範囲を保存します。
        """
        self.settings.update({"listing.store": "save" if save else "off"})
        with self._lock:
            pending = self._pending.pop(sid, [])
            if not save:
                self._pending.clear()
        saved = 0
        if save and self.store is not None:
            max_bytes = int(self.settings.get("listing.store_max_mb")) * 1024 * 1024
            for key, prefix, items, ts in pending:
                self.store.save(key, prefix, items, ts, max_bytes)
                saved += len(items)
        log.info("一覧の保存: %s（保存した件数 %s）", "保存する" if save else "保存しない", saved)
        return {"saved": saved, "mode": "save" if save else "off"}

    def _cache(self, run: SearchRun) -> ListingCache:
        if not hasattr(run, "cache"):
            run.cache = ListingCache()
        return run.cache

    def _downloaded(self, account: str, container: str) -> dict[str, str]:
        """過去のジョブでダウンロード済みの Blob（名前 → 完了の日時）。"""
        rows = self.db.query("SELECT blob_name, MAX(download_completed_at) AS t FROM job_items WHERE storage_account=? AND "
                             "container=? AND download_completed_at IS NOT NULL GROUP BY blob_name", (account, container))
        return {r["blob_name"]: r["t"] for r in rows}

    @staticmethod
    def _err(exc: BaseException) -> dict:
        if isinstance(exc, BackendError):
            return {"code": exc.code, "message": exc.message}
        if isinstance(exc, AppError):
            return {"code": exc.code, "message": exc.message}
        if isinstance(exc, PatternError):
            return {"code": "PATTERN_INVALID", "message": exc.issues[0].message}
        return {"code": "INTERNAL", "message": "内部エラーが発生しました。詳細はログを確認してください。"}

    def _finish(self, run: SearchRun) -> None:
        with run.lock:
            targets = list(run.targets.values())
        if run.cancel.is_set():
            status = "cancelled"
        elif targets and all(t["status"] in ("error", "skipped") for t in targets) and not any(t["matched"] for t in targets):
            status = "failed"
        else:
            status = "completed"
        elapsed = int((time.monotonic() - run.started) * 1000)
        now = to_iso(self.clock.now())

        def fn(c):
            r = c.execute("SELECT COUNT(*), IFNULL(SUM(size),0) FROM search_results WHERE search_id=?", (run.id,)).fetchone()
            tiers = {row[0] or "": [row[1], row[2]] for row in c.execute(
                "SELECT tier, COUNT(*), IFNULL(SUM(size),0) FROM search_results WHERE search_id=? GROUP BY tier", (run.id,))}
            c.execute("UPDATE searches SET status=?, ended_at=?, matched_count=?, matched_bytes=?, tier_counts_json=?, "
                      "truncated=?, elapsed_ms=? WHERE id=?", (status, now, r[0], r[1], json.dumps(tiers), 1 if run.limit_hit else 0,
                                                               elapsed, run.id))
            return r[0]
        try:
            count = self.db.write(fn)
        except Exception:  # noqa: BLE001
            log.exception("検索の結果を保存できませんでした")
            count = run.matched
        if run.history_id and self.history is not None:
            self.history.set_result_count(run.history_id, count)
        self.events.flush()
        self._progress(run)
        self.events.flush()
        if run.pending and self.store_mode() == "ask":
            with self._lock:
                self._pending[run.id] = run.pending
                for old in list(self._pending)[:-3]:
                    del self._pending[old]
        # 終わったことを伝える前に、実行中の一覧から外します（上部のバーが、終わった検索を出し続けないように。2026-12-02）
        with self._lock:
            self._runs.pop(run.id, None)
        self.events.publish("search.done", {"id": run.id, "status": status, "matched": count, "truncated": run.limit_hit,
                                            "elapsed_ms": elapsed})
        log.info("検索が終了しました（%s・一致 %s 件・%.1f 秒）", status, count, elapsed / 1000)
        # お知らせ（v1.5.0）。画面はポップアップでも表示し、[詳細] で検索の詳細を開きます（search_id）
        level, text = finish_message(status, count, sum(t.get("listed") or 0 for t in targets),
                                     sum(1 for t in targets if t["status"] == "error"), run.limit_hit, elapsed)
        self.events.publish("notify", {"level": level, "text": text, "url": f"/searches/{run.id}", "kind": "search",
                                       "search_id": run.id})

    # ------------------------------------------------------------ 操作

    def any_running(self) -> bool:
        """実行中の検索があるか。"""
        with self._lock:
            return bool(self._runs)

    def running_runs(self) -> list[SearchRun]:
        """実行中の検索（始めた順）。"""
        with self._lock:
            return list(self._runs.values())

    def running(self, sid: str) -> bool:
        with self._lock:
            return sid in self._runs

    def cancel(self, sid: str) -> None:
        with self._lock:
            run = self._runs.get(sid)
        if run is None:
            raise AppError("NOT_RUNNING", "この検索は実行中ではありません。", status=409)
        run.cancel.set()

    def retry_target(self, sid: str, no: int) -> None:
        """エラーの接続先を再試行します。"""
        if self.running(sid):
            raise AppError("RUNNING", "検索の実行中は再試行できません。", status=409)
        row = self.db.query_one("SELECT * FROM searches WHERE id=?", (sid,))
        if row is None:
            raise NotFound("検索が見つかりません。")
        cond = json.loads(row["condition_json"])
        trow = self.db.query_one("SELECT * FROM search_targets WHERE search_id=? AND target_no=?", (sid, no))
        if trow is None:
            raise NotFound("接続先が見つかりません。")
        run = SearchRun(sid, cond)
        for r in self.db.query("SELECT * FROM search_targets WHERE search_id=?", (sid,)):
            err = json.loads(r["error_json"]) if r["error_json"] else None
            run.targets[r["target_no"]] = {"no": r["target_no"], "status": r["status"], "listed": r["listed_count"],
                                           "matched": r["matched_count"], "requests": r["request_count"], "error": err,
                                           "storage_account": r["storage_account"], "container": r["container"]}
        t = {"storage_account": trow["storage_account"], "endpoint_suffix": trow["endpoint_suffix"],
             "container": trow["container"], "auth_kind": trow["auth_kind"], "credential_id": trow["credential_id"],
             "tenant": trow["tenant_id"], "account": trow["account"]}
        fixed = self._fixed_for(cond, t)
        self.db.write(lambda c: (c.execute("DELETE FROM search_results WHERE search_id=? AND target_no=?", (sid, no)),
                                 c.execute("UPDATE searches SET status='running' WHERE id=?", (sid,))))
        run.matched = (row["matched_count"] or 0) - (trow["matched_count"] or 0)
        run.targets[no].update(matched=0, listed=0, requests=0)
        with self._lock:
            self._runs[sid] = run
        self._progress(run)
        run.thread = threading.Thread(target=self._run_retry, args=(run, no, t, fixed), daemon=True)
        run.thread.start()

    def _fixed_for(self, cond: dict, t: dict) -> dict:
        """展開したコンテナー名に対応する、コンテナー名の変数の値。"""
        for ot in cond.get("targets") or []:
            if ot["storage_account"] != t["storage_account"] or "{{" not in (ot.get("container") or ""):
                continue
            try:
                expanded = expand_containers(ot["container"], cond.get("variables") or {},
                                             input_timezone=cond.get("input_timezone", "local"), ctx=self.ctx())
            except PatternError:
                continue
            for name, fx in expanded or []:
                if name == t["container"]:
                    return fx
        return {}

    def _run_retry(self, run: SearchRun, no: int, t: dict, fixed: dict) -> None:
        with self._sem:
            try:
                account = AccountRef(t["storage_account"], t.get("endpoint_suffix") or "core.windows.net", self._auth(t))
                self._list_one(run, no, account, t["container"], fixed, self._backend(), t)
            except Exception:  # noqa: BLE001
                log.exception("再試行でエラーが発生しました")
            finally:
                self._finish(run)

    def skip_target(self, sid: str, no: int) -> None:
        """この接続先を除きます（結果から除きます）。"""
        # ほかの接続先の取得が続いている間も除けます（3.2.10）。一致の件数は、検索の終わりにも数え直します
        with self._lock:
            run = self._runs.get(sid)
        if run is not None:
            with run.lock:
                t = run.targets.get(no)
                if t is not None and t["status"] in ("listing", "waiting"):
                    raise AppError("TARGET_RUNNING", "取得中の接続先は除外できません。", status=409)
                if t is not None:
                    run.matched -= t["matched"]
                    t.update(status="skipped", matched=0)

        def fn(c):
            c.execute("DELETE FROM search_results WHERE search_id=? AND target_no=?", (sid, no))
            c.execute("UPDATE search_targets SET status='skipped' WHERE search_id=? AND target_no=?", (sid, no))
            r = c.execute("SELECT COUNT(*), IFNULL(SUM(size),0) FROM search_results WHERE search_id=?", (sid,)).fetchone()
            c.execute("UPDATE searches SET matched_count=?, matched_bytes=? WHERE id=?", (r[0], r[1], sid))
        self.db.write(fn)
        self.events.publish("search.done", {"id": sid, "status": "updated"})
