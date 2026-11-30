"""Blob 名からパスパターンを作る（依頼者の依頼による機能。decisions.md）。

1. collect: コンテナーの Blob 名を集めます（すべて / 先頭から N 件 / 階層をたどって見本）。
2. infer: Blob 名を「/」の階層と、階層の中の数字・英字・記号の並びに分け、同じ形の Blob をまとめて、
   パスパターンの候補（日時の変数 `{{dt=…}}` を含む）を、件数の多い順に返します。
"""

from __future__ import annotations

import re
import threading
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime
from typing import Callable, Iterable

from ..azure.backend import ContainerRef
from .listing import covered_by_trial

#: 正規表現で文字として扱うために「\」を付ける文字（{ は {{ を避けるため）
_SPECIAL = set(".^$*+?{}[]\\|()")
_RUN = re.compile(r"\d+|[A-Za-z]+|[^\dA-Za-z]+")
_KEYS = {"y": "YYYY", "year": "YYYY", "m": None, "month": "MM", "d": "DD", "day": "DD", "h": "hh", "hour": "hh",
         "min": "mm", "minute": "mm", "s": "ss", "sec": "ss", "second": "ss"}
#: 階層の中の数字の並び（桁数）→ 日時の書式
_COMPACT = {8: ("YYYYMMDD", "%Y%m%d"), 10: ("YYYYMMDDhh", "%Y%m%d%H"), 12: ("YYYYMMDDhhmm", "%Y%m%d%H%M"),
            14: ("YYYYMMDDhhmmss", "%Y%m%d%H%M%S")}
_UNIT_OF = {"YYYY": "Y", "MM": "M", "DD": "D", "hh": "h", "mm": "m", "ss": "s"}
_ORDER = "YMDhms"
MAX_CHOICES = 4
#: 項目を選択肢の変数にする、値の種類の上限（値が繰り返し現れない場合）
MAX_SEG_CHOICES = 100
#: 数字だけの項目を選択肢の変数にする、値の種類の上限（値が繰り返し現れない場合。多ければ \d の形にします）
MAX_DIGIT_CHOICES = 20
#: 繰り返し現れる値（店舗コード・ホスト名・利用者 ID など）を選択肢の変数にする、値の種類の上限（2026-11-30）
MAX_REPEAT_CHOICES = 1000
#: 繰り返し現れる値と見なす、2 回以上現れる値の割合
REPEAT_SHARE = 0.8
MAX_CANDIDATES = 30


def escape(text: str) -> str:
    return "".join("\\" + c if c in _SPECIAL else c for c in text)


@dataclass
class Tok:
    kind: str  # lit（記号・区切り）/ num / word / date
    text: str
    fmt: str | None = None  # 日時の書式（YYYY、YYYYMMDD など）
    var: str | None = None  # 日時の変数の名前（dt、dt2…）


def _valid(text: str, pyfmt: str) -> datetime | None:
    try:
        return datetime.strptime(text, pyfmt)
    except ValueError:
        return None


def tokenize(name: str) -> list[Tok]:
    """Blob 名を、区切り・数字・英字の並びに分け、日時と見なせる数字に書式を付けます。"""
    toks: list[Tok] = []
    for m in _RUN.finditer(name):
        t = m.group(0)
        if t.isdigit():
            toks.append(Tok("num", t))
        elif t.isalpha() and t.isascii():
            toks.append(Tok("word", t))
        else:
            toks.append(Tok("lit", t))
    _mark_dates(toks)
    return toks


def _mark_dates(toks: list[Tok]) -> None:
    """日時の部分に書式と変数の名前を付けます。同じ単位がもう一度現れたら、別の日時（dt2…）にします。"""
    var_no = 1
    seen: set[str] = set()
    last_unit = ""

    def assign(tok: Tok, fmt: str) -> None:
        nonlocal var_no, seen, last_unit
        units = [_UNIT_OF[f] for f in re.findall(r"YYYY|MM|DD|hh|mm|ss", fmt)]
        if any(u in seen for u in units):
            var_no += 1
            seen = set()
        seen.update(units)
        last_unit = units[-1]
        tok.kind, tok.fmt, tok.var = "date", fmt, "dt" if var_no == 1 else f"dt{var_no}"

    for i, tok in enumerate(toks):
        if tok.kind != "num":
            continue
        n = tok.text
        prev_word = toks[i - 2].text.lower() if i >= 2 and toks[i - 1].text == "=" and toks[i - 2].kind == "word" else None
        if len(n) in _COMPACT and _valid(n, _COMPACT[len(n)][1]):
            assign(tok, _COMPACT[len(n)][0])
            continue
        if prev_word is None and _word_follows(toks, i):
            continue  # 英字が直後に続く数字（GUID の 12ab… など）は、キーのない日時と見なしません（2026-11-30）
        if len(n) == 6 and not last_unit and prev_word is None and 1970 <= int(n[:4]) <= 2100 and 1 <= int(n[4:]) <= 12:
            # 年月（202611）。日時より後の 6 桁は、時分秒の場合があるため見なしません（2026-11-30）
            assign(tok, "YYYYMM")
            continue
        if len(n) == 4 and 1970 <= int(n) <= 2100 and (prev_word in (None, "y", "year")):
            # すでに日時がある後の、キーのない 4 桁（api_20261130_2049.log の 2049 など）は、月が続く場合だけ年にします
            # （連番などを年と見なすと、名前ごとに形が変わり、候補が割れるため。2026-11-30 の Issue #86）
            if prev_word is None and last_unit and not _month_follows(toks, i):
                continue
            assign(tok, "YYYY")
            continue
        if len(n) != 2:
            continue
        v = int(n)
        if prev_word is not None and prev_word in _KEYS:
            fmt = _KEYS[prev_word]
            if prev_word == "m":  # m= は、時の後なら分、それ以外は月
                fmt = "mm" if last_unit in ("h", "m") else "MM"
            if fmt and _in_range(fmt, v):
                assign(tok, fmt)
            continue
        # key= のない 2 桁: 直前の日時の単位の次の単位と見なせれば日時
        if last_unit and last_unit in _ORDER[:-1]:
            nxt = _ORDER[_ORDER.index(last_unit) + 1]
            fmt = {"M": "MM", "D": "DD", "h": "hh", "m": "mm", "s": "ss"}[nxt]
            if _in_range(fmt, v) and _near_previous_date(toks, i):
                assign(tok, fmt)


