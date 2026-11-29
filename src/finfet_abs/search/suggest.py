"""変数の値の候補（[Azure から候補を取得]。v1.8.0 で作り直し。依頼者の依頼 2026-11-29）。

以前は、パスパターンの範囲の一覧を名前の順に最大 20 回（最大 10 万件）取得し、その中から値を取り出していました。
Blob が多いと、名前の順で先頭の一部しか確認できず、長い時間待っても候補が見つからないことがありました。

ここでは、パスパターンを「/」で階層（区切り）に分け、変数がある階層まで、階層の名前だけ（delimiter の一覧）をたどります。
- 変数より前の階層は、その階層のパターン（ほかの変数の指定を含む）に一致する名前だけをたどります。
  一致する名前が多いときは、先頭・末尾を含む等間隔の見本（per_level 件）だけをたどります
- 変数のある階層では、名前の一覧から、その階層のパターンに一致するものの変数の部分を値にします
- 1 回の要求は、階層の名前（最大 5,000 件）だけなので、Blob の件数によらず短い時間で終わります

パスパターンを階層に分けられない場合（変数より前の階層の正規表現が「/」に一致しうる場合など）は、None を返します
（呼び出し側は、以前の方法で取り出します）。
"""

from __future__ import annotations

import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from dataclasses import dataclass
from typing import Callable

from .pattern import CompiledPath, PatternError, Token, tokenize

_META = set(".^$*+?()[]{}|\\")


@dataclass
class Segment:
    """パスパターンの 1 つの区切り（「/」から「/」まで）。levels は、その区切りが占めるパスの階層の数
    （日時の変数の書式に「/」があると 2 以上）。literal は、変数も正規表現の記号もない場合のその文字列。"""

    source: str
    levels: int
    literal: str | None
    names: list[str]
    unsafe: bool = False  # 「/」に一致しうる正規表現を含む（何階層にわたるか決まりません）
    compiled: CompiledPath | None = None


def _scan_re(text: str) -> tuple[list[int], list[int]]:
    """正規表現の部分の、区切りの「/」の位置の一覧と、「/」に一致しうる部分の位置の一覧。"""
    cuts: list[int] = []
    unsafe: list[int] = []
    depth = 0
    i = 0
    n = len(text)
    while i < n:
        c = text[i]
        if c == "\\" and i + 1 < n:
            if text[i + 1] in "sSWD":
                unsafe.append(i)
            i += 2
            continue
        if c == "[":
            j = i + 1
            neg = j < n and text[j] == "^"
            if neg:
                j += 1
            if j < n and text[j] == "]":
                j += 1
            body_start = j
            while j < n and text[j] != "]":
                j += 2 if text[j] == "\\" else 1
            body = text[body_start:j]
            has_slash = "/" in body
            if neg != has_slash:  # [^/…] は「/」に一致しない。[^a] や [/a] は一致しうる
                unsafe.append(i)
            i = j + 1
            continue
        if c == "(":
            depth += 1
        elif c == ")":
            depth = max(0, depth - 1)
        elif c == ".":
            unsafe.append(i)
        elif c == "/":
            if depth == 0:
                cuts.append(i)
            else:
                unsafe.append(i)
        i += 1
    return cuts, unsafe


def _is_plain(piece: str) -> bool:
    """正規表現の記号を含まない（「\\.」のような記号の文字そのものの指定は可）。"""
    i = 0
    while i < len(piece):
        c = piece[i]
        if c == "\\":
            if i + 1 >= len(piece) or piece[i + 1].isalnum():
                return False
            i += 2
            continue
        if c in _META:
            return False
        i += 1
    return True


def split_segments(pattern: str) -> list[Segment] | None:
    """パスパターンを区切りに分けます。分けられなければ None。"""
    tokens, issues = tokenize(pattern)
    if issues:
        return None
    segs: list[Segment] = []
    src = ""
    levels = 1
    names: list[str] = []
    plain = True
    unsafe = False

    def close() -> None:
        nonlocal src, levels, names, plain, unsafe
        lit = re.sub(r"\\(.)", r"\1", src) if plain and not names else None
        segs.append(Segment(src, levels, lit, names, unsafe))
        src, levels, names, plain, unsafe = "", 1, [], True, False

    def add(piece: str, lo: int, hi: int, bad: list[int]) -> None:
        nonlocal src, plain, unsafe
        src += piece
        if not _is_plain(piece):
            plain = False
        if any(lo <= b < hi for b in bad):
            unsafe = True

    for t in tokens:
        if t.kind == "var":
            src += t.text
            names.append(t.name)
            if t.fmt:
                levels += t.fmt.count("/")
            continue
        cuts, bad = _scan_re(t.text)
        last = 0
        for c in cuts:
            add(t.text[last:c], last, c, bad)
            close()
            last = c + 1
        add(t.text[last:], last, len(t.text), bad)
    close()
    # 末尾の「/」で終わるパターンの、空の最後の区切りは除きます
    if len(segs) > 1 and segs[-1].source == "":
        segs.pop()
    return segs


