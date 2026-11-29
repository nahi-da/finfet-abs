"""階層をたどって一覧の取得の範囲を狭くする処理（levelwalk。v1.8.3）。"""

from __future__ import annotations

import unittest
from datetime import datetime, timezone

from finfet_abs.search import levelwalk, prefix
from finfet_abs.search.pattern import CompileContext, compile_path

CTX = CompileContext(now_utc=datetime(2026, 11, 29, 3, 0, tzinfo=timezone.utc))
TODAY = {"type": "datetime", "path_timezone": "utc", "value": {"mode": "relative", "kind": "today"}}
ANY_DT = {"type": "datetime", "path_timezone": "utc", "value": {"mode": "any"}}
ANY = {"type": "string", "value": {"mode": "any"}}

NAMES = [f"vm-logs/{vm}/2026/{m}/{d}/app_2026{m}{d}{h}.log"
         for vm in ("web01", "web02", "db01") for m, d in (("11", "28"), ("11", "29")) for h in ("00", "01", "02")]
NAMES += ["vm-logs/readme.txt", "other/x/2026/11/29/app_2026112900.log"]


def tree(names: list[str]) -> dict[str, set[str]]:
    out: dict[str, set[str]] = {}
    for n in names:
        parts = n.split("/")
        for k in range(len(parts)):
            pre = "".join(p + "/" for p in parts[:k])
            out.setdefault(pre, set()).add(parts[k] + ("/" if k < len(parts) - 1 else ""))
    return out


def planner(pat: str, variables: dict, ignore_case: bool = False) -> levelwalk.Planner:
    relaxed = {n: (ANY_DT if d.get("type") == "datetime" else ANY) for n, d in variables.items()}
    return levelwalk.Planner(
        pat, lambda src: compile_path(src, variables, ignore_case=ignore_case, ctx=CTX, input_timezone="utc"),
        lambda t: compile_path(t, variables, ctx=CTX, input_timezone="utc").prefixes,
        lambda t: compile_path(t, relaxed, ctx=CTX, input_timezone="utc").prefixes, ignore_case=ignore_case)


