"""変数の値の候補（search/suggest.py。[Azure から候補を取得]）。"""

from __future__ import annotations

import unittest
from datetime import datetime, timezone

from finfet_abs.azure.backend import AccountRef, AuthRef, BlobInfo, ContainerRef
from finfet_abs.demo.memory import MemoryBackend
from finfet_abs.search import datetime_vars as dtv
from finfet_abs.search import suggest
from finfet_abs.search.pattern import CompileContext, compile_path

CTX = CompileContext(now_utc=datetime(2026, 11, 22, tzinfo=timezone.utc), local_zone=dtv.FixedZone(9))


class CountingBackend(MemoryBackend):
    def __init__(self) -> None:
        super().__init__()
        self.walks = 0
        self.pages = 0

    def walk_prefixes(self, *a, **kw):
        self.walks += 1
        return super().walk_prefixes(*a, **kw)

    def list_blobs_page(self, *a, **kw):
        self.pages += 1
        return super().list_blobs_page(*a, **kw)


def run(be, t, pattern, name, variables=None, **kw):
    variables = dict(variables or {})
    variables[name] = {"type": "string", "value": {"mode": "any"}}
    segs = suggest.split_segments(pattern)
    if segs is None:
        return None
    return suggest.walk_values(be, t, segs, name, lambda src: compile_path(src, variables, ctx=CTX), **kw)


class SplitTest(unittest.TestCase):
    def test_segments(self) -> None:
        segs = suggest.split_segments(r"vm-logs/{{vm}}/{{dt=YYYY/MM/DD}}/app_[^/]+\.log")
        self.assertEqual([s.source for s in segs], ["vm-logs", "{{vm}}", "{{dt=YYYY/MM/DD}}", r"app_[^/]+\.log"])
        self.assertEqual([s.levels for s in segs], [1, 1, 3, 1])
        self.assertEqual(segs[0].literal, "vm-logs")
        self.assertIsNone(segs[3].literal)
        self.assertEqual([s.unsafe for s in segs], [False, False, False, False])

    def test_escaped_literal_and_unsafe(self) -> None:
        segs = suggest.split_segments(r"a\.b/x.*/{{v}}/")
        self.assertEqual(segs[0].literal, "a.b")
        self.assertTrue(segs[1].unsafe)
        self.assertEqual(segs[-1].source, "{{v}}")
        # \d は記号（文字そのものではない）
        self.assertIsNone(suggest.split_segments(r"\d+/{{v}}")[0].literal)
        # 括弧の中の「/」は区切りにしない（「/」に一致しうる）
        self.assertTrue(suggest.split_segments(r"(a/b|c)/{{v}}")[0].unsafe)


