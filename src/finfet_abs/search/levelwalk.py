"""階層をたどって、一覧の取得の範囲（prefix）を狭くします（v1.8.3。依頼者の依頼 2026-11-29（4）の 3）。

prefix（7.3.3。prefix.py）は、パスパターンの先頭から値が決まる部分だけで求めます。任意の変数や `[^/]+`・`\\d+`
などの階層があると、そこで止まります。例えば `vm-logs/{{vm}}/{{dt=YYYY}}/{{dt=MM}}/{{dt=DD}}/…` で vm が任意なら、
日時を「今日」にしても `vm-logs/` の下をすべて取得します。

そこで、検索のときに、値が決まらない階層の名前を `/` の区切りごとの一覧（walk_prefixes）で取得し、その階層の
条件に合う名前を残してたどります。その後ろには、残りのパスパターンから求めた prefix（日時など）をつなぎます。
上の例では `vm-logs/web01/2026/11/29/`、`vm-logs/web02/2026/11/29/` … を取得します。

**効果がある場合だけ**たどります。値が決まらない階層の後ろで、次のどちらかに当たる場合です。

- 後ろの階層のうち 1 つ以上の名前が、要求なしで決まる（文字・値を指定した変数・日時の「今日」など）
- 最後の階層（ファイル名）の先頭が、変数の条件で決まる（例: `app_{{dt=YYYYMMDD}}` で日時が「今日」）。
  変数をすべて任意にしても決まる先頭（`app_` など）は数えません（同じフォルダーのファイルがみな同じ先頭なら、
  絞り込めないため）

当たらなければ、たどっても絞り込めないため、要求を増やさずに、これまでどおり取得します。また、値の決まる部分の
手前に、値が決まらない階層が MAX_GAP より多く続く場合も、たどりません（途中で名前が多すぎて止まると、要求が
むだになりやすいためです）。
また、次の場合はその階層の手前で止めます（検索の結果は変わりません。遅くなる場合を避けるためです）。

- 条件に合う名前の組み合わせが多い（MAX_PATHS を超える）
- 要求の回数が上限（MAX_REQUESTS）を超える
- 1 つの階層の名前を最後まで取得できない（walk_limit に達した。取りこぼさないため）
- 複数の階層にわたる部分（`.*`、`(?:/[^/]+)*` など）

不変条件（prefix.py と同じ）: パスパターンに一致するすべての Blob 名は、いずれかの prefix で始まります。
階層の名前は、パスパターンのその階層と同じ条件で照らし、条件に合うものをすべて残すため、この条件は保たれます。

大文字・小文字を区別しない検索（[大文字・小文字を区別しない]）では、prefix は大文字・小文字を区別するため、
大文字・小文字のある文字を含む階層もたどります（文字だけの階層も、実際の表記を一覧で確かめます）。
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import Callable

from . import prefix as prefixmod

#: たどった階層の名前の組み合わせの上限
MAX_PATHS = 32
#: たどるときの要求の上限
MAX_REQUESTS = 64
#: 値の決まる部分の手前の、値が決まらない階層の数の上限（これより多く続くときは、たどりません）
MAX_GAP = 2

_QUANT = set("*+?{")


@dataclass
class Walked:
    prefixes: list[str]
    requests: int
    levels: int  # 一覧でたどった階層の数
    miss: dict | None = None  # 一致する階層がなかった場所（prefixes が空のとき）: {level, at, seen, more}


def split_levels(pattern: str) -> list[str]:
    """パスパターンを、直下（かっこ・文字クラス・変数の外）の「/」ごとの階層に分けます。各階層は「/」で終わります
    （最後の階層は「/」で終わらないことがあります）。"""
    out: list[str] = []
    depth = 0
    in_class = False
    start = 0
    i = 0
    while i < len(pattern):
        c = pattern[i]
        if c == "\\":
            i += 2
            continue
        if not in_class and pattern.startswith("{{", i):
            k = pattern.find("}}", i)
            i = k + 2 if k >= 0 else len(pattern)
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
            out.append(pattern[start:i + 1])
            start = i + 1
        i += 1
    if start < len(pattern):
        out.append(pattern[start:])
    return out


def single_level(text: str) -> bool:
    """階層（末尾の「/」を除く）が、1 つの階層の名前だけに一致する形か。

    かっこの中に「/」がないこと（文字クラスの中の「/」はかまいません）、「.」（任意の文字。「/」にも一致します）が
    ないこと、直下の選択「|」がないこと（前後の階層まで含む選択になります）、量指定子で始まらないことを確かめます。
    `\\S` や `[^a]` も「/」に一致しますが、1 つの階層の名前に照らすだけなので、かまいません。
    """
    if not text or (text[0] in _QUANT and not text.startswith("{{")):
        return False
    depth = 0
    in_class = False
    i = 0
    while i < len(text):
        c = text[i]
        if c == "\\":
            i += 2
            continue
        if not in_class and text.startswith("{{", i):
            k = text.find("}}", i)
            i = k + 2 if k >= 0 else len(text)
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
        elif c == "/" or c == "." or (c == "|" and depth == 0):
            return False
        i += 1
    return True


def _cased(text: str) -> bool:
    return any(ch.lower() != ch.upper() for ch in text)


class Planner:
    """パスパターンの階層ごとに、値が決まるか・たどる効果があるかを調べます。

    - compile_level(text): 1 つの階層のパスパターンを、検索と同じ条件でコンパイルしたもの（source と match を持つもの）
    - compile_rest(text): 残りのパスパターンの prefix の一覧（大文字・小文字を区別して求めたもの）
    - compile_rest_relaxed(text): compile_rest と同じで、変数をすべて任意にしたもの（効果の判定に使います）
    """

    def __init__(self, pattern: str, compile_level: Callable[[str], object], compile_rest: Callable[[str], list[str]],
                 compile_rest_relaxed: Callable[[str], list[str]] | None = None, *, ignore_case: bool = False,
                 max_paths: int = MAX_PATHS) -> None:
        self.levels = split_levels(pattern.lstrip("/"))
        self.compile_level = compile_level
        self.compile_rest = compile_rest
        self.compile_rest_relaxed = compile_rest_relaxed
        self.ignore_case = ignore_case
        self.max_paths = max_paths
        self._exact: dict[int, list[str] | None] = {}
        self._rest: dict[int, list[str]] = {}
        self._matcher: dict[int, object] = {}

    def full(self, i: int) -> bool:
        """i 番目が、「/」で終わる 1 つの階層か。"""
        return i < len(self.levels) and self.levels[i].endswith("/") and single_level(self.levels[i][:-1])

    def matcher(self, i: int):
        if i not in self._matcher:
            try:
                self._matcher[i] = self.compile_level(self.levels[i][:-1])
            except Exception:  # noqa: BLE001
                self._matcher[i] = None
        return self._matcher[i]

    def exact(self, i: int) -> list[str] | None:
        """i 番目の階層の名前が要求なしで決まれば、その一覧。決まらなければ None。"""
        if i not in self._exact:
            m = self.matcher(i)
            vals = prefixmod.exact(m.source, self.max_paths) if m is not None else None
            if vals is not None and (any("/" in v or v == "" for v in vals) or
                                     (self.ignore_case and any(_cased(v) for v in vals))):
                vals = None
            self._exact[i] = vals
        return self._exact[i]

    def _prefixes(self, fn, i: int) -> list[str]:
        text = "".join(self.levels[i:])
        try:
            out = fn(text) if text else [""]
        except Exception:  # noqa: BLE001
            out = [""]
        if self.ignore_case:
            cut = []
            for p in out:
                k = next((n for n, ch in enumerate(p) if _cased(ch)), len(p))
                cut.append(p[:k])
            out = prefixmod.normalize(cut)
        return out

    def rest(self, i: int) -> list[str]:
        """i 番目からの残りのパスパターンの prefix。大文字・小文字を区別しない検索では、大文字・小文字のある文字の手前まで。"""
        if i not in self._rest:
            self._rest[i] = self._prefixes(self.compile_rest, i)
        return self._rest[i]

    def worth(self, i: int) -> bool:
        """i 番目（値が決まらない階層）をたどる効果があるか（モジュールの説明の「効果がある場合」）。

        i 番目から続く 1 つの階層の並びの後ろの位置 j で、残りの prefix が 1 つ以上の階層の名前を含む（「/」を含む）か、
        j が最後の階層で、その先頭が変数の条件で決まれば、効果があります。
        """
        j = i + 1
        gap = 1  # i 番目
        while j <= len(self.levels):
            r = self.rest(j)
            if any("/" in p for p in r):
                return True
            if j == len(self.levels) - 1 and not self.levels[j].endswith("/") and any(r):
                if self.compile_rest_relaxed is None:
                    return True
                return prefixmod.normalize(r) != prefixmod.normalize(self._prefixes(self.compile_rest_relaxed, j))
            if not self.full(j) or self.matcher(j) is None:
                return False
            if self.exact(j) is None:
                gap += 1
                if gap > MAX_GAP:
                    return False
            j += 1
        return False

    def plan_walks(self) -> bool:
        """要求なしで調べて、たどる階層があるか（検索のページの表示に使います）。"""
        i = 0
        n = 1
        while self.full(i) and self.matcher(i) is not None:
            ex = self.exact(i)
            if ex is None:
                return self.worth(i)
            n *= len(ex)
            if n > self.max_paths:
                return False
            i += 1
        return False


def narrow(planner: Planner, walk: Callable[[str], list[str]], *, start: list[str] | None = None, walk_limit: int,
           max_requests: int = MAX_REQUESTS, workers: int = 6) -> Walked | None:
    """階層をたどって prefix を求めます。たどる階層がなければ（効果がなければ）None。

    start: たどり始めるパス（既定は [""]。そのほかは「/」で終わるもの）。walk(prefix) は、prefix の直下の名前
    （「階層名/」または Blob 名。prefix からの相対）を返します（walk_limit 件で打ち切られます）。
    一致する階層がなければ、prefixes が空の結果を返します。
    """
    paths = list(start or [""])
    requests = 0
    walked = 0
    i = 0
    while planner.full(i):
        m = planner.matcher(i)
        if m is None:
            break
        ex = planner.exact(i)
        if ex is not None:
            nxt = [p + v + "/" for p in paths for v in ex]
            if len(nxt) > planner.max_paths:
                break
            paths = nxt
            i += 1
            continue
        if not planner.worth(i) or requests + len(paths) > max_requests:
            break
        with ThreadPoolExecutor(max_workers=max(1, min(workers, len(paths)))) as pool:
            lists = list(pool.map(walk, paths))
        requests += len(paths)
        if any(len(ch) >= walk_limit for ch in lists):
            break  # 一覧を最後まで取得できない階層は、条件に合う名前を取りこぼすおそれがあります
        nxt = sorted({p + ch for p, chs in zip(paths, lists) for ch in chs
                      if ch.endswith("/") and m.match(ch[:-1]) is not None})
        if not nxt:
            seen = sorted({ch for chs in lists for ch in chs if ch.endswith("/")})
            miss = {"level": planner.levels[i][:-1], "at": paths[0], "seen": seen[:5], "more": max(0, len(seen) - 5)}
            return Walked([], requests, walked + 1, miss)
        if len(nxt) > planner.max_paths:
            break
        paths = nxt
        walked += 1
        i += 1
    if walked == 0:
        return None
    rest = planner.rest(i)
    out = prefixmod.normalize([p + r for p in paths for r in rest])
    if len(out) > planner.max_paths:
        out = prefixmod.normalize(paths)
    return Walked(out, requests, walked)