def _word_follows(toks: list[Tok], i: int) -> bool:
    """toks[i] の直後に、区切りなしで英字が続くか。"""
    return i + 1 < len(toks) and toks[i + 1].kind == "word"


def _month_follows(toks: list[Tok], i: int) -> bool:
    """toks[i] の後に、区切り（2 文字以内）と月と見なせる 2 桁が続くか。"""
    return (i + 2 < len(toks) and toks[i + 1].kind == "lit" and len(toks[i + 1].text) <= 2
            and toks[i + 2].kind == "num" and len(toks[i + 2].text) == 2 and 1 <= int(toks[i + 2].text) <= 12)


def _near_previous_date(toks: list[Tok], i: int) -> bool:
    """直前の日時との間が、区切り（記号）1 つだけか。"""
    return i >= 2 and toks[i - 1].kind == "lit" and len(toks[i - 1].text) <= 2 and toks[i - 2].kind == "date"


def _in_range(fmt: str, v: int) -> bool:
    return {"MM": 1 <= v <= 12, "DD": 1 <= v <= 31, "hh": 0 <= v <= 23, "mm": 0 <= v <= 59, "ss": 0 <= v <= 59}.get(fmt, False)


def _split_segments(toks: list[Tok]) -> list[list[Tok]]:
    """トークンの並びを「/」の階層ごとに分けます（「/」を含む区切りのトークンは、「/」の前後で分けます）。"""
    segs: list[list[Tok]] = [[]]
    for t in toks:
        if t.kind == "lit" and "/" in t.text:
            parts = t.text.split("/")
            for k, p in enumerate(parts):
                if k:
                    segs.append([])
                if p:
                    segs[-1].append(Tok("lit", p))
        else:
            segs[-1].append(t)
    return segs


#: 階層の中で「項目」を区切る文字。ハイフンは名前の一部（vm-app-01 など）として扱うため、区切りにしません
_DELIM = re.compile(r"([_. ]+)")


def _parts(seg: list[Tok]) -> list[tuple]:
    """階層を、日時（D）・区切り（L）・項目（F）の並びにします。

    日時のトークンを目印にし、その間の文字を `_` `.` 空白で項目に分けます（例: `VM-APP01_監査_20261121.log` →
    F(VM-APP01) L(_) F(監査) L(_) D(YYYYMMDD) L(.) F(log)）。
    """
    out: list[tuple] = []
    buf: list[str] = []

    def flush() -> None:
        text = "".join(buf)
        buf.clear()
        for k, piece in enumerate(_DELIM.split(text)):
            if piece:
                out.append(("L", piece) if k % 2 else ("F", piece))

    for t in seg:
        if t.kind == "date":
            flush()
            out.append(("D", t.var, t.fmt, t.text))
        else:
            buf.append(t.text)
    flush()
    return out


def _seg_key(parts: list[tuple], last: bool) -> tuple:
    """まとめるためのキー: 日時は書式、区切りはその文字、項目は "F"。

    最後の階層（ファイル名）の拡張子（最後の「.」の後の項目）は値を含めます（a/*.csv と b/readme.md をまとめないため）。
    """
    key = []
    for i, p in enumerate(parts):
        if p[0] == "D":
            key.append(f"D:{p[1]}:{p[2]}")
        elif p[0] == "L":
            key.append("L:" + p[1])
        elif last and i == len(parts) - 1 and i > 0 and parts[i - 1][0] == "L" and parts[i - 1][1].endswith(".") \
                and len(p[1]) <= 5:
            key.append("E:" + p[1].lower())
        else:
            key.append("F")
    return tuple(key)


