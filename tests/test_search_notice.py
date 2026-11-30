"""検索の終了のお知らせの文（2026-11-30）。"""

import unittest

from finfet_abs.search.engine import finish_message


class FinishMessageTest(unittest.TestCase):
    def test_messages(self) -> None:
        self.assertEqual(finish_message("completed", 12, 100, 0, False, 1500), ("ok", "検索が終了しました（一致 12 件・1.5 秒）"))
        self.assertEqual(finish_message("completed", 0, 250, 0, False, 0)[0], "warn")
        self.assertIn("一覧した Blob 250 件", finish_message("completed", 0, 250, 0, False, 0)[1])
        self.assertIn("一覧の範囲に Blob がありません", finish_message("completed", 0, 0, 0, False, 0)[1])
        self.assertIn("上限の 300,000 件", finish_message("completed", 300000, 400000, 0, True, 0)[1])
        self.assertIn("1 件の接続先でエラー", finish_message("completed", 3, 10, 1, False, 0)[1])
        self.assertEqual(finish_message("cancelled", 5, 10, 0, False, 0)[0], "info")
        self.assertEqual(finish_message("failed", 0, 0, 2, False, 0)[0], "error")


if __name__ == "__main__":
    unittest.main()
