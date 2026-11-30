"""一覧の保存（2026-11-30。依頼者の要望 R5）: 期間が終わった範囲の Blob の一覧を、ディスク（listings.db）に保存します。

考え方（notes の「AI から（2026-11-30 その 2）」の設計）:

- **足りているかの判定**は、日時の意味に頼らず、prefix で行います。保存するのは、一覧を最後まで取得した範囲
  （prefix）だけです。検索が必要とする prefix が、保存したどれかの範囲に含まれる場合だけ、保存した一覧を使います。
  含まれない prefix は Azure から取得します。
- **信頼できるかの判定**は、パスパターンの日時の位置で行います。範囲（prefix）の最後が日時の単位の切れ目で、
  **取得した時点で**その期間が終わって余裕（設定。既定 48 時間）が過ぎていた範囲だけを保存します。
  タイムゾーンの違い（最大 14 時間）も見込みます。取得した時点で書き込みの途中だった範囲（当日など）は保存しません。
- 取得した範囲が広い場合（月の単位など）は、Blob 名の日時で、期間が終わった最も広い範囲（月→日→時）に分けて保存します。

保存するのは Blob 名・大きさ・層などの情報だけです（SAS などの秘密は含みません）。
"""

from __future__ import annotations

import json
import logging
import re
import sqlite3
import threading
import time
import zlib
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable

from ..azure.backend import BlobInfo
from . import datetime_vars as dtv
from .listing import prefix_range, sorted_items

log = logging.getLogger(__name__)

#: タイムゾーンの違いの見込み（パスの日時の期間の終わりに加えます）
TZ_SLACK = timedelta(hours=14)

_SCHEMA = """
CREATE TABLE IF NOT EXISTS ranges(
  id INTEGER PRIMARY KEY,
  key TEXT NOT NULL,
  prefix TEXT NOT NULL,
  fetched_at REAL NOT NULL,
  used_at REAL NOT NULL,
  count INTEGER NOT NULL,
  bytes INTEGER NOT NULL,
  data BLOB NOT NULL,
  UNIQUE(key, prefix)
);
CREATE INDEX IF NOT EXISTS ranges_key ON ranges(key);
"""


def _iso(d: datetime | None) -> str | None:
    return d.isoformat() if d else None


def _dt(s: str | None) -> datetime | None:
    return datetime.fromisoformat(s) if s else None


def encode(items: list[BlobInfo]) -> bytes:
    rows = [[b.name, b.size, b.blob_type, b.tier, b.archive_status, b.rehydrate_priority, b.etag, b.content_md5,
             _iso(b.creation_time), _iso(b.last_modified), _iso(b.access_tier_change_time), 1 if b.is_directory else 0]
            for b in items]
    return zlib.compress(json.dumps(rows, ensure_ascii=False, separators=(",", ":")).encode("utf-8"), 6)


def decode(data: bytes) -> list[BlobInfo]:
    out = []
    for r in json.loads(zlib.decompress(data).decode("utf-8")):
        out.append(BlobInfo(name=r[0], size=r[1], blob_type=r[2], tier=r[3], archive_status=r[4], rehydrate_priority=r[5],
                            etag=r[6], content_md5=r[7], creation_time=_dt(r[8]), last_modified=_dt(r[9]),
                            access_tier_change_time=_dt(r[10]), is_directory=bool(r[11])))
    return out


def key_text(key: tuple) -> str:
    return json.dumps(list(key), ensure_ascii=False)


# ---------------------------------------------------------------- 日時の切れ目

_GROUP = re.compile(r"^d_(.+)_([A-Za-z]+)$")


def _period_end(units: dict[int, int]) -> datetime | None:
    """上位から続く単位の値（年、年月…）が表す期間の終わり（その時刻を含まない）。"""
    try:
        y = units[dtv.YEAR]
        if dtv.MONTH not in units:
            return datetime(y + 1, 1, 1)
        m = units[dtv.MONTH]
        if dtv.DAY not in units:
            return datetime(y + (m == 12), m % 12 + 1, 1)
        start = datetime(y, m, units[dtv.DAY])
        step = timedelta(days=1)
        for u, d in ((dtv.HOUR, timedelta(hours=1)), (dtv.MINUTE, timedelta(minutes=1)), (dtv.SECOND, timedelta(seconds=1))):
            if u not in units:
                break
            start = start.replace(**{dtv.UNITS[u]: units[u]})
            step = d
        return start + step
    except (KeyError, ValueError):
        return None


