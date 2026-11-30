"""更新の確認（2026-12-01）。"""

from __future__ import annotations

import json
import tempfile
import time
import unittest
from pathlib import Path

import requests

from finfet_abs.core.update import RELEASES_URL, UpdateChecker, parse_version

from .helpers import Client, make_app


class FakeResponse:
    def __init__(self, status: int, body, headers: dict | None = None) -> None:
        self.status_code = status
        self._body = body
        self.headers = headers or {}

    def json(self):
        if isinstance(self._body, str):
            return json.loads(self._body)
        return self._body


class FakeSession:
    def __init__(self, result) -> None:
        self.result = result
        self.calls: list[tuple[str, dict]] = []

    def get(self, url, headers=None, timeout=None, allow_redirects=True):
        self.calls.append((url, headers or {}))
        if isinstance(self.result, BaseException):
            raise self.result
        return self.result


class Events:
    def __init__(self) -> None:
        self.items: list[tuple[str, dict]] = []

    def publish(self, type_, data=None):
        self.items.append((type_, data))
        return len(self.items)


def release(tag: str) -> FakeResponse:
    return FakeResponse(200, {"tag_name": tag, "html_url": f"https://github.com/nahi-da/finfet-abs/releases/tag/{tag}",
                              "published_at": "2026-12-01T00:00:00Z"})


def checker(result, current: str = "1.9.0") -> tuple[UpdateChecker, FakeSession, Events]:
    s, ev = FakeSession(result), Events()
    return UpdateChecker(current=current, session=lambda: s, events=ev, url="https://api.example.test/latest"), s, ev


class UpdateCheckerTest(unittest.TestCase):
    def test_parse_version(self) -> None:
        self.assertEqual(parse_version("v1.10.0"), (1, 10, 0))
        self.assertEqual(parse_version("1.9.0"), (1, 9, 0))
        self.assertIsNone(parse_version("v2.0.0-rc1"))
        self.assertIsNone(parse_version(None))

    def test_newer(self) -> None:
        c, s, ev = checker(release("v1.10.0"))
        st = c.check()
        self.assertTrue(st["ok"] and st["newer"])
        self.assertEqual(st["latest"], "v1.10.0")
        self.assertTrue(st["release_url"].endswith("/v1.10.0"))
        self.assertEqual(s.calls[0][1]["User-Agent"], "finfet-abs/1.9.0")
        self.assertEqual(len(ev.items), 1)
        typ, data = ev.items[0]
        self.assertEqual((typ, data["kind"], data["url"]), ("notify", "update", "/settings#update"))
        self.assertIn("v1.10.0", data["text"])
        # 同じ版は、起動している間に 1 回だけ知らせます
        c.check(manual=True)
        self.assertEqual(len(ev.items), 1)

    def test_same_or_older(self) -> None:
        for tag in ("v1.9.0", "v1.8.7"):
            c, _, ev = checker(release(tag))
            st = c.check()
            self.assertTrue(st["ok"])
            self.assertFalse(st["newer"])
            self.assertEqual(ev.items, [])

    def test_network_failures_are_silent(self) -> None:
        """接続できない場合（通信の制限など）は、お知らせを出さず、手動の確認のための理由だけを残します。"""
        cases = [
            (requests.exceptions.ProxyError("blocked"), "プロキシ"),
            (requests.exceptions.SSLError("cert"), "証明書"),
            (requests.exceptions.ConnectTimeout("t"), "応答"),
            (requests.exceptions.ConnectionError("refused"), "接続できませんでした"),
            (FakeResponse(403, "<html>blocked by proxy</html>"), "HTTP 403"),
            (FakeResponse(403, {}, {"X-RateLimit-Remaining": "0"}), "上限"),
            (FakeResponse(200, "<html>proxy login</html>"), "版の情報"),
            (FakeResponse(404, {}), "見つかりません"),
        ]
        for result, word in cases:
            with self.subTest(word=word):
                c, _, ev = checker(result)
                st = c.check()
                self.assertFalse(st["ok"])
                self.assertFalse(st["newer"])
                self.assertIn(word, st["message"])
                self.assertEqual(ev.items, [])

    def test_failure_keeps_known_latest(self) -> None:
        c, s, _ = checker(release("v1.10.0"))
        c.check()
        s.result = requests.exceptions.ConnectionError("x")
        st = c.check(manual=True)
        self.assertFalse(st["ok"])
        self.assertTrue(st["newer"])
        self.assertEqual(st["latest"], "v1.10.0")

    def test_untrusted_url_replaced(self) -> None:
        c, _, _ = checker(FakeResponse(200, {"tag_name": "v2.0.0", "html_url": "https://evil.example/x"}))
        self.assertEqual(c.check()["release_url"], RELEASES_URL)


class UpdateApiTest(unittest.TestCase):
    def setUp(self) -> None:
        from finfet_abs.services import setup_services
        self.app = make_app(Path(tempfile.mkdtemp()), demo=True)
        setup_services(self.app)
        self.addCleanup(self.app.stop)
        self.client = Client(self.app.build_wsgi())
        self.client.login(self.app.security)
        self.done: list[dict] = []
        self.app.events.subscribe(lambda ev: self.done.append(ev["data"]) if ev["type"] == "task.done" else None)

    def test_manual_check(self) -> None:
        upd = self.app.services["update"]
        fake = FakeSession(release("v9.0.0"))
        upd._session = lambda: fake
        r = self.client.post("/api/v1/update/check")
        self.assertEqual(r.status, 202, r.body)
        tid = r.json()["task_id"]
        end = time.time() + 10
        while time.time() < end and not any(d.get("id") == tid for d in self.done):
            time.sleep(0.05)
        st = self.client.get("/api/v1/update").json()
        self.assertTrue(st["ok"] and st["newer"])
        self.assertEqual(st["latest"], "v9.0.0")

    def test_status_and_setting(self) -> None:
        st = self.client.get("/api/v1/update").json()
        self.assertIsNone(st["checked_at"])
        self.assertEqual(st["releases_url"], RELEASES_URL)
        self.assertFalse(self.app.settings.get("update.check_on_startup"))  # テストでは止めています
        self.app.settings.update({"update.check_on_startup": True})
        self.assertTrue(self.app.settings.get("update.check_on_startup"))


if __name__ == "__main__":
    unittest.main()