@dataclass
class FieldStat:
    """項目（日時・区切り以外の部分）の値の集計。"""
    values: dict[str, int] = field(default_factory=dict)
    overflow: bool = False  # 値の種類が MAX_REPEAT_CHOICES を超えた
    shapes: set = field(default_factory=set)  # 英字・数字の並びの形（2 種類まで）
    tokvals: list[set] = field(default_factory=list)  # 最初の形のときの並びごとの値
    prefix: str | None = None  # すべての値に共通の先頭
    suffix: str | None = None  # すべての値に共通の末尾
    minlen: int = 1 << 30  # 値の長さの最小
    digits: bool = True  # すべての値が数字だけか

    def add(self, text: str) -> None:
        if not self.overflow:
            self.values[text] = self.values.get(text, 0) + 1
            if len(self.values) > MAX_REPEAT_CHOICES:
                self.overflow = True
        self.prefix = text if self.prefix is None else _common_prefix(self.prefix, text)
        self.suffix = text if self.suffix is None else _common_suffix(self.suffix, text)
        self.minlen = min(self.minlen, len(text))
        self.digits = self.digits and text.isdigit()
        runs = _RUN.findall(text)
        shape = tuple("N" if r.isdigit() else "A" if r.isalpha() and r.isascii() else r for r in runs)
        if not self.shapes:
            self.tokvals = [set() for _ in runs]
        if len(self.shapes) < 2:
            self.shapes.add(shape)
        if len(self.shapes) == 1:
            for i, r in enumerate(runs):
                if len(self.tokvals[i]) <= MAX_CHOICES + 1:
                    self.tokvals[i].add(r)

    def repeated(self) -> bool:
        """値の多くが、2 回以上現れるか（店舗コード・ホスト名など。連番・GUID のように名前ごとに違う値ではない）。"""
        if self.overflow or not self.values:
            return False
        return sum(1 for n in self.values.values() if n >= 2) >= REPEAT_SHARE * len(self.values)

    def as_choice(self) -> bool:
        """選択肢の変数にするか（2026-11-30: 検索で値を選べるように、繰り返し現れる値は、種類が多くても選択肢にします）。"""
        if self.overflow:
            return False
        return len(self.values) <= (MAX_DIGIT_CHOICES if self.digits else MAX_SEG_CHOICES) or self.repeated()

    def merge(self, other: "FieldStat") -> None:
        """ほかのグループの同じ位置の集計を合わせます（似た形の候補をまとめるとき）。"""
        for text, n in other.values.items():
            self.add(text)
            if not self.overflow:
                self.values[text] += n - 1
        if other.overflow:
            self.overflow = True
            self.prefix = other.prefix if self.prefix is None else _common_prefix(self.prefix, other.prefix or "")
            self.suffix = other.suffix if self.suffix is None else _common_suffix(self.suffix, other.suffix or "")
            self.minlen = min(self.minlen, other.minlen)
            self.digits = self.digits and other.digits
            self.shapes |= other.shapes


def _common_prefix(a: str, b: str) -> str:
    n = 0
    while n < len(a) and n < len(b) and a[n] == b[n]:
        n += 1
    return a[:n]


@dataclass
class Group:
    key: tuple
    names: list[str] = field(default_factory=list)
    sizes: list[int] = field(default_factory=list)
    stats: list = field(default_factory=list)  # 階層ごと・部分ごとの集計（F は FieldStat、D・L は None）
    dates: list[datetime] = field(default_factory=list)  # 日時の変数 dt の値
    dates_merged: list[datetime] = field(default_factory=list)  # dt と、dt2 以降を合わせた値
    conflict: set = field(default_factory=set)  # dt と値が食い違うことがある日時の変数（dt2 など）


def _date_parts(toks: list[Tok]) -> dict[str, dict[str, int]]:
    """日時の変数ごとの単位の値（{"dt": {"Y": 2026, "M": 11, ...}, "dt2": {...}}）。"""
    out: dict[str, dict[str, int]] = {}
    for t in toks:
        if t.kind == "date":
            parts = out.setdefault(t.var or "dt", {})
            pos = 0
            for f in re.findall(r"YYYY|MM|DD|hh|mm|ss", t.fmt or ""):
                ln = 4 if f == "YYYY" else 2
                parts[_UNIT_OF[f]] = int(t.text[pos:pos + ln])
                pos += ln
    return out


def _to_datetime(parts: dict[str, int] | None) -> datetime | None:
    if not parts or parts.get("Y") is None:
        return None
    try:
        return datetime(parts["Y"], parts.get("M", 1), parts.get("D", 1), parts.get("h", 0), parts.get("m", 0), parts.get("s", 0))
    except ValueError:
        return None


def _date_of(toks: list[Tok]) -> datetime | None:
    return _to_datetime(_date_parts(toks).get("dt"))


