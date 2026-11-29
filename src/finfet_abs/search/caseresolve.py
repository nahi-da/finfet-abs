"""大文字・小文字を区別しない部分（`(?i:…)`）の、実際の Blob 名の表記を求めます。

Azure Monitor などが書き出すログの `resourceId=` の後の部分は、リソースの種類や作られた時期によって
大文字・小文字が違います（すべて大文字のものと、`subscriptions/…/resourceGroups/…` のように
混ざったものがあります。実環境で確認）。既知の形式では、この部分を `(?i:…)` で書きます。

`(?i:…)` の部分は prefix で絞り込めないため（7.3.3）、そのままではコンテナー全体を取得します。そこで、
パスパターンが「文字そのもの」+「`(?i:…)`」で始まる場合は、検索のときに `/` の区切りごとの一覧（walk）で、
`(?i:…)` の中の階層を先頭から順にたどり、実際の Blob 名の表記を求めます（narrow）。求めた表記の後ろには、
残りのパスパターンから求めた prefix（日時など）をつなぎます。

v1.8.2 までは、`(?i:…)` の中の先頭の「文字そのもの」の階層だけをたどっていました（変数の階層で止まり、
例えば既知の形式でサブスクリプション ID を空欄にすると、`resourceId=/` までしか絞り込めませんでした）。
v1.8.3 からは、変数（値を指定したもの・任意のもの）や正規表現の階層も、その条件に合う名前を残してたどります。
パスパターン（正規表現）は変えず、prefix だけを求めます（変数の値の取り出しや照合は、これまでどおりです）。

不変条件（prefix.py と同じ）: パスパターンに一致するすべての Blob 名は、いずれかの prefix で始まります。
階層の名前は、パスパターンと同じ条件（大文字・小文字を区別しない）で照らし、条件に合う名前をすべて残すため、
この条件は保たれます。名前の数が上限を超える階層や、一覧を最後まで取得できない階層では、その手前で止めます。
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Callable

_META = set(".^$*+?{}[]\\|()")
_QUANT = set("*+?{")

#: 求めた表記の候補の上限（これを超える階層の手前で、たどるのをやめます）
MAX_CANDIDATES = 16
#: たどるときの要求の上限（これを超える階層の手前で、たどるのをやめます）
MAX_REQUESTS = 64


@dataclass
class CiHead:
    """パスパターンの先頭の、大文字・小文字を区別しない部分。"""

    head: str  # (?i: の前の文字そのもの（正規表現を外した文字列）
    start: int  # パスパターンの中の (?i: の位置
    end: int  # パスパターンの中の、(?i:…) の閉じかっこの次の位置


def _literal_run(text: str, i: int, stop: str = "") -> tuple[str, int]:
    """text[i:] の先頭から、文字そのものの部分を読みます。戻り値は (文字列, 読み終えた位置)。"""
    out = []
    while i < len(text):
        c = text[i]
        if c in stop:
            break
        if c == "\\":
            if i + 1 >= len(text) or text[i + 1].isalnum():
                break  # \d などは文字そのものではありません
            ch, nxt = text[i + 1], i + 2
        elif c in _META:
            break
        else:
            ch, nxt = c, i + 1
        if nxt < len(text) and text[nxt] in _QUANT and not text.startswith("{{", nxt):
            break  # 後ろに量指定子があれば、文字そのものではありません（「{{」は変数の始まり）
        out.append(ch)
        i = nxt
    return "".join(out), i


def _group_end(text: str, i: int) -> int | None:
    """text[i] が開きかっこのとき、対応する閉じかっこの次の位置。"""
    depth = 0
    in_class = False
    while i < len(text):
        c = text[i]
        if c == "\\":
            i += 2
            continue
        if in_class:
            if c == "]":
                in_class = False
        elif c == "[":
            in_class = True
        elif c == "(":
            depth += 1
        elif c == ")":
            depth -= 1
            if depth == 0:
                return i + 1
        i += 1
    return None


def _has_alternation(text: str) -> bool:
    """text の直下（かっこの外）に選択 | があるか。"""
    depth = 0
    in_class = False
    i = 0
    while i < len(text):
        c = text[i]
        if c == "\\":
            i += 2
            continue
        if in_class:
            if c == "]":
                in_class = False
        elif c == "[":
            in_class = True
        elif c == "(":
            depth += 1
        elif c == ")":
            depth -= 1
        elif c == "|" and depth == 0:
            return True
        i += 1
    return False


def find(pattern: str) -> CiHead | None:
    """パスパターンが「文字そのもの」+「(?i:…)」で始まれば、その位置を返します。なければ None。"""
    if pattern.startswith("/"):
        pattern = pattern[1:]
        offset = 1
    else:
        offset = 0
    head, i = _literal_run(pattern, 0)
    if not pattern.startswith("(?i:", i):
        return None
    end = _group_end(pattern, i)
    # パターン全体の選択や、(?i: の中の直下の選択があると、先頭が決まらないため扱いません
    if end is None or _has_alternation(pattern) or _has_alternation(pattern[i + 4:end - 1]):
        return None
    return CiHead(head, i + offset, end + offset)


@dataclass
class Narrowed:
    """narrow の結果。prefix は head + 各 path + 残りのパスパターン（rest）から求めた prefix です。"""

    head: str
    paths: list[str]  # (?i: の中の、たどった階層の実際の表記（head からの相対。「/」で終わる）
    rest: str  # たどった階層より後ろのパスパターン
    levels: int  # たどった階層の数
    requests: int
    miss: dict | None = None  # 一致する階層がなかった場所（paths が空のとき）: {level, at, seen}


def _split_levels(inner: str) -> list[str]:
    """(?i: の中を、直下の「/」ごとの階層に分けます（各階層は「/」で終わります。最後は「/」で終わらないことがあります）。"""
    out: list[str] = []
    depth = 0
    in_class = False
    start = 0
    i = 0
    while i < len(inner):
        c = inner[i]
        if c == "\\":
            i += 2
            continue
        if inner.startswith("{{", i) and not in_class:
            k = inner.find("}}", i)
            i = k + 2 if k >= 0 else len(inner)
            continue
        if in_class:
            if c == "]":
                in_class = False
        elif c == "[":
            in_class = True
        elif c == "(":
            depth += 1
        elif c == ")":
            depth -= 1
        elif c == "/" and depth == 0:
            out.append(inner[start:i + 1])
            start = i + 1
        i += 1
    if start < len(inner):
        out.append(inner[start:])
    return out


def _single_level(seg: str) -> bool:
    """階層（末尾の「/」を除く）が、1 つの階層の名前だけに一致するか（かっこの中に「/」がなく、量指定子で始まらない）。"""
    if not seg or seg[0] in _QUANT and not seg.startswith("{{"):
        return False
    depth = 0
    in_class = False
    i = 0
    while i < len(seg):
        c = seg[i]
        if c == "\\":
            i += 2
            continue
        if seg.startswith("{{", i) and not in_class:
            k = seg.find("}}", i)
            i = k + 2 if k >= 0 else len(seg)
            continue
        if in_class:
            if c == "]":
                in_class = False
        elif c == "[":
            in_class = True
        elif c == "(":
            depth += 1
        elif c == ")":
            depth -= 1
        elif c == "/":
            return False
        i += 1
    return True


def narrow(pattern: str, compile_level: Callable[[str], object], walk: Callable[[str], list[str]], *,
           walk_limit: int, max_candidates: int = MAX_CANDIDATES, max_requests: int = MAX_REQUESTS) -> Narrowed | None:
    """(?i: の中の階層を先頭からたどり、実際の表記を求めます。

    - compile_level(text): 1 つの階層のパスパターン（末尾の「/」を除く）を、大文字・小文字を区別せずにコンパイルした
      もの（match(name) が一致しなければ None を返すもの）。例外を出した階層の手前で止めます
    - walk(prefix): prefix の直下の名前（「階層名/」または Blob 名。prefix からの相対）。walk_limit 件で打ち切られます

    戻り値: 1 つも階層をたどれなかった場合は None。一致する階層がない（一致する Blob がない）場合は paths が空です。
    """
    found = find(pattern)
    if found is None:
        return None
    levels = _split_levels(pattern[found.start + 4:found.end - 1])
    paths = [""]
    done = 0
    requests = 0
    for seg in levels:
        if not seg.endswith("/") or not _single_level(seg[:-1]):
            break
        if requests + len(paths) > max_requests:
            break
        try:
            matcher = compile_level(seg[:-1])
        except Exception:  # noqa: BLE001
            break
        nxt: list[str] = []
        complete = True
        for c in paths:
            requests += 1
            children = walk(found.head + c)
            if len(children) >= walk_limit:
                complete = False  # 一覧を最後まで取得できない階層は、条件に合う名前を取りこぼすおそれがあります
                break
            nxt.extend(c + ch for ch in children if ch.endswith("/") and matcher.match(ch[:-1]) is not None)
        if not complete:
            break
        nxt = sorted(set(nxt))
        if not nxt:
            seen = sorted({ch for c in paths for ch in walk(found.head + c) if ch.endswith("/")})
            miss = {"level": seg[:-1], "at": found.head + paths[0], "seen": seen[:5], "more": max(0, len(seen) - 5)}
            return Narrowed(found.head, [], "", done + 1, requests, miss)
        if len(nxt) > max_candidates:
            break
        paths = nxt
        done += 1
    if done == 0:
        return None
    rest_inner = "".join(levels[done:])
    rest = (f"(?i:{rest_inner})" if rest_inner else "") + pattern[found.end:]
    return Narrowed(found.head, paths, rest, done, requests)
