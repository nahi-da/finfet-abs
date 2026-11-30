"""更新の確認（2026-12-01）。

GitHub で公開している最新の版（Release）と、本ツールの版を比べます。
- 起動時に自動で確認し（設定 update.check_on_startup）、新しい版があれば、お知らせとポップアップで知らせます。
  GitHub に接続できない場合（インターネットに接続できない環境・組織のネットワークの制限など）は、ログに残すだけで、知らせません。
- 設定ページの [更新を確認] では、任意のときに確認し、接続できなかった理由も表示します。

送るのは、GitHub の API への GET の要求だけです（User-Agent に本ツールの名前と版を含みます）。
設定のプロキシ・追加の CA 証明書を使います。
"""

from __future__ import annotations

import logging
import os
import re
import threading
from datetime import datetime, timezone
from typing import Any, Callable

import requests

log = logging.getLogger(__name__)

REPO = "nahi-da/finfet-abs"
API_URL = f"https://api.github.com/repos/{REPO}/releases/latest"
RELEASES_URL = f"https://github.com/{REPO}/releases"
#: 確認用: 問い合わせ先の URL を変えます（テスト・画面の確認で、ローカルのサーバーを使うため）
URL_ENV = "FINFET_UPDATE_URL"
TIMEOUT = (5, 10)

_VERSION_RE = re.compile(r"v?(\d+)\.(\d+)\.(\d+)")


def parse_version(text: str | None) -> tuple[int, int, int] | None:
    """「v1.9.0」「1.9.0」を (1, 9, 0) にします。プレリリースなどの付いた版は None。"""
    m = _VERSION_RE.fullmatch((text or "").strip())
    return (int(m[1]), int(m[2]), int(m[3])) if m else None


def failure_message(exc: BaseException) -> str:
    """接続できなかった理由（画面に表示します。URL・プロキシの ID などは含めません）。"""
    if isinstance(exc, requests.exceptions.ProxyError):
        return ("プロキシ経由で GitHub（api.github.com）に接続できませんでした。設定の「ネットワーク」のプロキシの設定と、"
                "組織のネットワークで GitHub への通信が許可されているかを確認してください。")
    if isinstance(exc, requests.exceptions.SSLError):
        return ("GitHub との通信の証明書を検証できませんでした。通信を検査するプロキシを使用している場合は、"
                "設定の「追加の CA 証明書」を確認してください。")
    if isinstance(exc, requests.exceptions.Timeout):
        return "GitHub（api.github.com）から時間内に応答がありませんでした。しばらくしてから、もう一度確認してください。"
    return ("GitHub（api.github.com）に接続できませんでした。インターネットに接続できない環境か、"
            "組織のネットワークで GitHub への通信が許可されていない可能性があります。")