class LevelWalkTest(unittest.TestCase):
    def run_walk(self, pat: str, variables: dict, names: list[str] = NAMES, ignore_case: bool = False, **kw):
        t = tree(names)
        calls: list[str] = []

        def walk(p: str) -> list[str]:
            calls.append(p)
            return sorted(t.get(p, set()))
        res = levelwalk.narrow(planner(pat, variables, ignore_case), walk, walk_limit=kw.pop("walk_limit", 5000), **kw)
        if res is not None and res.prefixes:
            # 不変条件: 一致するすべての名前は、いずれかの prefix で始まります
            full = compile_path(pat, variables, ignore_case=ignore_case, ctx=CTX, input_timezone="utc")
            for n in names:
                if full.match(n) is not None:
                    self.assertTrue(any(n.startswith(p) for p in res.prefixes), (n, res.prefixes))
        return res, calls

    def test_split_and_single(self) -> None:
        self.assertEqual(levelwalk.split_levels(r"a/{{v}}/[^/]+/(?:x/y)/b{2}/z"),
                         ["a/", "{{v}}/", "[^/]+/", "(?:x/y)/", "b{2}/", "z"])
        self.assertTrue(levelwalk.single_level(r"[^/]+"))
        self.assertTrue(levelwalk.single_level(r"web\d+"))
        self.assertFalse(levelwalk.single_level(r".*"))  # 「.」は「/」にも一致します
        self.assertFalse(levelwalk.single_level(r"(?:x/y)"))
        self.assertFalse(levelwalk.single_level(r"a|b"))

    def test_exact(self) -> None:
        self.assertEqual(prefix.exact("ab(?:c|d)"), ["abc", "abd"])
        self.assertIsNone(prefix.exact(r"ab\d"))
        self.assertIsNone(prefix.exact(r"ab[0-9]"))

    def test_any_variable_then_date(self) -> None:
        # VM が任意でも、今日の階層まで絞り込みます（要求は vm-logs/ の 1 回）
        pat = r"vm-logs/{{vm}}/{{dt=YYYY}}/{{dt=MM}}/{{dt=DD}}/app_{{dt=YYYYMMDDhh}}\.log"
        res, calls = self.run_walk(pat, {"vm": ANY, "dt": TODAY})
        self.assertEqual(calls, ["vm-logs/"])
        self.assertTrue(all("/2026/11/29/app_20261129" in p for p in res.prefixes), res.prefixes)
        self.assertEqual({p.split("/")[1] for p in res.prefixes}, {"web01", "web02", "db01"})

    def test_regex_level(self) -> None:
        res, _ = self.run_walk(r"vm-logs/web\d+/2026/11/29/.*", {})
        self.assertEqual(res.prefixes, ["vm-logs/web01/2026/11/29/", "vm-logs/web02/2026/11/29/"])

    def test_no_effect(self) -> None:
        # 後ろに値の決まる部分がなければ、たどりません（要求なし）
        for pat, v in ((r"vm-logs/{{vm}}/.*", {"vm": ANY}),
                       (r"vm-logs/{{vm}}/{{dt=YYYY}}/{{dt=MM}}/{{dt=DD}}/app_{{dt=YYYYMMDDhh}}\.log", {"vm": ANY, "dt": ANY_DT}),
                       # 値の決まる部分の手前に、決まらない階層が多く続く
                       (r"vm-logs/{{vm}}/[^/]+/[^/]+/[^/]+/app_{{dt=YYYYMMDD}}\d{2}\.log", {"vm": ANY, "dt": TODAY})):
            res, calls = self.run_walk(pat, v)
            self.assertIsNone(res, pat)
            self.assertEqual(calls, [], pat)

    def test_file_name_condition(self) -> None:
        # 最後の階層の先頭が、変数の条件（今日）で決まる場合はたどります
        res, calls = self.run_walk(r"vm-logs/{{vm}}/[^/]+/app_{{dt=YYYYMMDD}}\d{2}\.log", {"vm": ANY, "dt": TODAY},
                                   names=[f"vm-logs/{vm}/x/app_2026112{d}00.log" for vm in ("a", "b") for d in (8, 9)])
        self.assertEqual(res.prefixes, ["vm-logs/a/x/app_20261129", "vm-logs/b/x/app_20261129"])
        self.assertEqual(len(calls), 3)

    def test_no_match(self) -> None:
        res, _ = self.run_walk(r"vm-logs/zz\d+/2026/.*", {})
        self.assertEqual(res.prefixes, [])

    def test_limits(self) -> None:
        pat = r"vm-logs/{{vm}}/2026/11/29/.*"
        # 名前が多すぎる階層の手前で止めます
        res, _ = self.run_walk(pat, {"vm": ANY}, names=[f"vm-logs/v{i:03d}/2026/11/29/a" for i in range(40)])
        self.assertIsNone(res)
        # 一覧を最後まで取得できない階層の手前で止めます
        res, _ = self.run_walk(pat, {"vm": ANY}, walk_limit=3)
        self.assertIsNone(res)

    def test_ignore_case(self) -> None:
        names = ["Logs/WEB01/2026/11/29/a", "logs/web02/2026/11/29/b", "logs/web02/2026/11/28/c"]
        res, calls = self.run_walk(r"logs/{{vm}}/2026/11/29/.*", {"vm": ANY}, names=names, ignore_case=True)
        self.assertEqual(res.prefixes, ["Logs/WEB01/2026/11/29/", "logs/web02/2026/11/29/"])
        self.assertEqual(calls[0], "")

    def test_start_paths(self) -> None:
        # 大文字・小文字の表記を確かめた後の続き（start）
        names = ["r=/A/h=00/m=00/x", "r=/A/h=01/m=00/x", "r=/A/h=02/m=00/y"]
        p = planner(r"h={{dt=hh}}/m=00/x", {"dt": TODAY})
        t = tree(names)
        res = levelwalk.narrow(p, lambda q: sorted(t.get(q, set())), start=["r=/A/"], walk_limit=5000)
        self.assertEqual(res.prefixes, ["r=/A/h=00/m=00/x", "r=/A/h=01/m=00/x", "r=/A/h=02/m=00/x"])
        # 決まった名前のファイルだけが続く場合は、たどる効果がありません
        self.assertIsNone(levelwalk.narrow(planner(r"h={{dt=hh}}/x", {"dt": TODAY}), lambda q: [], start=["r=/A/"],
                                           walk_limit=5000))

    def test_plan(self) -> None:
        self.assertTrue(planner(r"vm-logs/{{vm}}/2026/.*", {"vm": ANY}).plan_walks())
        self.assertFalse(planner(r"vm-logs/{{vm}}/.*", {"vm": ANY}).plan_walks())
        self.assertFalse(planner(r"vm-logs/web01/2026/.*", {}).plan_walks())


if __name__ == "__main__":
    unittest.main()