class Cutter:
    """Blob 名のうち、パスパターンの日時で期間が決まる切れ目（名前の先頭からの長さ）を求めます。"""

    def __init__(self, regex: re.Pattern, margin: timedelta) -> None:
        self.regex = regex
        self.margin = margin
        self.groups = []
        for g in regex.groupindex:
            m = _GROUP.match(g)
            if m and m.group(2) in dtv.SYMBOLS:
                self.groups.append((g, m.group(1), m.group(2)))

    @classmethod
    def build(cls, pattern: str, variables: dict, *, ignore_case: bool, input_timezone: str, ctx, fixed: dict | None,
              margin_hours: float) -> "Cutter | None":
        """日時の変数を「指定なし」にしてコンパイルし、日時の位置を読み取るもの。日時の変数がなければ None。"""
        from .pattern import PatternError, compile_path
        anyvars = {k: ({"type": "datetime", "value": {"mode": "any"}} if (v or {}).get("type") == "datetime" else v)
                   for k, v in (variables or {}).items()}
        try:
            cp = compile_path(pattern, anyvars, ignore_case=ignore_case, input_timezone=input_timezone, ctx=ctx, fixed=fixed)
        except PatternError:
            return None
        c = cls(cp.regex, timedelta(hours=margin_hours))
        return c if c.groups else None

    def cuts(self, name: str) -> list[tuple[int, datetime]]:
        """切れ目の長さと、その範囲の期間の終わり（短い順）。一致しない名前は空。"""
        m = self.regex.fullmatch(name)
        if m is None:
            return []
        spans = sorted(((m.end(g), var, sym, m.group(g)) for g, var, sym in self.groups if m.group(g) is not None))
        units: dict[str, dict[int, int]] = {}
        out: list[tuple[int, datetime]] = []
        for end, var, sym, text in spans:
            unit, width = dtv.SYMBOLS[sym]
            if sym == "YY":
                units[var] = {}  # 2 桁の年は、世紀が決まらないため使いません
                continue
            u = units.setdefault(var, {})
            u[unit] = int(text)
            if set(u) != set(range(len(u))):
                continue  # 上位の単位から続いていない（月だけ・日だけなど）
            cut = end
            if width is None:
                # ゼロ埋めのない記号（1 と 10 など）: 後ろの数字でない 1 文字までを含めます（含めないと 1 が 10 も含むため）
                if end < len(name) and not name[end].isdigit():
                    cut = end + 1
                elif end < len(name):
                    continue
            pe = _period_end(u)
            if pe is not None:
                out.append((cut, pe))
        return out

    def closed(self, period_end: datetime, fetched: datetime) -> bool:
        return period_end.replace(tzinfo=timezone.utc) + TZ_SLACK + self.margin <= fetched

    def closed_prefix(self, prefix: str, samples: list[str], fetched: datetime) -> bool:
        """Blob のない範囲 prefix の期間が終わっているか（Blob が 1 件もない日なども、0 件として保存するため）。

        同じ形の Blob 名（samples）の先頭を prefix に置き換えた名前がパスパターンに一致すれば、その日時で判断します。
        """
        for name in samples:
            for ln, _pe in reversed(self.cuts(name)):
                if ln > len(prefix):
                    continue
                cand = prefix[:ln] + name[ln:]
                for ln2, pe2 in self.cuts(cand):
                    if ln2 == ln:
                        return self.closed(pe2, fetched)
                break
        return False

    def plan(self, prefix: str, items: list[BlobInfo], fetched: datetime) -> list[str]:
        """最後まで取得した範囲 prefix の一覧のうち、保存する範囲（prefix）。"""
        found: set[str] = set()
        for b in items:
            cs = self.cuts(b.name)
            if not cs:
                continue
            inner = [c for c in cs if c[0] <= len(prefix)]
            if inner and self.closed(inner[-1][1], fetched):
                return [prefix]  # prefix の全体の期間が終わっている
            for ln, pe in cs:
                if ln > len(prefix) and self.closed(pe, fetched):
                    found.add(b.name[:ln])
                    break
        out: list[str] = []
        for p in sorted(found):
            if not any(p.startswith(q) for q in out):
                out.append(p)
        return out


# ---------------------------------------------------------------- 保存