class UpdateChecker:
    """最新の版の確認と、その結果。"""

    def __init__(self, *, current: str, session: Callable[[], requests.Session], events=None,
                 url: str | None = None, now: Callable[[], datetime] | None = None) -> None:
        self.current = current
        self._session = session
        self._events = events
        self.url = url or os.environ.get(URL_ENV) or API_URL
        self._now = now or (lambda: datetime.now(timezone.utc))
        self._lock = threading.Lock()
        self._notified: set[str] = set()
        #: 最後の確認の結果（まだ確認していなければ checked_at が None）
        self.state: dict[str, Any] = {"checked_at": None, "ok": None, "latest": None, "newer": False,
                                      "release_url": RELEASES_URL, "published_at": None, "message": None}

    def status(self) -> dict:
        with self._lock:
            return {"current": self.current, "releases_url": RELEASES_URL, **self.state}

    def check(self, *, manual: bool = False) -> dict:
        """GitHub に問い合わせます。自動の確認（manual=False）で接続できなかった場合は、ログに残すだけです。"""
        kind = "手動" if manual else "起動時"
        try:
            result = self._fetch()
        except _Failure as f:
            log.info("更新を確認できませんでした（%s）: %s", kind, f.log_text)
            result = {"ok": False, "latest": None, "newer": False, "release_url": RELEASES_URL,
                      "published_at": None, "message": f.message}
        result["checked_at"] = self._now().isoformat(timespec="seconds")
        with self._lock:
            # 接続できなかった場合も、以前に分かった最新の版は残します
            if not result["ok"] and self.state.get("latest"):
                result.update(latest=self.state["latest"], newer=self.state["newer"],
                              release_url=self.state["release_url"], published_at=self.state["published_at"])
            self.state = result
        if result["ok"]:
            log.info("更新の確認（%s）: いまの版 %s、最新の版 %s%s", kind, self.current, result["latest"],
                     "（新しい版があります）" if result["newer"] else "")
            if result["newer"]:
                self._notify(result)
        return self.status()

    def _fetch(self) -> dict:
        headers = {"Accept": "application/vnd.github+json", "User-Agent": f"finfet-abs/{self.current}",
                   "X-GitHub-Api-Version": "2022-11-28"}
        try:
            r = self._session().get(self.url, headers=headers, timeout=TIMEOUT, allow_redirects=True)
        except requests.RequestException as exc:
            raise _Failure(failure_message(exc), type(exc).__name__) from None
        if r.status_code in (403, 429) and (r.headers.get("X-RateLimit-Remaining") == "0" or r.status_code == 429):
            raise _Failure("GitHub への要求の数が上限に達しました。1 時間ほどしてから、もう一度確認してください。",
                           f"HTTP {r.status_code}（要求の数の上限）")
        if r.status_code == 404:
            raise _Failure("公開されている版が見つかりませんでした。", "HTTP 404")
        if r.status_code != 200:
            raise _Failure(f"GitHub に接続できませんでした（HTTP {r.status_code}）。組織のネットワークで、"
                           "GitHub への通信が制限されている可能性があります。", f"HTTP {r.status_code}")
        try:
            data = r.json()
            tag = str(data["tag_name"])
        except (ValueError, KeyError, TypeError):
            # プロキシの案内のページ（HTML）などが返ってきた場合
            raise _Failure("GitHub から版の情報を取得できませんでした。組織のネットワークで、GitHub への通信が制限されている"
                           "可能性があります。", "応答が JSON ではない") from None
        latest, cur = parse_version(tag), parse_version(self.current)
        if latest is None:
            raise _Failure("GitHub から版の情報を取得できませんでした。", f"版の形式が不明: {tag[:40]!r}")
        url = str(data.get("html_url") or "")
        if not url.startswith(f"https://github.com/{REPO}/"):
            url = RELEASES_URL
        return {"ok": True, "latest": f"v{latest[0]}.{latest[1]}.{latest[2]}",
                "newer": cur is not None and latest > cur, "release_url": url,
                "published_at": data.get("published_at"), "message": None}

    def _notify(self, result: dict) -> None:
        """お知らせ（同じ版は、起動している間に 1 回だけ）。"""
        if self._events is None or result["latest"] in self._notified:
            return
        self._notified.add(result["latest"])
        self._events.publish("notify", {
            "level": "info", "kind": "update", "url": "/settings#update", "release_url": result["release_url"],
            "text": f"新しい版 {result['latest']} が公開されています（いまの版 v{self.current}）。",
        })

    def start_background(self) -> threading.Thread:
        """起動時の自動の確認（画面の表示を待たせないよう、別のスレッドで行います）。"""
        def run() -> None:
            try:
                self.check(manual=False)
            except Exception:  # noqa: BLE001
                log.warning("更新の確認でエラーが発生しました", exc_info=True)
        t = threading.Thread(target=run, name="update-check", daemon=True)
        t.start()
        return t


class _Failure(Exception):
    def __init__(self, message: str, log_text: str) -> None:
        super().__init__(message)
        self.message = message
        self.log_text = log_text
