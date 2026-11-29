"""タスクバーのアイコンの点滅（v1.8.6）: 点滅させるウィンドウの選び方。"""

import unittest

from finfet_abs.core import winflash


class FindTest(unittest.TestCase):
    def test_titles(self) -> None:
        titles = [(1, "ジョブ - FinFeT - Google Chrome"), (2, "● 検索 - FinFeT - 個人 - Microsoft​ Edge"),
                  (3, "nahi-da/finfet-abs - GitHub"), (4, "FinFeT"), (5, "FinFeTx - メモ帳"), (6, "設定 - FinFeT")]
        self.assertEqual(winflash.find_titles(titles, foreground=0), [1, 2, 4, 6])
        # 前面のウィンドウは点滅させません
        self.assertEqual(winflash.find_titles(titles, foreground=1), [2, 4, 6])


if __name__ == "__main__":
    unittest.main()