def infer(items: Iterable[tuple[str, int | None]], *, max_candidates: int = MAX_CANDIDATES) -> list[dict]:
    """Blob 名（と大きさ）から、パスパターンの候補を件数の多い順に返します。

    候補: pattern、count、bytes、examples、first・last（日時の変数 dt の最小・最大）、variables（変数の定義。
    選択肢の変数は {"type": "choice", "value": {"options": [...], "selected": [...]}}、日時は {"type": "datetime"}）
    """
    groups: dict[tuple, Group] = {}
    for name, size in items:
        toks = tokenize(name)
        segs = [_parts(s) for s in _split_segments(toks)]
        key = tuple(_seg_key(p, i == len(segs) - 1) for i, p in enumerate(segs))
        g = groups.get(key)
        if g is None:
            g = groups[key] = Group(key, stats=[[FieldStat() if k == "F" or k.startswith(("E:", "D:")) else None for k in sk]
                                                for sk in key])
        g.names.append(name)
        g.sizes.append(size or 0)
        for parts, st in zip(segs, g.stats):
            for p, s in zip(parts, st):
                if s is not None:
                    s.add(p[3] if p[0] == "D" else p[1])
        dparts = _date_parts(toks)
        base = dparts.get("dt")
        d = _to_datetime(base)
        if d is not None:
            g.dates.append(d)
        if len(dparts) > 1:
            # 同じ日時を 2 回書いた名前（2026/11/21/app_2026112109.log）は、値が食い違わなければ 1 つの dt にします
            comb = dict(base or {})
            for var, p in dparts.items():
                if var == "dt":
                    continue
                if base is None or any(base[u] != v for u, v in p.items() if u in base):
                    g.conflict.add(var)
                comb.update({u: v for u, v in p.items() if u not in comb})
            dm = _to_datetime(comb)
            if dm is not None:
                g.dates_merged.append(dm)
    merged: dict[str, dict] = {}
    for g in _merge_similar(list(groups.values())):
        pat, variables = _pattern_of(g)
        extra = [v for v in variables if v != "dt" and variables[v].get("type") == "datetime"]
        same = [v for v in extra if v not in g.conflict] if "dt" in variables else []
        for v in same:
            pat = pat.replace("{{" + v + "=", "{{dt=")
            del variables[v]
        if same and len(same) == len(extra) and len(g.dates_merged) == len(g.dates):
            g.dates = g.dates_merged
        c = merged.get(pat)
        if c is None:
            c = merged[pat] = {"pattern": pat, "count": 0, "bytes": 0, "examples": [], "first": None, "last": None,
                               "variables": variables}
        else:
            for vn, vd in variables.items():
                old = c["variables"].get(vn)
                if old and old.get("type") == "choice" and vd.get("type") == "choice":
                    opts = sorted(set(old["value"]["options"]) | set(vd["value"]["options"]), key=_natural)
                    old["value"] = {"options": opts, "selected": list(opts)}
        c["count"] += len(g.names)
        c["bytes"] += sum(g.sizes)
        for n in g.names[:3]:
            if len(c["examples"]) < 3:
                c["examples"].append(n)
        if g.dates:
            lo, hi = min(g.dates), max(g.dates)
            c["first"] = lo if c["first"] is None else min(c["first"], lo)
            c["last"] = hi if c["last"] is None else max(c["last"], hi)
    out = sorted(merged.values(), key=lambda c: (-c["count"], c["pattern"]))[:max_candidates]
    for c in out:
        c["first"] = c["first"].isoformat() if c["first"] else None
        c["last"] = c["last"].isoformat() if c["last"] else None
    return out


#: ファイル名の末尾をまとめた部分のキー（_pattern_of で選択肢の変数にします）
TAIL = "T"


def _tail_texts(keys: tuple, stats: list) -> set[str] | None:
    """末尾の部分（キーと集計の並び）の文字の組み合わせ。多すぎる・値が分からない場合は None。"""
    out = {""}
    for k, s in zip(keys, stats):
        if k.startswith("L:"):
            vals = [k[2:]]
        elif s is None or not s.as_choice():
            return None  # 値が分からない・連番（数字だけで種類が多い）の項目は、選択肢にしません
        else:
            vals = list(s.values)
        out = {a + b for a in out for b in vals}
        if len(out) > MAX_SEG_CHOICES:
            return None
    return out


def _merge_similar(groups: list[Group]) -> list[Group]:
    """階層の数・最後の階層より前の形・ファイル名の最初の日時までの形が同じグループを、1 つにまとめます（2026-11-30。Issue #86）。

    違いのある末尾（拡張子・追加の項目・.gz など）は、末尾の全体を値にした 1 つの項目（TAIL）にします。
    末尾の種類が多すぎる場合・末尾が空になるグループがある場合は、まとめません。
    """
    clusters: dict[tuple, list[Group]] = {}
    for g in groups:
        last = g.key[-1]
        d = next((i for i, k in enumerate(last) if k.startswith("D:")), None)
        ck = (g.key[:-1], last[:d + 1]) if d is not None else ("solo", id(g))
        clusters.setdefault(ck, []).append(g)
    out: list[Group] = []
    for ck, gs in clusters.items():
        if len(gs) == 1 or ck[0] == "solo":
            out.extend(gs)
            continue
        h = len(ck[1])
        texts: set[str] = set()
        ok = True
        for g in gs:
            t = _tail_texts(g.key[-1][h:], g.stats[-1][h:])
            if t is None or "" in t:
                ok = False
                break
            texts |= t
            if len(texts) > MAX_SEG_CHOICES:
                ok = False
                break
        if not ok:
            out.extend(gs)
            continue
        base = max(gs, key=lambda x: len(x.names))
        key = base.key[:-1] + (ck[1] + (TAIL,),)
        stats: list = []
        for si in range(len(key)):
            n = len(key[si]) - (1 if si == len(key) - 1 else 0)
            row = []
            for pi in range(n):
                if base.stats[si][pi] is None:
                    row.append(None)
                    continue
                st = FieldStat()
                for g in gs:
                    st.merge(g.stats[si][pi])
                row.append(st)
            stats.append(row)
        tail = FieldStat()
        for t in sorted(texts):
            tail.add(t)
        stats[-1].append(tail)
        m = Group(key, stats=stats)
        for g in gs:
            m.names.extend(g.names)
            m.sizes.extend(g.sizes)
            m.dates.extend(g.dates)
            m.conflict |= g.conflict
        # dt と dt2 以降を合わせた値は、すべてのグループで求めた場合だけ使います
        if all(len(g.dates_merged) == len(g.dates) for g in gs):
            for g in gs:
                m.dates_merged.extend(g.dates_merged)
        out.append(m)
    return out


