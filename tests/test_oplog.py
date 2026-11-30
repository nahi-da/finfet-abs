"""操作の記録・受け付けなかった要求の記録・画面のログ（2026-11-30）。"""

from __future__ import annotations

import logging
import unittest

from finfet_abs.core.logs import RedactingFilter
from finfet_abs.server.oplog import operation

from .helpers import Client, TempDirMixin, make_app


class _Capture(logging.Handler):
    def __init__(self) -> None:
        super().__init__(logging.DEBUG)
        self.records: list[logging.LogRecord] = []
        self.addFilter(RedactingFilter())

    def emit(self, record: logging.LogRecord) -> None:
        self.records.append(record)

    def lines(self, level: int = logging.DEBUG) -> list[str]:
        return [f"[{r.levelname}] [{r.category}] {r.getMessage()}" for r in self.records if r.levelno >= level]


class OperationTest(unittest.TestCase):
    def test_names(self) -> None:
        self.assertEqual(operation("POST", "/api/v1/jobs"), "ジョブの作成")
        self.assertEqual(operation("POST", "/api/v1/jobs/abc/actions/pause"), "ジョブの操作（pause。ジョブ abc）")
        self.assertEqual(operation("PUT", "/api/v1/settings"), "設定の保存")
        self.assertIsNone(operation("POST", "/api/v1/jobs/path-check"))  # 入力のたびに呼ぶ要求は記録しません
        self.assertIsNone(operation("GET", "/api/v1/jobs"))


class ApiLogTest(TempDirMixin):
    def setUp(self) -> None:
        super().setUp()
        self.app = make_app(self.tmp, demo=True)
        self.c = Client(self.app.build_wsgi())
        self.c.login(self.app.security)
        self.cap = _Capture()
        root = logging.getLogger()
        self._old = root.level
        root.setLevel(logging.DEBUG)
        root.addHandler(self.cap)

    def tearDown(self) -> None:
        logging.getLogger().removeHandler(self.cap)
        logging.getLogger().setLevel(self._old)
        self.app.stop()
        super().tearDown()

    def test_settings_and_rejected(self) -> None:
        self.assertEqual(self.c.put("/api/v1/settings", {"changes": {"ui.activity_popups": False}}).status, 200)
        r = self.c.put("/api/v1/settings", {"changes": {"search.max_results": -5}})
        self.assertEqual(r.status, 400)
        lines = self.cap.lines(logging.INFO)
        self.assertTrue(any("操作: 設定の保存" in x for x in lines), lines)
        self.assertTrue(any("設定を変更しました: ui.activity_popups" in x for x in lines), lines)
        self.assertTrue(any("「設定の保存」を受け付けませんでした（400" in x for x in lines), lines)

    def test_client_log(self) -> None:
        r = self.c.post("/api/v1/client-log", {"entries": [
            {"level": "info", "message": "押せない状態のボタンが押されました: [キューに追加]", "page": "/searches/x"},
            {"level": "error", "message": "画面のエラー: sig=REDACTED_TEST 改行\nあり", "page": "/"},
            "not-a-dict",
        ]})
        self.assertEqual(r.json()["written"], 2)
        lines = [x for x in self.cap.lines() if "[ui]" in x]
        self.assertTrue(any("[INFO] [ui] 押せない状態のボタンが押されました" in x and "ページ /searches/x" in x for x in lines), lines)
        err = [x for x in lines if "[ERROR]" in x][0]
        self.assertNotIn("REDACTED_TEST", err)  # 伏せ字
        self.assertNotIn("\n", err)


if __name__ == "__main__":
    unittest.main()