def strip_inline_ignorecase(pattern: str) -> tuple[str, bool]:
    """「(?i:…)」（大文字・小文字を区別しない部分。既知の形式のリソース ID など）の囲みを外します。
    中に「|」がある場合は外しません。戻り値: (外したパスパターン, 外したか)。外した場合は、walk_values に
    ignore_case=True を渡し、大文字・小文字を区別せずにたどります（v1.8.2）。"""
    out = pattern
    changed = False
    start = 0
    while True:
        i = out.find("(?i:", start)
        if i < 0:
            break
        depth = 0
        j = i
        bar = False
        end = -1
        while j < len(out):
            c = out[j]
            if c == "\\":
                j += 2
                continue
            if out.startswith("{{", j):
                k = out.find("}}", j)
                j = k + 2 if k >= 0 else len(out)
                continue
            if c == "(":
                depth += 1
            elif c == ")":
                depth -= 1
                if depth == 0:
                    end = j
                    break
            elif c == "|" and depth == 1:
                bar = True
            j += 1
        if end < 0 or bar:
            start = i + 4
            continue
        out = out[:i] + out[i + 4:end] + out[end + 1:]
        changed = True
        start = i
    return out, changed


def _spread(items: list, k: int) -> list:
    if len(items) <= k:
        return items
    if k <= 1:
        return items[:1]
    step = (len(items) - 1) / (k - 1)
    return [items[round(i * step)] for i in range(k)]


def walk_values(backend, target, segments: list[Segment], name: str, compile_segment: Callable[[str], CompiledPath], *,
                per_level: int = 10, max_requests: int = 300, max_children: int = 5000, time_limit: float = 90.0,
                workers: int = 6, cancel: threading.Event | None = None, ignore_case: bool = False,
                progress: Callable[[dict], None] | None = None,
                connection: Callable[[], object] | None = None) -> dict | None:
    """階層をたどって、変数 name の値を集めます。たどれない場合は None。

    戻り値: values（並べた値）、complete（すべての階層を確認したか）、requests、levels（たどった階層の数）

    ignore_case: 大文字・小文字を区別しません。文字だけの区切りも、名前の一覧を取得して照らします
    （区切りの文字をそのままパスにつなぐと、大文字・小文字が違う場合に見つからないため）。compile_segment も、
    大文字・小文字を区別しないで照らすものを渡します
    """
    idx = next((i for i, sg in enumerate(segments) if name in sg.names), None)
    if idx is None:
        return None
    # 変数より前の区切りが「/」に一致しうる場合は、階層がずれるため、たどれません
    # （変数のある区切りでは、階層の名前のうち「/」を含まないものだけを見ます）
    if any(sg.unsafe for sg in segments[:idx]):
        return None
    try:
        for sg in segments[:idx + 1]:
            if sg.literal is None or ignore_case:
                sg.compiled = compile_segment(sg.source)
    except PatternError:
        return None
    cancel = cancel or threading.Event()
    connection = connection or nullcontext
    progress = progress or (lambda d: None)
    started = time.monotonic()
    total_levels = sum(sg.levels for sg in segments[:idx + 1])
    state = {"requests": 0, "complete": True, "level": 0, "values": 0}
    values: dict[str, None] = {}
    lock = threading.Lock()

    def report() -> None:
        progress({"level": state["level"], "levels": total_levels, "requests": state["requests"], "values": len(values),
                  "complete": state["complete"]})

    def children(prefix: str) -> list[str]:
        if cancel.is_set():
            return []
        with lock:
            if state["requests"] >= max_requests or time.monotonic() - started > time_limit:
                state["complete"] = False
                return []
            state["requests"] += 1
        with connection():
            out = backend.walk_prefixes(target, prefix, limit=max_children)
        if len(out) >= max_children:
            state["complete"] = False
        return out

    # frontier: (パス, 区切りの始まりの位置)
    frontier: list[tuple[str, int]] = [("", 0)]
    level = 0
    with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        for i, sg in enumerate(segments[:idx + 1]):
            is_target = i == idx
            if sg.literal is not None and not is_target and not ignore_case:
                frontier = [(p + sg.literal + "/", len(p) + len(sg.literal) + 1) for p, _ in frontier]
                level += 1
                state["level"] = level
                continue
            starts = [(p, len(p)) for p, _ in frontier]
            frontier = starts
            for lv in range(sg.levels):
                last = lv == sg.levels - 1
                level += 1
                state["level"] = level
                report()
                lists = list(pool.map(lambda f: children(f[0]), frontier))
                if cancel.is_set():
                    raise Cancelled()
                nxt: list[tuple[str, int]] = []
                for (p, s0), kids in zip(frontier, lists):
                    for c in kids:
                        is_dir = c.endswith("/")
                        if is_target and last:
                            seg_text = p[s0:] + (c[:-1] if is_dir else c)
                            m = sg.compiled.match(seg_text) if sg.compiled else None
                            v = m.get(name) if m else None
                            if isinstance(v, str):
                                values[v] = None
                            continue
                        if not is_dir:
                            continue
                        if last:
                            seg_text = p[s0:] + c[:-1]
                            if sg.compiled is not None and sg.compiled.match(seg_text) is None:
                                continue
                        nxt.append((p + c, s0))
                if is_target and last:
                    break
                if len(nxt) > per_level:
                    state["complete"] = False
                    nxt = _spread(nxt, per_level)
                frontier = nxt
                if not frontier:
                    break
            if not frontier and not (is_target):
                break
    state["level"] = level
    report()
    return {"values": sorted(values), "complete": state["complete"], "requests": state["requests"], "levels": total_levels}


class Cancelled(Exception):
    pass


__all__ = ["Segment", "split_segments", "strip_inline_ignorecase", "walk_values", "Cancelled", "Token"]