def _natural(s: str):
    """自然な順（web2 が web10 より前）の比較キー。"""
    return [(0, int(p), "") if p.isdigit() else (1, 0, p.lower()) for p in re.findall(r"\d+|\D+", s)]


def _tokens_pattern(shape: tuple, vals: list[set]) -> str:
    """英字・数字の並びの形から、正規表現を作ります（種類の多い項目に使います）。"""
    parts: list[str] = []
    for key, vs in zip(shape, vals):
        if key in ("N", "A"):
            if len(vs) == 1:
                parts.append(escape(next(iter(vs))))
            elif key == "N":
                lens = {len(v) for v in vs}
                parts.append(f"\\d{{{lens.pop()}}}" if len(lens) == 1 else "\\d+")
            else:
                parts.append("[A-Za-z]+")
        else:
            parts.append(escape(key))
    return "".join(parts)


def _pattern_of(g: Group) -> tuple[str, dict]:
    """グループのパスパターンと、変数の定義。"""
    segs_out: list[str] = []
    variables: dict[str, dict] = {}
    n_choice = 0
    prev_lit = None  # 直前の階層が 1 種類の値の 1 項目だけのとき、その文字（選択肢の変数の表示名に使います）
    lits: list[str] = []  # これまでの、1 種類の値だけの階層の文字（Azure のリソース ID の形かを調べます）
    for sk, st in zip(g.key, g.stats):
        prev, prev_lit = prev_lit, None
        whole = len(sk) == 1  # 階層の全体が 1 つの項目
        out: list[str] = []
        seg_lit: str | None = ""  # 階層の全体が文字だけなら、その文字
        for k, s in zip(sk, st):
            lit_part = k[2:] if k.startswith("L:") else None
            if k.startswith("D:"):
                seg_lit = None
                _, var, fmt = k.split(":")
                out.append("{{" + f"{var}={fmt}" + "}}")
                variables.setdefault(var, {"type": "datetime"})
                continue
            if lit_part is not None:
                out.append(escape(lit_part))
                if seg_lit is not None:
                    seg_lit += lit_part
                continue
            vals = list(s.values)
            if k == TAIL and not s.overflow:
                # まとめた末尾（.log・.log.gz・_retry.log など）: 共通の先頭の区切り（「.」など）は文字にし、残りを選択肢にします
                seg_lit = None
                pre = _cut_prefix(s.prefix or "")
                core = [v[len(pre):] for v in vals]
                if any(c == "" for c in core):
                    pre, core = "", vals
                n_choice += 1
                name = _choice_name("", n_choice, variables)
                opts = sorted(set(core), key=_natural)
                variables[name] = {"type": "choice", "label": "ファイル名の末尾",
                                   "value": {"options": opts, "selected": list(opts)}}
                out.append(escape(pre) + "{{" + name + "}}")
                continue
            if not s.overflow and len(vals) == 1:
                out.append(escape(vals[0]))
                if seg_lit is not None:
                    seg_lit += vals[0]
                if whole:
                    prev_lit = vals[0]
                continue
            seg_lit = None
            if s.digits and not s.as_choice():
                # 数字だけの項目で、名前ごとに違う値（連番など）は \d の形にします
                lens = {len(v) for v in vals}
                out.append(f"\\d{{{lens.pop()}}}" if len(lens) == 1 and not s.overflow else "\\d+")
                continue
            if s.as_choice():
                # 値の種類が少ない項目・繰り返し現れる値の項目は、項目の全体を選択肢の変数にします（名前の途中の違う部分だけを選択肢にしません）。
                # 共通の先頭が「vm=」の形なら、その部分は文字として残し、変数の名前にします
                pre = _cut_key(s.prefix or "")
                core = [v[len(pre):] for v in vals]
                if any(c == "" for c in core):
                    pre, core = "", vals
                n_choice += 1
                az = _azure_part(prev, lits) if whole and not pre else None
                if az and az[0] not in variables:
                    name = az[0]
                else:
                    name = _choice_name(pre, n_choice, variables)
                opts = sorted(set(core), key=_natural)
                variables[name] = {"type": "choice", "value": {"options": opts, "selected": list(opts)}}
                if az:
                    variables[name]["label"] = az[1]
                elif whole and not pre and prev and len(prev) <= 32 and "=" not in prev:
                    variables[name]["label"] = prev
                out.append(escape(pre) + "{{" + name + "}}")
                continue
            if len(s.shapes) == 1:
                out.append(_tokens_pattern(next(iter(s.shapes)), s.tokvals))
            else:
                # 種類が多く、形もそろわない項目: 共通の先頭・末尾（区切りの文字まで）は文字として残します
                pre, suf = _cut_prefix(s.prefix or ""), _cut_suffix(s.suffix or "")
                if len(pre) + len(suf) >= s.minlen:
                    pre, suf = "", ""
                out.append(escape(pre) + "[^/]+" + escape(suf))
        segs_out.append("".join(out))
        lits.append(seg_lit if seg_lit is not None else "/")  # 文字だけでない階層（「/」は階層の名前にならないため、印に使います）
    return "/".join(segs_out), variables


def _common_suffix(a: str, b: str) -> str:
    n = 0
    while n < len(a) and n < len(b) and a[-1 - n] == b[-1 - n]:
        n += 1
    return a[len(a) - n:]