class WalkTest(unittest.TestCase):
    def setUp(self) -> None:
        self.be = CountingBackend()
        blobs = []
        # VM が 40 台。名前の順で先頭の VM の Blob が非常に多い（以前の方法では、先頭の VM しか見つからなかった）
        for i in range(40):
            vm = f"vm{i:02d}"
            days = 28 if i == 0 else 2
            for d in range(1, days + 1):
                for h in range(24 if i == 0 else 1):
                    blobs.append(BlobInfo(f"vm-logs/{vm}/2026/11/{d:02d}/app_{h:02d}.log", size=1))
        for sub in ("s1", "s2"):
            for rg in ("rg-a", "rg-b") if sub == "s1" else ("rg-c",):
                blobs.append(BlobInfo(f"resourceId=/SUBSCRIPTIONS/{sub}/RESOURCEGROUPS/{rg}/y=2026/PT1H.json", size=1))
        self.be.add_blobs("stexample01", "c", blobs)
        self.t = ContainerRef(AccountRef("stexample01", "core.windows.net", AuthRef("account_key")), "c")

    def test_all_values_with_few_requests(self) -> None:
        r = run(self.be, self.t, r"vm-logs/{{vm}}/{{dt=YYYY/MM/DD}}/app_[^/]+\.log", "vm")
        self.assertEqual(r["values"], [f"vm{i:02d}" for i in range(40)])
        self.assertTrue(r["complete"])
        self.assertEqual(r["requests"], 1)  # 「vm-logs/」の下の名前だけ
        self.assertEqual(self.be.pages, 0)

    def test_values_after_other_variable(self) -> None:
        # rg は sub の下。sub は任意（すべての sub の下をたどります）
        r = run(self.be, self.t, r"resourceId=/SUBSCRIPTIONS/{{sub}}/RESOURCEGROUPS/{{rg}}/y={{dt=YYYY}}/PT1H\.json", "rg",
                {"sub": {"type": "string", "value": {"mode": "any"}}})
        self.assertEqual(r["values"], ["rg-a", "rg-b", "rg-c"])
        # sub の値を指定すると、その下だけ
        r = run(self.be, self.t, r"resourceId=/SUBSCRIPTIONS/{{sub}}/RESOURCEGROUPS/{{rg}}/y={{dt=YYYY}}/PT1H\.json", "rg",
                {"sub": {"type": "string", "value": {"mode": "one_of", "syntax": "wildcard", "values": [{"value": "s2", "enabled": True}]}}})
        self.assertEqual(r["values"], ["rg-c"])

    def test_value_in_file_name(self) -> None:
        r = run(self.be, self.t, r"vm-logs/vm05/{{dt=YYYY/MM/DD}}/app_{{h}}\.log", "h")
        self.assertEqual(r["values"], ["00"])

    def test_sampling_marks_incomplete(self) -> None:
        r = run(self.be, self.t, r"vm-logs/{{vm}}/{{dt=YYYY/MM/DD}}/app_{{h}}\.log", "h",
                {"vm": {"type": "string", "value": {"mode": "any"}}}, per_level=3)
        self.assertFalse(r["complete"])
        self.assertIn("00", r["values"])

    def test_unsafe_before_variable(self) -> None:
        self.assertIsNone(run(self.be, self.t, r"vm-logs/.*/{{h}}\.log", "h"))

    def test_request_limit(self) -> None:
        r = run(self.be, self.t, r"vm-logs/{{vm}}/{{dt=YYYY/MM/DD}}/app_{{h}}\.log", "h",
                {"vm": {"type": "string", "value": {"mode": "any"}}}, max_requests=3)
        self.assertFalse(r["complete"])
        self.assertLessEqual(r["requests"], 3)


class IgnoreCaseTest(unittest.TestCase):
    """「(?i:…)」の囲みと、大文字・小文字を区別しないたどり方（v1.8.2。既知の形式の入力の取得）。"""

    def test_strip(self) -> None:
        self.assertEqual(suggest.strip_inline_ignorecase(r"r=/(?i:subscriptions/{{sub}}/x)/y"), (r"r=/subscriptions/{{sub}}/x/y", True))
        self.assertEqual(suggest.strip_inline_ignorecase(r"a/(?i:x|y)/b"), (r"a/(?i:x|y)/b", False))
        self.assertEqual(suggest.strip_inline_ignorecase(r"(?i:a\)b)/c"), (r"a\)b/c", True))
        self.assertEqual(suggest.strip_inline_ignorecase("plain/{{v}}"), ("plain/{{v}}", False))

    def test_walk_ignore_case(self) -> None:
        be = CountingBackend()
        be.add_blobs("stexample01", "c", [BlobInfo(f"resourceId=/SUBSCRIPTIONS/s1/RESOURCEGROUPS/{rg}/PT1H.json", size=1)
                                          for rg in ("RG-A", "RG-B")])
        t = ContainerRef(AccountRef("stexample01", "core.windows.net", AuthRef("account_key")), "c")
        variables = {"sub": {"type": "string", "value": {"mode": "any"}}, "rg": {"type": "string", "value": {"mode": "any"}}}
        pat = "resourceId=/subscriptions/{{sub}}/resourceGroups/{{rg}}/PT1H\.json"
        segs = suggest.split_segments(pat)
        # 区別すると、文字の区切り（subscriptions）をそのままつなぐため見つかりません
        r = suggest.walk_values(be, t, segs, "rg", lambda src: compile_path(src, variables, ctx=CTX))
        self.assertEqual(r["values"], [])
        segs = suggest.split_segments(pat)
        r = suggest.walk_values(be, t, segs, "rg", lambda src: compile_path(src, variables, ctx=CTX, ignore_case=True), ignore_case=True)
        self.assertEqual(r["values"], ["RG-A", "RG-B"])

if __name__ == "__main__":
    unittest.main()
