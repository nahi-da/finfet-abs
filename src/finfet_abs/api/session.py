"""セッション・イベント・終了の API（5.7.2）。"""

from __future__ import annotations

import logging
import threading
import time

from ..core import winflash
from ..core.settings import DEFAULT_CLIENT_ID
from ..server.http import Request, json_response
from ..version import APP_NAME, __version__


def register(router, app) -> None:
    # お知らせ（4.3.5）は app.notices（NoticeStore）が、アプリを作ったときから覚えています
    notices = app.notices

    # タスクバーのアイコンの点滅（v1.8.6）: 画面がアクティブでないときに、画面から呼びます。
    # 複数のタブが同じお知らせで呼んでも、1 回だけ点滅させます
    flashed = {"seq": 0}
    flash_lock = threading.Lock()

    @router.post("/api/v1/ui/attention")
    def attention(req: Request):
        seq = int((req.json() or {}).get("seq") or 0)
        with flash_lock:
            if seq and seq <= flashed["seq"]:
                return json_response({"windows": 0, "skipped": True})
            flashed["seq"] = max(flashed["seq"], seq)
        return json_response({"windows": winflash.flash_windows()})

    # 画面のログ（2026-11-30）: 画面の操作（DEBUG）・入力の誤り（INFO）・画面のエラー（ERROR）を、アプリのログに記録します。
    # カテゴリは ui。1 回に 50 件、1 分に 300 件まで（それを超えた分は捨てます）
    ui_log = logging.getLogger("finfet_abs.ui")
    levels = {"debug": logging.DEBUG, "info": logging.INFO, "warn": logging.WARNING, "error": logging.ERROR}
    budget = {"minute": 0, "count": 0}

    @router.post("/api/v1/client-log")
    def client_log(req: Request):
        entries = (req.json() or {}).get("entries") or []
        minute = int(time.monotonic() // 60)
        written = 0
        for e in entries[:50] if isinstance(entries, list) else []:
            if not isinstance(e, dict):
                continue
            if budget["minute"] != minute:
                budget.update(minute=minute, count=0)
            if budget["count"] >= 300:
                break
            budget["count"] += 1
            level = levels.get(str(e.get("level")), logging.INFO)
            page = str(e.get("page") or "")[:200]
            msg = " ".join(str(e.get("message") or "").split())[:500]  # 改行などの空白は 1 つの空白にします
            if page:
                ui_log.log(level, "%s（ページ %s）", msg, page)
            else:
                ui_log.log(level, "%s", msg)
            written += 1
        return json_response({"written": written})

    @router.post("/api/v1/notices/read")
    def notices_read(req: Request):
        seq = notices.mark_read(int((req.json() or {}).get("seq") or app.events.last))
        return json_response({"read_seq": seq})

    @router.get("/api/v1/session")
    def session(req: Request):
        loc = app.location
        warnings = []
        if app.settings.load_warning:
            warnings.append(app.settings.load_warning)
        return json_response({
            "csrf": app.security.csrf_token,
            "app_name": APP_NAME,
            "version": __version__,
            "data_dir": str(loc.data_dir),
            "mode": loc.mode,
            "mode_label": loc.mode_label,
            "demo": app.demo,
            "tutorial_offered": bool(app.settings.get("tutorial.offered")),
            "start_page": app.settings.get("ui.start_page"),
            "default_client_id": app.settings.get("auth.client_id") == DEFAULT_CLIENT_ID,
            "acl_warning": loc.mode == "portable" and loc.acl_ok is False,
            "network_data_dir": loc.is_network,
            "warnings": warnings,
            "events_last": app.events.last,
            "notices": notices.list(),
            "notices_read_seq": notices.read_seq,
            "jobs_attention": app.services["jobs"].attention_count() if "jobs" in (app.services or {}) else 0,
            # 完了の確認の状態（v1.11.0）
            "rehydrate_checking": app.services["job_engine"].check_overview() if "job_engine" in (app.services or {}) else None,
            # 実行中の処理（上部のバー。2026-12-02）: 画面は開いた時点の状態をここで読み、その後はイベント activity で更新します
            "activity": app.services["activity"].overview() if "activity" in (app.services or {}) else None,
        })

    @router.get("/api/v1/activity")
    def activity(req: Request):
        """実行中の処理（上部のバー。イベントを取りこぼしたとき・つなぎ直したときに読み直します）。"""
        tracker = (app.services or {}).get("activity")
        return json_response({"activity": tracker.overview() if tracker is not None else None})

    @router.get("/api/v1/events")
    def events(req: Request):
        # 画面の ID（client）が付いていれば、自動の終了のために、画面がつながっていることを記録します
        ae = app.services.get("auto_exit")
        client = (req.arg("client") or "")[:64]
        if ae is None or not client:
            return _events(req)
        ae.poll_begin(client)
        try:
            return _events(req)
        finally:
            ae.poll_end(client)

    def _events(req: Request):
        after = req.arg("after")
        if after is None or after == "":
            return json_response({"last": app.events.last, "events": []})
        try:
            n = int(after)
        except ValueError:
            n = -1
        return json_response(app.events.wait(n, 25.0))

    @router.post("/api/v1/app/client")
    def client_state(req: Request):
        # 画面の状態の知らせ（タブを閉じた・凍結された・戻った）。自動の終了に使います
        body = req.json() or {}
        client = str(body.get("client") or "")[:64]
        state = body.get("state")
        ae = app.services.get("auto_exit")
        if ae is not None and client and state in ("closed", "frozen", "active"):
            ae.set_state(client, state)
        return json_response({"ok": True})

    @router.post("/api/v1/app/launch-url")
    def launch_url(req: Request):
        """別のブラウザで開くための、起動コード付きの URL（v1.7.2）。

        起動コードは 1 回だけ・60 秒間使えます（S3）。この要求は、本ツールの画面（Cookie と CSRF のヘッダーがある）からだけ
        受け付けるため、URL を知ることができるのは、すでに画面を開いている利用者だけです。
        """
        from .tutorial_api import same_host
        return json_response({"url": same_host(app.security.launch_url(), req.header("host")), "expires_in": 60})

    @router.post("/api/v1/app/shutdown")
    def shutdown(req: Request):
        body = req.json()
        jobs = app.services.get("jobs")
        if jobs is not None and not body.get("confirm"):
            running = jobs.running_job_names()
            if running:
                return json_response({"confirm_required": True, "running": running}, 409)
        threading.Timer(0.3, app.request_shutdown).start()
        return json_response({"ok": True})