def _cut_prefix(p: str) -> str:
    """共通の先頭を、最後の区切りの文字（英数字以外）までに切り詰めます。"""
    for i in range(len(p) - 1, -1, -1):
        if not p[i].isalnum():
            return p[:i + 1]
    return ""


def _cut_suffix(s: str) -> str:
    """共通の末尾を、最初の区切りの文字（英数字以外）からに切り詰めます。"""
    for i, c in enumerate(s):
        if not c.isalnum():
            return s[i:]
    return ""


def _cut_key(p: str) -> str:
    """共通の先頭のうち、「vm=」のような「名前=」の部分（なければ空）。"""
    i = p.rfind("=")
    return p[:i + 1] if i >= 0 else ""


_IDENT = re.compile(r"([A-Za-z_][A-Za-z0-9_]{0,31})=$")


#: Azure のリソース ID（/subscriptions/{id}/resourceGroups/{名前}/providers/{名前空間}/{種類}/{名前}）の部分の、
#: 変数の名前と表示名（v1.8.2。依頼者の依頼 2026-11-29（3）: 診断ログのサブスクリプション・リソースグループを補完する）。
#: 名前は、既知の形式（data/known_formats.json）の入力の名前に合わせます
_AZURE_PARTS = {"subscriptions": ("sub", "サブスクリプション ID"), "resourcegroups": ("rg", "リソースグループ"),
                "tenants": ("tenant", "テナント ID")}


def _azure_part(prev: str | None, lits: list[str]) -> tuple[str, str] | None:
    """直前の階層の文字から、Azure のリソース ID の部分なら (変数の名前, 表示名)。"""
    if not prev:
        return None
    hit = _AZURE_PARTS.get(prev.lower())
    if hit:
        return hit
    # providers/{名前空間}/{種類}/{名前}: 種類の次の階層はリソース名です
    low = [x.lower() for x in lits]
    if len(low) >= 3 and low[-3] == "providers" and low[-1] == prev.lower():
        return ("resource", "リソース名")
    return None


def _choice_name(prefix: str, n: int, used: dict) -> str:
    """選択肢の変数の名前。「vm=」のような先頭があればその名前、なければ v1、v2…。"""
    m = _IDENT.search(prefix)
    if m and m.group(1) not in used and not m.group(1).lower().startswith("dt"):
        return m.group(1)
    name = f"v{n}"
    while name in used:
        n += 1
        name = f"v{n}"
    return name


# ---------------------------------------------------------------- Blob 名の収集

MODES = ("sample", "first", "all")


class SwitchToQuick(Exception):
    """フルスキャンの途中で、クイックスキャンに切り替える（v1.6.0）。"""


class Cancelled(Exception):
    pass


class NameCache:
    """集めた Blob 名の一時的な保持（依頼者の依頼。decisions.md）。

    接続先と範囲（mode・prefix・limit）ごとに、ttl 秒の間、メモリにだけ保持します（保存しません）。
    「すべて」で集めた名前があれば、同じ接続先のより狭い prefix・「先頭から N 件」・「見本」にも使います。
    """

    def __init__(self, ttl: float = 3600.0, max_entries: int = 3, max_names: int = 500_000,
                 clock: Callable[[], float] | None = None) -> None:
        import time
        self.ttl, self.max_entries, self.max_names = ttl, max_entries, max_names
        self.clock = clock or time.time
        self._lock = threading.Lock()
        self._items: dict[tuple, tuple[float, list, dict]] = {}

    def _purge(self, now: float) -> None:
        for k in [k for k, (t, _, _) in self._items.items() if now - t > self.ttl]:
            del self._items[k]

    def get(self, target_key: tuple, mode: str, prefix: str, limit: int):
        """(集めた時刻, 名前の一覧, info) か None。"""
        now = self.clock()
        with self._lock:
            self._purge(now)
            hit = self._items.get((target_key, mode, prefix, limit if mode == "first" else None))
            if hit is not None:
                return hit
            # 「すべて」の結果（prefix が要求の prefix の先頭と一致するもの）から作ります
            for (tk, m, p, _), (t, items, info) in self._items.items():
                if tk != target_key or m != "all" or not prefix.startswith(p):
                    continue
                sub = [x for x in items if x[0].startswith(prefix)] if prefix != p else items
                out_info = dict(info)
                if mode == "first" and len(sub) > limit:
                    sub = sub[:limit]
                    out_info.update(truncated=True, complete=False)
                return t, sub, out_info
        return None

    def put(self, target_key: tuple, mode: str, prefix: str, limit: int, items: list, info: dict) -> float:
        now = self.clock()
        if len(items) > self.max_names:
            return now
        with self._lock:
            self._purge(now)
            self._items[(target_key, mode, prefix, limit if mode == "first" else None)] = (now, items, dict(info))
            while len(self._items) > self.max_entries:
                oldest = min(self._items, key=lambda k: self._items[k][0])
                del self._items[oldest]
        return now

    def clear_target(self, target_key: tuple) -> None:
        with self._lock:
            for k in [k for k in self._items if k[0] == target_key]:
                del self._items[k]