class ListStore:
    """保存した一覧（listings.db）。"""

    def __init__(self, path: Path | str | None, *, clock: Callable[[], float] | None = None) -> None:
        self.path = path
        self.clock = clock or time.time
        self._lock = threading.RLock()
        self._conn: sqlite3.Connection | None = None
        self._index: dict[str, list[tuple[str, int, float]]] | None = None

    def _db(self) -> sqlite3.Connection:
        if self._conn is None:
            self._conn = sqlite3.connect(":memory:" if self.path is None else str(self.path), check_same_thread=False)
            self._conn.row_factory = sqlite3.Row
            self._conn.executescript(_SCHEMA)
        return self._conn

    def _idx(self) -> dict[str, list[tuple[str, int, float]]]:
        if self._index is None:
            self._index = {}
            for r in self._db().execute("SELECT key, prefix, id, fetched_at FROM ranges"):
                self._index.setdefault(r["key"], []).append((r["prefix"], r["id"], r["fetched_at"]))
        return self._index

    def exists(self) -> bool:
        return self.path is None or Path(self.path).exists()

    def find(self, key: tuple, prefix: str) -> tuple[int, float] | None:
        """prefix を含む保存した範囲（ID と取得の時刻）。"""
        if not self.exists():
            return None
        with self._lock:
            for p, rid, fetched in self._idx().get(key_text(key), []):
                if prefix.startswith(p):
                    return rid, fetched
        return None

    def lookup(self, key: tuple, prefix: str) -> tuple[list[BlobInfo], float] | None:
        hit = self.find(key, prefix)
        if hit is None:
            return None
        with self._lock:
            row = self._db().execute("SELECT prefix, data FROM ranges WHERE id=?", (hit[0],)).fetchone()
            if row is None:
                self._index = None
                return None
            self._db().execute("UPDATE ranges SET used_at=? WHERE id=?", (self.clock(), hit[0]))
            self._db().commit()
        items = decode(row["data"])
        return (items if row["prefix"] == prefix else prefix_range(items, prefix)), hit[1]

    def save(self, key: tuple, prefix: str, items: list[BlobInfo], fetched: float, max_bytes: int | None = None) -> None:
        """範囲を保存します。この範囲に含まれる、保存済みの狭い範囲は消します。"""
        items = sorted_items(items)
        data = encode(items)
        kt = key_text(key)
        with self._lock:
            db = self._db()
            for p, rid, _ in list(self._idx().get(kt, [])):
                if p.startswith(prefix):
                    db.execute("DELETE FROM ranges WHERE id=?", (rid,))
            db.execute("INSERT INTO ranges(key, prefix, fetched_at, used_at, count, bytes, data) VALUES(?,?,?,?,?,?,?)",
                       (kt, prefix, fetched, self.clock(), len(items), sum(b.size or 0 for b in items), data))
            db.commit()
            self._index = None
            if max_bytes:
                self._trim(max_bytes)

    def _trim(self, max_bytes: int) -> None:
        db = self._db()
        total = db.execute("SELECT COALESCE(SUM(LENGTH(data)), 0) FROM ranges").fetchone()[0]
        if total <= max_bytes:
            return
        for r in db.execute("SELECT id, LENGTH(data) AS n FROM ranges ORDER BY used_at").fetchall():
            if total <= max_bytes:
                break
            db.execute("DELETE FROM ranges WHERE id=?", (r["id"],))
            total -= r["n"]
        db.commit()
        self._index = None
        log.info("保存した一覧が上限を超えたため、古い範囲を消しました")

    def invalidate(self, account: str, suffix: str, container: str, name: str) -> int:
        """Blob を含む保存した範囲を消します（ジョブの確認で、Blob がない・層が違うと分かったとき）。"""
        if not self.exists():
            return 0
        n = 0
        with self._lock:
            for kt, rows in list(self._idx().items()):
                k = json.loads(kt)
                if k[:3] != [account, suffix, container]:
                    continue
                for p, rid, _ in rows:
                    if name.startswith(p):
                        self._db().execute("DELETE FROM ranges WHERE id=?", (rid,))
                        n += 1
            if n:
                self._db().commit()
                self._index = None
        return n

    def clear(self, account: str | None = None, suffix: str | None = None, container: str | None = None) -> int:
        """保存した一覧を消します（指定がなければすべて）。"""
        if not self.exists():
            return 0
        with self._lock:
            ids = []
            for kt, rows in self._idx().items():
                k = json.loads(kt)
                if (account is None or k[0] == account) and (suffix is None or k[1] == suffix) \
                        and (container is None or k[2] == container):
                    ids += [rid for _, rid, _ in rows]
            for rid in ids:
                self._db().execute("DELETE FROM ranges WHERE id=?", (rid,))
            self._db().commit()
            if account is None:
                self._db().execute("VACUUM")
            self._index = None
        return len(ids)

    def summary(self) -> dict:
        """接続先ごとの、保存した範囲の数・件数・容量・取得の時刻。"""
        if not self.exists():
            return {"targets": [], "bytes": 0}
        with self._lock:
            rows = self._db().execute("SELECT key, COUNT(*) AS ranges, SUM(count) AS items, SUM(LENGTH(data)) AS bytes, "
                                      "MIN(fetched_at) AS oldest, MAX(fetched_at) AS newest FROM ranges GROUP BY key").fetchall()
        agg: dict[tuple, dict] = {}
        for r in rows:
            k = json.loads(r["key"])
            a = agg.setdefault((k[0], k[1], k[2]), {"storage_account": k[0], "endpoint_suffix": k[1], "container": k[2],
                                                    "ranges": 0, "items": 0, "bytes": 0, "oldest": r["oldest"], "newest": r["newest"]})
            a["ranges"] += r["ranges"]
            a["items"] += r["items"] or 0
            a["bytes"] += r["bytes"] or 0
            a["oldest"] = min(a["oldest"], r["oldest"])
            a["newest"] = max(a["newest"], r["newest"])
        out = sorted(agg.values(), key=lambda a: (a["storage_account"], a["container"]))
        for a in out:
            a["oldest"] = datetime.fromtimestamp(a["oldest"], timezone.utc).isoformat()
            a["newest"] = datetime.fromtimestamp(a["newest"], timezone.utc).isoformat()
        return {"targets": out, "bytes": sum(a["bytes"] for a in out)}

    def close(self) -> None:
        with self._lock:
            if self._conn is not None:
                self._conn.close()
                self._conn = None