def collect(backend, target: ContainerRef, *, mode: str = "sample", prefix: str = "", limit: int = 10000,
            per_level: int = 10, max_depth: int = 40, max_requests: int = 500, cancel: threading.Event | None = None,
            progress: Callable[[int, int], None] | None = None,
            connection: Callable[[], object] | None = None, page_size: int = 5000,
            store: Callable[..., None] | None = None, stop: threading.Event | None = None,
            on_threshold: Callable[[int, float], str] | None = None,
            threshold: int = 100_000, time_limit: float = 30.0,
            workers: int = 6) -> tuple[list[tuple[str, int | None]], dict]:
    """Blob 名を集めます。戻り値は [(名前, 大きさ)] と、要求の回数・打ち切ったかの情報。

    - sample（クイックスキャン。v1.8.0 で作り直し。_quick を参照）: 最初に名前の順の一覧を 1 ページだけ取り、
      収まらなければ、階層の名前の一覧だけを並行してたどります（per_level は、同じ形の階層の名前のうち、下へたどる数）
    - first: 名前の順に、先頭から limit 件
    - all: すべて（limit は無視）

    info: requests（要求の回数）、truncated（上限で打ち切った）、complete（すべての Blob を集めた。sample で見本だけを
    たどった場合は False）、sizes_known（すべての大きさが分かっている。sample で階層の名前だけ取れた Blob は不明）

    v1.6.0:
    - store(prefix, items, upper): 取得した一覧（BlobInfo）を一覧の保持に渡します。upper は途中までの場合の最後の名前
    - stop: all で設定されたら、そこまでで打ち切ります（[ここまでで生成]）
    - on_threshold(件数, 経過秒): all で threshold 件を取得してまだ続きがあるときに 1 回だけ呼び、
      "continue"・"stop"・"quick" を受け取ります。"quick" なら SwitchToQuick を出します
    """
    import time as _time
    started = _time.monotonic()
    store = store or (lambda prefix, items, upper=None: None)
    stop = stop or threading.Event()
    from contextlib import nullcontext
    page_size = max(1, min(5000, int(page_size)))  # 1 回の要求で取得する件数（設定 search.page_size。v1.5.0）
    cancel = cancel or threading.Event()
    connection = connection or nullcontext
    progress = progress or (lambda n, r, level=None: None)
    out: list[tuple[str, int | None]] = []
    info = {"requests": 0, "truncated": False, "sizes_known": True, "complete": True}
    if mode == "sample":
        return _quick(backend, target, prefix, follow=per_level, max_depth=max_depth, max_requests=max_requests,
                      time_limit=time_limit, workers=workers, cancel=cancel, progress=progress, connection=connection,
                      page_size=page_size, store=store)
    cont = None
    cap = None if mode == "all" else max(1, int(limit))
    blobs: list = []
    asked = False
    while True:
        if cancel.is_set():
            raise Cancelled()
        with connection():
            page = backend.list_blobs_page(target, prefix, cont, page_size)
        info["requests"] += 1
        for b in page.items:
            out.append((b.name, b.size))
            blobs.append(b)
            if cap is not None and len(out) >= cap:
                info["truncated"] = page.continuation is not None or b is not page.items[-1]
                info["complete"] = not info["truncated"]
                store(prefix, blobs, b.name if info["truncated"] else None)
                progress(len(out), info["requests"])
                return out, info
        progress(len(out), info["requests"])
        cont = page.continuation
        if not cont:
            store(prefix, blobs)
            return out, info
        decision = None
        if mode == "all" and not asked and on_threshold is not None and len(out) >= threshold:
            asked = True
            decision = on_threshold(len(out), _time.monotonic() - started)
            if cancel.is_set():
                raise Cancelled()
        if decision == "quick":
            if blobs:
                store(prefix, blobs, blobs[-1].name)
            raise SwitchToQuick()
        if stop.is_set() or decision == "stop":
            info.update(truncated=True, complete=False, stopped=True)
            if blobs:
                store(prefix, blobs, blobs[-1].name)
            return out, info


# ---- クイックスキャン（v1.8.0。依頼者の依頼 2026-11-29 の 5「クイックスキャンが全くクイックではない」）
#
# 以前は、訪れる階層ごとに名前の順の一覧を 1 ページ（既定 5,000 件。応答が数 MB）取り、下の階層を 10 件ずつ、
# 1 つずつ順にたどっていました。年/月/日/時のように深いと、訪れる階層が増え、要求の上限（500 回）近くまで続きました。
# ここでは、次のようにします。
# 1. 最初に 1 ページだけ取ります（小さいコンテナーは、これですべて取れて終わります。大きさも分かります）
# 2. 収まらなければ、階層の名前の一覧（delimiter。応答が小さい）だけで、1 階層ずつ並行してたどります
#    - 日時らしい名前の階層（2026、11、y=2026、20261129 など）: 最初と最後の名前だけをたどります。
#      最初の名前の下では最初の名前だけを、最後の名前の下では最後の名前だけをたどるため、期間の最初と最後が分かります
#    - それ以外の階層（VM の名前など）: 名前を同じ形（英字・数字の並び）でまとめ、形ごとに follow 件（先頭・末尾・等間隔）
#      だけを下へたどります。たどらなかった名前は、同じ形の、たどった名前の下の Blob 名を 1 つ借りて、名前を置き換えた
#      Blob 名を加えます（選択肢の値にするため）
# 3. 上限は時間（time_limit 秒）と要求の回数（max_requests 回）。超えたら、それまでの名前で生成します
#
# 日時らしい階層の途中は確認しないため、途中の欠けた日は見つけられません（期間の最初と最後、名前の規則には影響しません）。

_DATE_ISH = re.compile(r"(?:[A-Za-z_]+=)?(\d{4}(?:-\d{2}){0,2}(?:T\d{2}(?::?\d{2}){0,2})?|\d{1,2}|\d{8}|\d{10}|\d{12}|\d{14})")


def _shape(name: str) -> str:
    """名前の形（英字の並び → a、数字の並び → 9）。"""
    return re.sub(r"[A-Za-z]+", "a", re.sub(r"\d+", "9", name))


def _date_ish(names: list[str]) -> bool:
    """階層の名前（末尾の「/」を除く）が、すべて日時らしく、同じ形か。"""
    if len(names) < 2 or len({_shape(n) for n in names}) != 1:
        return False
    for n in names:
        m = _DATE_ISH.fullmatch(n)
        if m is None:
            return False
        v = m.group(1)
        if v.isdigit():
            if len(v) <= 2 and int(v) > 60:
                return False
            if len(v) == 4 and not 1900 <= int(v) <= 2199:
                return False
            if len(v) >= 8 and _valid(v[:8], "%Y%m%d") is None:
                return False
    return True


def _quick(backend, target: ContainerRef, prefix: str, *, follow: int, max_depth: int, max_requests: int,
           time_limit: float, workers: int, cancel: threading.Event, progress, connection, page_size: int,
           store) -> tuple[list[tuple[str, int | None]], dict]:
    import bisect
    import time as _time
    from concurrent.futures import ThreadPoolExecutor

    started = _time.monotonic()
    follow = max(1, int(follow))
    out: list[tuple[str, int | None]] = []
    seen: set[str] = set()
    info = {"requests": 0, "truncated": False, "sizes_known": True, "complete": True}
    lock = threading.Lock()

    def add(name: str, size: int | None) -> None:
        if name not in seen:
            seen.add(name)
            out.append((name, size))
            if size is None:
                info["sizes_known"] = False

    if cancel.is_set():
        raise Cancelled()
    with connection():
        page = backend.list_blobs_page(target, prefix, None, page_size)
    info["requests"] += 1
    for b in page.items:
        add(b.name, b.size)
    if page.continuation is None:
        store(prefix, page.items)
        progress(len(out), info["requests"], 1)
        return out, info
    last = page.items[-1].name if page.items else prefix
    if page.items:
        store(prefix, page.items, last)
    info["complete"] = False
    progress(len(out), info["requests"], 1)

    def children(pre: str) -> list[str] | None:
        if cancel.is_set():
            return None
        with lock:
            if info["requests"] >= max_requests or _time.monotonic() - started > time_limit:
                info["truncated"] = True
                return None
            info["requests"] += 1
        with connection():
            return backend.walk_prefixes(target, pre, limit=5000)

    # frontier: (階層のパス, たどる端)。端は both（最初と最後）・first・last
    frontier: list[tuple[str, str]] = [(prefix, "both")]
    borrow: list[tuple[str, str, str]] = []  # (親のパス, たどった名前, たどらなかった名前)
    depth = 0
    with ThreadPoolExecutor(max_workers=max(1, int(workers))) as pool:
        while frontier:
            depth += 1
            lists = list(pool.map(lambda f: children(f[0]), frontier))
            if cancel.is_set():
                raise Cancelled()
            nxt: list[tuple[str, str]] = []
            for (pre, edge), kids in zip(frontier, lists):
                if kids is None:
                    continue
                dirs: list[str] = []
                for c in kids:
                    if not c.endswith("/"):
                        add(pre + c, None)
                    elif depth > 1 or not covered_by_trial(pre + c, last):
                        dirs.append(c[:-1])
                if not dirs:
                    continue
                if depth >= max_depth:
                    info["truncated"] = True
                    continue
                dirs.sort(key=_natural)
                if _date_ish(dirs):
                    picks = {"both": [(dirs[0], "first"), (dirs[-1], "last")], "first": [(dirs[0], "first")],
                             "last": [(dirs[-1], "last")]}[edge]
                    nxt += [(pre + d + "/", e) for d, e in picks]
                    continue
                groups: dict[str, list[str]] = {}
                for d in dirs:
                    groups.setdefault(_shape(d), []).append(d)
                for members in groups.values():
                    chosen = _spread(members, follow)
                    nxt += [(pre + d + "/", edge) for d in chosen]
                    picked = set(chosen)
                    borrow += [(pre, chosen[0], d) for d in members if d not in picked]
            frontier = nxt
            progress(len(out), info["requests"], depth + 1)
            if info["truncated"]:
                break
    # たどらなかった名前: 同じ形の、たどった名前の下の Blob 名を 1 つ借りて、名前を置き換えます
    real = sorted(n for n, _ in out)
    for pre, rep, d in borrow:
        key = pre + rep + "/"
        i = bisect.bisect_left(real, key)
        if i < len(real) and real[i].startswith(key):
            add(pre + d + "/" + real[i][len(key):].replace(rep, d), None)
    progress(len(out), info["requests"], depth)
    return out, info


def _spread(items: list[str], k: int) -> list[str]:
    """先頭・末尾を含めて、等間隔に最大 k 件を選びます。"""
    if len(items) <= k:
        return items
    if k <= 1:
        return items[:1]
    step = (len(items) - 1) / (k - 1)
    return [items[round(i * step)] for i in range(k)]

