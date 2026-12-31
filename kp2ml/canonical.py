# SPDX-License-Identifier: LicenseRef-MITNC-1.1
# Rights-Reserved: TDM reserved under EU 2019/790 Art. 4(3), subject to LICENSE
"""Read-only canonical index extraction and needle/function locators for CoT HTML.

All offsets returned or stored in ``CanonicalIndex`` refer to the LF-normalized
copy of the HTML (``CanonicalIndex.raw_html_lf``).  The original byte size is
preserved in ``CanonicalIndex.html_size`` for audit purposes.

Performance model
-----------------
Locator results are cached per ``CanonicalIndex`` instance (attribute cache).
The first locator call builds lazy span tables:

* ``exact``: every JS module, CSS module, passage, ``<head>`` and the
  SugarCube engine script as non-overlapping spans of ``raw_html_lf``; exact
  lookups are one C-level ``str.find`` plus ``bisect``.
* ``flex``: the JS/CSS/passage spans (no head/engine) for single-pass fallback
  regex scans.
* ``js``: all JS modules concatenated with a ``"\\n\\x00\\n"`` sentinel and a
  span table, so function/identifier/quote-fallback searches run once in C.
* ``dec`` / ``dec_full``: all decoded passage bodies (and open-tag + body
  variants) concatenated with a sentinel and a span table.

Fallback regexes (newline flexibility, ``[to]`` wildcard, ``pid="auto"``,
quote fallback) are executed **once** over the joined buffer with span
validation instead of looping over 5,562 passages in Python.
"""

from __future__ import annotations

import ctypes
import ctypes.util
import html
import re
from bisect import bisect_right
from functools import lru_cache
from pathlib import Path
from typing import Callable, Optional

from .models import (
    CanonicalIndex,
    CanonicalModule,
    CanonicalPassage,
    DEFAULT_COT_HTML,
    LocationMatch,
    normalize_cot_version_semver,
    unescape_html_once,
)

_JS_HEADER_RE = re.compile(r'/\* twine-user-script #(\d+): "([^"]+)" \*/')
_CSS_HEADER_RE = re.compile(r'/\* twine-user-stylesheet #(\d+): "([^"]+)" \*/')

# Open-tag aware passage matcher (attributes may contain '>' inside quotes).
_PASSAGE_RE = re.compile(
    r'<tw-passagedata\b((?:[^>"\']|"[^"]*"|\'[^\']*\')*)>(.*?)</tw-passagedata>',
    re.DOTALL,
)

_ATTR_RE = re.compile(
    r'([A-Za-z_:][-A-Za-z0-9_:.]*)\s*=\s*(?:"([^"]*)"|\'([^\']*)\')'
)

_PID_AUTO_RE = re.compile(r'(?i)pid\s*=\s*["\']auto["\']')
_AUTO_ATTR_RE = re.compile(r'(?i)(pid|position)\s*=\s*["\']auto["\']')

_VERSION_RE = re.compile(
    r'Config\.saves\.version\s+to\s+["\']([^"\']+)["\']'
)
_VERSION_FALLBACK_RE = re.compile(r'version\s+to\s+["\'](v?\d[^"\']*)["\']', re.I)

_SENTINEL = "\n\x00\n"
_REGION_ALLOWED_FLEX = frozenset({"js", "css", "passage"})

# Optional libc memmem() search primitive: ~1.7x faster than bytes.find on
# the 31 MB canonical buffer.  Falls back transparently to bytes.find when
# unavailable (non-glibc platforms).
try:
    _libc = ctypes.CDLL(ctypes.util.find_library("c") or "libc.so.6")
    _memmem = _libc.memmem
    _memmem.restype = ctypes.c_void_p
    _memmem.argtypes = [
        ctypes.c_void_p,
        ctypes.c_size_t,
        ctypes.c_void_p,
        ctypes.c_size_t,
    ]
    _MEMMEM_AVAILABLE = True
except Exception:  # pragma: no cover - platform dependent
    _memmem = None
    _MEMMEM_AVAILABLE = False


def _parse_attrs(attr_text: str) -> dict[str, str]:
    attrs: dict[str, str] = {}
    for m in _ATTR_RE.finditer(attr_text):
        key = m.group(1)
        val = m.group(2) if m.group(2) is not None else m.group(3)
        attrs[key] = unescape_html_once(val or "")
    return attrs


def _extract_modules(
    lf: str,
    open_tag: str,
    header_re: re.Pattern[str],
    kind: str,
) -> tuple[dict[str, CanonicalModule], list[str], int, int]:
    """Extract #N: "name" modules inside an open tag's element.

    Returns (modules, order, open_tag_start, close_tag_start).
    """
    open_start = lf.find(open_tag)
    if open_start == -1:
        raise ValueError(f"Could not locate {open_tag!r} in canonical HTML")
    open_end = lf.find(">", open_start)
    if open_end == -1:
        raise ValueError(f"Unterminated {open_tag!r} opening tag")
    open_end += 1
    close_tag = "</style>" if kind == "css" else "</script>"
    close_start = lf.find(close_tag, open_end)
    if close_start == -1:
        raise ValueError(f"Could not find {close_tag!r} for {open_tag!r}")

    headers = list(header_re.finditer(lf, open_end, close_start))
    modules: dict[str, CanonicalModule] = {}
    order: list[str] = []
    for idx, m in enumerate(headers):
        name = m.group(2)
        start = m.end()
        # Skip the single newline immediately following the header comment.
        if start < close_start and lf[start] == "\n":
            start += 1
        end = headers[idx + 1].start() if idx + 1 < len(headers) else close_start
        content = lf[start:end]
        mod = CanonicalModule(
            index=int(m.group(1)),
            name=name,
            content=content,
            start=start,
            end=end,
            kind=kind,
        )
        modules[name] = mod
        order.append(name)
    return modules, order, open_start, close_start


def load_canonical_index(html_path: str | Path = DEFAULT_COT_HTML) -> CanonicalIndex:
    """Load the canonical CoT ModLoader HTML into a read-only in-memory index."""
    path = Path(html_path)
    raw_bytes = path.read_bytes()
    html_size = len(raw_bytes)

    # Decode and normalize to LF for a stable offset coordinate system.
    raw_text = raw_bytes.decode("utf-8", errors="replace")
    lf = raw_text.replace("\r\n", "\n").replace("\r", "\n")

    story_start = lf.find("<tw-storydata")
    if story_start == -1:
        raise ValueError("Could not locate <tw-storydata> in canonical HTML")
    story_open_end = lf.find(">", story_start)
    story_end = lf.find("</tw-storydata>", story_open_end)
    if story_end == -1:
        raise ValueError("Could not locate </tw-storydata> in canonical HTML")

    story_attrs = _parse_attrs(lf[story_start:story_open_end])

    # SugarCube engine script.
    sugarcube_start = lf.find('<script id="script-sugarcube"')
    if sugarcube_start == -1:
        raise ValueError("Could not locate <script id=\"script-sugarcube\">")
    _sugar_close = lf.find("</script>", sugarcube_start)
    sugarcube_end = (
        _sugar_close + len("</script>") if _sugar_close != -1 else len(lf)
    )

    # User script modules (75 in baseline).
    js_modules, js_order, user_script_start, user_script_end = _extract_modules(
        lf,
        '<script role="script" id="twine-user-script"',
        _JS_HEADER_RE,
        "js",
    )

    # User stylesheet modules (11 in baseline).
    css_modules, css_order, user_style_start, user_style_end = _extract_modules(
        lf,
        '<style role="stylesheet" id="twine-user-stylesheet"',
        _CSS_HEADER_RE,
        "css",
    )

    # Real passages: only those strictly inside [story_start, story_end).
    passages: dict[str, CanonicalPassage] = {}
    passage_order: list[str] = []
    region = lf[story_start:story_end]
    for m in _PASSAGE_RE.finditer(region):
        attrs = _parse_attrs(m.group(1))
        name = attrs.get("name", "")
        if not name:
            continue
        raw_body = m.group(2)
        decoded_body = unescape_html_once(raw_body)
        abs_start = story_start + m.start()
        abs_end = story_start + m.end()
        open_tag = lf[story_start + m.start() : story_start + m.start(2)]
        passage = CanonicalPassage(
            pid=attrs.get("pid", ""),
            name=name,
            tags=attrs.get("tags", "").split(),
            position=attrs.get("position", ""),
            size=attrs.get("size", ""),
            raw_body=raw_body,
            decoded_body=decoded_body,
            start=abs_start,
            end=abs_end,
            open_tag=open_tag,
        )
        if name not in passages:
            passage_order.append(name)
        passages[name] = passage

    # Real game version from the Version passage.
    game_version = ""
    version_psg = passages.get("Version")
    search_text = version_psg.decoded_body if version_psg else lf
    vm = _VERSION_RE.search(search_text) or _VERSION_FALLBACK_RE.search(search_text)
    if vm:
        game_version = vm.group(1).strip()
    game_version_semver = (
        normalize_cot_version_semver(game_version) if game_version else ""
    )

    return CanonicalIndex(
        html_path=str(path),
        html_size=html_size,
        story_start=story_start,
        story_end=story_end,
        sugarcube_start=sugarcube_start,
        sugarcube_end=sugarcube_end,
        user_script_start=user_script_start,
        user_script_end=user_script_end,
        user_style_start=user_style_start,
        user_style_end=user_style_end,
        story_attrs=story_attrs,
        game_version=game_version,
        game_version_semver=game_version_semver,
        js_modules=js_modules,
        js_order=js_order,
        css_modules=css_modules,
        css_order=css_order,
        passages=passages,
        passage_order=passage_order,
        raw_html_lf=lf,
    )


# ---------------------------------------------------------------------------
# Per-index span tables and caches
# ---------------------------------------------------------------------------


class _SpanTable:
    """A non-overlapping span table over a single buffer string.

    Each span is ``(buf_start, buf_end, base_offset, region, name, order)``.
    When ``fixed`` is True, the reported absolute offset is ``base_offset``
    (used for decoded-passage matches, which report the passage start).
    Otherwise the reported offset is ``base_offset + (pos - buf_start)``.
    """

    __slots__ = ("buf", "spans", "starts", "fixed")

    def __init__(
        self,
        buf: str,
        spans: list[tuple[int, int, int, str, str, int]],
        *,
        fixed: bool = False,
    ) -> None:
        spans.sort(key=lambda s: s[0])
        self.buf = buf
        self.spans = spans
        self.starts = [s[0] for s in spans]
        self.fixed = fixed


class _Utf8Map:
    """Bidirectional mapping between character and UTF-8 byte offsets."""

    __slots__ = ("char_after", "byte_ends", "prefix_extra")

    def __init__(self, text: str) -> None:
        char_after: list[int] = []
        byte_ends: list[int] = []
        prefix_extra: list[int] = [0]
        extra = 0
        for m in re.finditer(r"[^\x00-\x7f]", text):
            ch = m.group(0)
            ci = m.start()
            blen = len(ch.encode("utf-8"))
            extra += blen - 1
            char_after.append(ci + 1)
            byte_ends.append(ci + 1 + extra)
            prefix_extra.append(extra)
        self.char_after = char_after
        self.byte_ends = byte_ends
        self.prefix_extra = prefix_extra

    def char_to_byte(self, char_offset: int) -> int:
        idx = bisect_right(self.char_after, char_offset)
        return char_offset + self.prefix_extra[idx]

    def byte_to_char(self, byte_offset: int) -> int:
        idx = bisect_right(self.byte_ends, byte_offset)
        return byte_offset - self.prefix_extra[idx]


class _ByteSpanTable:
    """A span table over a UTF-8 bytes buffer for fast ``bytes.find`` scans."""

    __slots__ = ("buf", "spans", "starts", "fixed", "utf8map", "base_addr")

    def __init__(
        self,
        buf: bytes,
        spans: list[tuple[int, int, int, str, str, int]],
        *,
        fixed: bool = False,
        utf8map: Optional[_Utf8Map] = None,
    ) -> None:
        spans.sort(key=lambda s: s[0])
        self.buf = buf
        self.spans = spans
        self.starts = [s[0] for s in spans]
        self.fixed = fixed
        self.utf8map = utf8map
        if _MEMMEM_AVAILABLE and buf:
            self.base_addr = ctypes.cast(
                ctypes.c_char_p(buf), ctypes.c_void_p
            ).value
        else:
            self.base_addr = None


def _mem_find(
    table: _ByteSpanTable,
    needle_b: bytes,
    needle_addr: Optional[int],
    pos: int,
    end: int,
) -> int:
    """Return index of first ``needle_b`` in table.buf[pos:end], or -1."""
    if table.base_addr is not None and needle_addr is not None:
        ptr = _memmem(
            table.base_addr + pos,
            end - pos,
            needle_addr,
            len(needle_b),
        )
        if not ptr:
            return -1
        return int(ptr) - table.base_addr
    return table.buf.find(needle_b, pos, end)


def _bytes_addr(data: bytes) -> Optional[int]:
    if not _MEMMEM_AVAILABLE:
        return None
    return ctypes.cast(ctypes.c_char_p(data), ctypes.c_void_p).value


class _IndexTables:
    """Lazy caches and joined buffers attached to one CanonicalIndex."""

    __slots__ = (
        "index",
        "exact",
        "exact_b",
        "head_b",
        "sugar_b",
        "flex",
        "flex_b",
        "flex_bytes",
        "js",
        "js_b",
        "js_bytes",
        "dec",
        "dec_b",
        "dec_bytes",
        "_dec_full",
        "lf_bytes",
        "lf_map",
        "js_map",
        "order_map",
        "needle_cache",
        "function_cache",
        "ident_cache",
        "regex_cache",
    )

    def __init__(self, index: CanonicalIndex) -> None:
        self.index = index
        lf = index.raw_html_lf

        # ---- Exact scan across head + JS + CSS + passages + SugarCube ----
        spans: list[tuple[int, int, int, str, str, int]] = []
        order_map: dict[tuple[str, str], int] = {
            ("head", "<head>"): -2,
            ("sugarcube", "script-sugarcube"): -1,
        }
        if index.story_start > 0:
            spans.append((0, index.story_start, 0, "head", "<head>", -2))
        for i, name in enumerate(index.js_order):
            m = index.js_modules[name]
            spans.append((m.start, m.end, m.start, "js", name, i))
            order_map[("js", name)] = i
        for i, name in enumerate(index.css_order):
            m = index.css_modules[name]
            spans.append((m.start, m.end, m.start, "css", name, 1000 + i))
            order_map[("css", name)] = 1000 + i
        for i, name in enumerate(index.passage_order):
            p = index.passages[name]
            spans.append((p.start, p.end, p.start, "passage", name, 2000 + i))
            order_map[("passage", name)] = 2000 + i
        if index.sugarcube_end > index.sugarcube_start:
            spans.append(
                (
                    index.sugarcube_start,
                    index.sugarcube_end,
                    index.sugarcube_start,
                    "sugarcube",
                    "script-sugarcube",
                    -1,
                )
            )
        self.exact = _SpanTable(lf, spans, fixed=False)
        self.flex = _SpanTable(
            lf,
            [s for s in spans if s[3] in _REGION_ALLOWED_FLEX],
            fixed=False,
        )
        self.order_map = order_map

        # ---- UTF-8 byte tables for C-speed exact scans ----
        self.lf_bytes = lf.encode("utf-8")
        self.lf_map = _Utf8Map(lf)
        exact_b_spans = [
            (
                self.lf_map.char_to_byte(s[0]),
                self.lf_map.char_to_byte(s[1]),
                0,
                s[3],
                s[4],
                s[5],
            )
            for s in spans
        ]
        self.exact_b = _ByteSpanTable(
            self.lf_bytes, exact_b_spans, fixed=False, utf8map=self.lf_map
        )
        self.head_b = _ByteSpanTable(
            self.lf_bytes,
            [s for s in exact_b_spans if s[3] == "head"],
            fixed=False,
            utf8map=self.lf_map,
        )
        self.sugar_b = _ByteSpanTable(
            self.lf_bytes,
            [s for s in exact_b_spans if s[3] == "sugarcube"],
            fixed=False,
            utf8map=self.lf_map,
        )
        self.flex_b = _ByteSpanTable(
            self.lf_bytes,
            [s for s in exact_b_spans if s[3] in _REGION_ALLOWED_FLEX],
            fixed=False,
            utf8map=self.lf_map,
        )
        # Compact byte slice covering JS+CSS+passages (excludes <head> and the
        # SugarCube engine) for cheap literal-segment guards.
        if self.flex_b.spans:
            _fs = self.flex_b.spans[0][0]
            _fe = self.flex_b.spans[-1][1]
            self.flex_bytes = self.lf_bytes[_fs:_fe]
        else:
            self.flex_bytes = b""

        # ---- Concatenated JS modules with sentinel ----
        js_parts: list[str] = []
        js_spans: list[tuple[int, int, int, str, str, int]] = []
        pos = 0
        for i, name in enumerate(index.js_order):
            m = index.js_modules[name]
            if js_parts:
                js_parts.append(_SENTINEL)
                pos += len(_SENTINEL)
            bstart = pos
            js_parts.append(m.content)
            pos += len(m.content)
            # base such that base + (idx - bstart) == absolute offset in lf
            js_spans.append(
                (bstart, pos, m.start - bstart, "js", name, i)
            )
        self.js = _SpanTable("".join(js_parts), js_spans, fixed=False)
        self.js_bytes = self.js.buf.encode("utf-8")
        self.js_map = _Utf8Map(self.js.buf)
        js_b_spans = []
        for bstart, bend, base, region, name, order in js_spans:
            # base == m.start - bstart (char base); keep same formula in char
            # space after converting the hit byte offset to a concat char offset.
            js_b_spans.append(
                (
                    self.js_map.char_to_byte(bstart),
                    self.js_map.char_to_byte(bend),
                    base,
                    region,
                    name,
                    order,
                )
            )
        self.js_b = _ByteSpanTable(
            self.js_bytes, js_b_spans, fixed=False, utf8map=self.js_map
        )

        # ---- Concatenated decoded passage bodies with sentinel ----
        dec_parts: list[str] = []
        dec_spans: list[tuple[int, int, int, str, str, int]] = []
        pos = 0
        for i, name in enumerate(index.passage_order):
            p = index.passages[name]
            if dec_parts:
                dec_parts.append(_SENTINEL)
                pos += len(_SENTINEL)
            bstart = pos
            dec_parts.append(p.decoded_body)
            pos += len(p.decoded_body)
            dec_spans.append(
                (bstart, pos, p.start, "passage", name, 2000 + i)
            )
        self.dec = _SpanTable("".join(dec_parts), dec_spans, fixed=True)
        # Build decoded byte span table using decoded-concat char boundaries.
        dec_buf = self.dec.buf
        dec_map = _Utf8Map(dec_buf)
        dec_b_spans = [
            (
                dec_map.char_to_byte(s[0]),
                dec_map.char_to_byte(s[1]),
                s[2],
                s[3],
                s[4],
                s[5],
            )
            for s in dec_spans
        ]
        self.dec_b = _ByteSpanTable(
            dec_buf.encode("utf-8"), dec_b_spans, fixed=True
        )
        self.dec_bytes = self.dec_b.buf

        self._dec_full: Optional[_ByteSpanTable] = None
        self.needle_cache: dict[tuple[str, bool, bool, bool], tuple[LocationMatch, ...]] = {}
        self.function_cache: dict[str, tuple[LocationMatch, ...]] = {}
        self.ident_cache: dict[str, tuple[LocationMatch, ...]] = {}
        self.regex_cache: dict[str, tuple[LocationMatch, ...]] = {}

    def get_dec_full(self) -> _ByteSpanTable:
        """Lazily build open_tag + decoded_body + closing-tag byte buffer."""
        if self._dec_full is None:
            parts: list[bytes] = []
            spans: list[tuple[int, int, int, str, str, int]] = []
            pos = 0
            index = self.index
            for i, name in enumerate(index.passage_order):
                p = index.passages[name]
                if parts:
                    sep = _SENTINEL.encode("utf-8")
                    parts.append(sep)
                    pos += len(sep)
                bstart = pos
                full = (
                    p.open_tag + p.decoded_body + "</tw-passagedata>"
                ).encode("utf-8")
                parts.append(full)
                pos += len(full)
                spans.append(
                    (bstart, pos, p.start, "passage", name, 2000 + i)
                )
            self._dec_full = _ByteSpanTable(
                b"".join(parts), spans, fixed=True
            )
        return self._dec_full


_TABLES_ATTR = "_kp2ml_locator_tables"


def _get_tables(index: CanonicalIndex) -> _IndexTables:
    tables = getattr(index, _TABLES_ATTR, None)
    if tables is None:
        tables = _IndexTables(index)
        setattr(index, _TABLES_ATTR, tables)
    return tables


# ---------------------------------------------------------------------------
# Needle -> regex helpers
# ---------------------------------------------------------------------------


def _escape_with_newline_flex(text: str, newline_flex: bool) -> str:
    if not newline_flex or "\n" not in text:
        return re.escape(text)
    # ``\s*\n\s*`` absorbs any horizontal whitespace around the newline, so
    # leading/trailing spaces or tabs on each line must not be required
    # verbatim (a mod line may be indented wider or narrower than baseline).
    parts = [part.strip(" \t") for part in text.split("\n")]
    return r"\s*\n\s*".join(re.escape(part) for part in parts)


def _segment_to_regex(
    segment: str,
    *,
    newline_flex: bool,
    pid_auto: bool,
) -> str:
    """Build a regex fragment for one literal segment (no [to] wildcard)."""
    if not pid_auto:
        return _escape_with_newline_flex(segment, newline_flex)

    pieces: list[str] = []
    last = 0
    for m in _AUTO_ATTR_RE.finditer(segment):
        pieces.append(
            _escape_with_newline_flex(segment[last : m.start()], newline_flex)
        )
        attr = m.group(1).lower()
        if attr == "pid":
            pieces.append(r'pid=["\']\d+["\']')
        else:
            pieces.append(r'position=["\'][^"\']*["\']')
        last = m.end()
    pieces.append(_escape_with_newline_flex(segment[last:], newline_flex))
    return "".join(pieces)


def _build_needle_regex(
    needle: str,
    *,
    newline_flex: bool,
    pid_auto: bool,
    to_wildcard: bool,
) -> str:
    if to_wildcard and "[to]" in needle:
        prefix, suffix = needle.split("[to]", 1)
        left = _segment_to_regex(prefix, newline_flex=newline_flex, pid_auto=pid_auto)
        right = _segment_to_regex(suffix, newline_flex=newline_flex, pid_auto=pid_auto)
        return left + r".*?" + right
    return _segment_to_regex(needle, newline_flex=newline_flex, pid_auto=pid_auto)


@lru_cache(maxsize=2048)
def _compile_needle_rx(
    needle: str, newline_flex: bool, pid_auto: bool, to_wildcard: bool
) -> re.Pattern[str]:
    return re.compile(
        _build_needle_regex(
            needle,
            newline_flex=newline_flex,
            pid_auto=pid_auto,
            to_wildcard=to_wildcard,
        ),
        re.DOTALL,
    )


@lru_cache(maxsize=2048)
def _compile_needle_rx_b(
    needle: str, newline_flex: bool, pid_auto: bool, to_wildcard: bool
) -> re.Pattern[bytes]:
    pattern = _build_needle_regex(
        needle,
        newline_flex=newline_flex,
        pid_auto=pid_auto,
        to_wildcard=to_wildcard,
    )
    return re.compile(pattern.encode("utf-8"), re.DOTALL)


def _quote_variants(needle: str) -> list[str]:
    variants: list[str] = []
    if '"' in needle:
        variants.append(needle.replace('"', "'"))
    if "'" in needle:
        variants.append(needle.replace("'", '"'))
    return variants


# ---------------------------------------------------------------------------
# Generic buffered scanners (one C-level pass, bisect span mapping)
# ---------------------------------------------------------------------------


def _scan_exact(
    table: _SpanTable,
    needle: str,
    matched: set[tuple[str, str]],
    results: list[LocationMatch],
    mode: str,
    *,
    allowed: Optional[frozenset[str]] = None,
) -> None:
    spans = table.spans
    if not spans or not needle:
        return
    buf = table.buf
    starts = table.starts
    pos = spans[0][0]
    end_limit = spans[-1][1]
    nlen = len(needle)

    while pos < end_limit:
        idx = buf.find(needle, pos, end_limit)
        if idx == -1:
            break
        si = bisect_right(starts, idx) - 1
        if si >= 0:
            sp = spans[si]
            bstart, bend, base, region, name, _order = sp
            if idx < bend:
                if idx + nlen <= bend:
                    if allowed is None or region in allowed:
                        key = (region, name)
                        if key not in matched:
                            matched.add(key)
                            offset = base if table.fixed else base + (idx - bstart)
                            results.append(
                                LocationMatch(region, name, offset, mode)
                            )
                # Skip the remainder of this container: we only report the
                # first match per container.
                pos = bend
                continue
        nxt = bisect_right(starts, idx)
        if nxt >= len(spans):
            break
        pos = starts[nxt]


def _scan_exact_bytes(
    table: _ByteSpanTable,
    needle: str,
    matched: set[tuple[str, str]],
    results: list[LocationMatch],
    mode: str,
    *,
    allowed: Optional[frozenset[str]] = None,
) -> None:
    """C-speed exact search over a UTF-8 bytes table (``bytes.find``)."""
    spans = table.spans
    if not spans or not needle:
        return
    needle_b = needle.encode("utf-8")
    needle_addr = _bytes_addr(needle_b)
    nlen = len(needle_b)
    buf = table.buf
    starts = table.starts
    pos = spans[0][0]
    end_limit = spans[-1][1]

    while pos < end_limit:
        idx = _mem_find(table, needle_b, needle_addr, pos, end_limit)
        if idx == -1:
            break
        si = bisect_right(starts, idx) - 1
        if si >= 0:
            sp = spans[si]
            bstart, bend, base, region, name, _order = sp
            if idx < bend:
                if idx + nlen <= bend:
                    if allowed is None or region in allowed:
                        key = (region, name)
                        if key not in matched:
                            matched.add(key)
                            if table.fixed:
                                offset = base
                            else:
                                char_pos = table.utf8map.byte_to_char(idx)
                                offset = base + char_pos
                            results.append(
                                LocationMatch(region, name, offset, mode)
                            )
                pos = bend
                continue
        nxt = bisect_right(starts, idx)
        if nxt >= len(spans):
            break
        pos = starts[nxt]


def _flex_guard(needle: str, buf_bytes: bytes) -> bool:
    """Cheap necessary-condition guard before running a fallback regex.

    Every fallback mode (newline flexibility, ``[to]`` wildcard, pid="auto")
    requires each literal segment of the needle (split on newlines, ``[to]``
    and auto-attribute placeholders) to appear verbatim in the buffer.
    Checking the longest segment with C-speed ``bytes.find`` rejects stale
    anchors before paying for a regex scan over a multi-MB buffer.
    """
    has_to = "[to]" in needle
    has_nl = "\n" in needle
    has_pid = bool(_PID_AUTO_RE.search(needle))
    if not (has_to or has_nl or has_pid):
        return False
    cleaned = _AUTO_ATTR_RE.sub("\x00", needle)
    if has_nl:
        line_segments = [seg.strip(" \t") for seg in cleaned.split("\n")]
    else:
        line_segments = [cleaned]
    parts: list[str] = []
    for segment in line_segments:
        parts.extend(re.split(r"\[to\]|\x00", segment))
    segments = sorted({p for p in parts if p}, key=len, reverse=True)[:3]
    if not segments:
        return True
    for segment in segments:
        if segment.encode("utf-8") not in buf_bytes:
            return False
    return True


def _scan_regex(
    table: _SpanTable,
    rx: re.Pattern[str],
    matched: set[tuple[str, str]],
    results: list[LocationMatch],
    mode_fn: Callable[[re.Match[str]], str],
    *,
    allowed: Optional[frozenset[str]] = None,
) -> None:
    spans = table.spans
    if not spans:
        return
    buf = table.buf
    starts = table.starts
    pos = spans[0][0]
    end_limit = spans[-1][1]

    while pos < end_limit:
        m = rx.search(buf, pos, end_limit)
        if m is None:
            break
        ms, me = m.start(), m.end()
        si = bisect_right(starts, ms) - 1
        if si >= 0:
            sp = spans[si]
            bstart, bend, base, region, name, _order = sp
            if ms < bend:
                if me <= bend:
                    if allowed is None or region in allowed:
                        key = (region, name)
                        if key not in matched:
                            matched.add(key)
                            offset = (
                                base if table.fixed else base + (ms - bstart)
                            )
                            results.append(
                                LocationMatch(region, name, offset, mode_fn(m))
                            )
                pos = bend
                continue
        nxt = bisect_right(starts, ms)
        if nxt >= len(spans):
            break
        pos = starts[nxt]
        if ms == me and pos <= ms:
            pos = ms + 1


def _scan_to_wildcard(
    table: _SpanTable,
    prefix_rx: re.Pattern[str],
    suffix_rx: re.Pattern[str],
    matched: set[tuple[str, str]],
    results: list[LocationMatch],
    mode: str,
    *,
    allowed: Optional[frozenset[str]] = None,
) -> None:
    """Scan ``prefix [to] suffix`` once, confined to one container span."""
    spans = table.spans
    if not spans:
        return
    buf = table.buf
    starts = table.starts
    pos = spans[0][0]
    end_limit = spans[-1][1]

    while pos < end_limit:
        pm = prefix_rx.search(buf, pos, end_limit)
        if pm is None:
            break
        ps, pe = pm.start(), pm.end()
        si = bisect_right(starts, ps) - 1
        if si >= 0:
            sp = spans[si]
            bstart, bend, base, region, name, _order = sp
            if ps < bend:
                if pe <= bend:
                    if allowed is None or region in allowed:
                        key = (region, name)
                        if key not in matched:
                            sm = suffix_rx.search(buf, pe, bend)
                            if sm is not None:
                                matched.add(key)
                                offset = (
                                    base if table.fixed else base + (ps - bstart)
                                )
                                results.append(
                                    LocationMatch(region, name, offset, mode)
                                )
                pos = bend
                continue
        nxt = bisect_right(starts, ps)
        if nxt >= len(spans):
            break
        pos = starts[nxt]
        if ps == pe and pos <= ps:
            pos = ps + 1


def _apply_flexible(
    table: _SpanTable,
    needle: str,
    allow_newline_flex: bool,
    allow_pid_auto: bool,
    matched: set[tuple[str, str]],
    results: list[LocationMatch],
    *,
    mode_newline: str,
    mode_to: str,
    mode_pid: str,
    allowed: Optional[frozenset[str]] = None,
) -> None:
    """Run the three fallback modes once each over the joined buffer."""
    if not table.spans:
        return

    # 1. Newline whitespace flexibility (exact newline count; no pid/[to]).
    if allow_newline_flex and "\n" in needle:
        rx = _compile_needle_rx(needle, True, False, False)
        _scan_regex(
            table,
            rx,
            matched,
            results,
            lambda _m: mode_newline,
            allowed=allowed,
        )

    # 2. [to] wildcard, confined to a single container (no cross-passage match).
    if "[to]" in needle:
        prefix, suffix = needle.split("[to]", 1)
        prx = _compile_needle_rx(
            prefix, allow_newline_flex, allow_pid_auto, False
        )
        srx = _compile_needle_rx(
            suffix, allow_newline_flex, allow_pid_auto, False
        )
        _scan_to_wildcard(
            table, prx, srx, matched, results, mode_to, allowed=allowed
        )

    # 3. pid="auto" / position="auto" attribute fallback.
    if allow_pid_auto and _PID_AUTO_RE.search(needle):
        rx = _compile_needle_rx(needle, allow_newline_flex, True, False)
        _scan_regex(
            table,
            rx,
            matched,
            results,
            lambda _m: mode_pid,
            allowed=allowed,
        )


def _scan_regex_bytes(
    table: _ByteSpanTable,
    rx: re.Pattern[bytes],
    matched: set[tuple[str, str]],
    results: list[LocationMatch],
    mode: str,
    *,
    allowed: Optional[frozenset[str]] = None,
) -> None:
    spans = table.spans
    if not spans:
        return
    buf = table.buf
    starts = table.starts
    pos = spans[0][0]
    end_limit = spans[-1][1]

    while pos < end_limit:
        m = rx.search(buf, pos, end_limit)
        if m is None:
            break
        ms, me = m.start(), m.end()
        si = bisect_right(starts, ms) - 1
        if si >= 0:
            sp = spans[si]
            bstart, bend, base, region, name, _order = sp
            if ms < bend:
                if me <= bend:
                    if allowed is None or region in allowed:
                        key = (region, name)
                        if key not in matched:
                            matched.add(key)
                            if table.fixed:
                                offset = base
                            else:
                                offset = base + table.utf8map.byte_to_char(ms)
                            results.append(
                                LocationMatch(region, name, offset, mode)
                            )
                pos = bend
                continue
        nxt = bisect_right(starts, ms)
        if nxt >= len(spans):
            break
        pos = starts[nxt]
        if ms == me and pos <= ms:
            pos = ms + 1


def _scan_to_wildcard_bytes(
    table: _ByteSpanTable,
    prefix_rx: re.Pattern[bytes],
    suffix_rx: re.Pattern[bytes],
    matched: set[tuple[str, str]],
    results: list[LocationMatch],
    mode: str,
    *,
    allowed: Optional[frozenset[str]] = None,
) -> None:
    spans = table.spans
    if not spans:
        return
    buf = table.buf
    starts = table.starts
    pos = spans[0][0]
    end_limit = spans[-1][1]

    while pos < end_limit:
        pm = prefix_rx.search(buf, pos, end_limit)
        if pm is None:
            break
        ps, pe = pm.start(), pm.end()
        si = bisect_right(starts, ps) - 1
        if si >= 0:
            sp = spans[si]
            bstart, bend, base, region, name, _order = sp
            if ps < bend:
                if pe <= bend:
                    if allowed is None or region in allowed:
                        key = (region, name)
                        if key not in matched:
                            sm = suffix_rx.search(buf, pe, bend)
                            if sm is not None:
                                matched.add(key)
                                if table.fixed:
                                    offset = base
                                else:
                                    offset = base + table.utf8map.byte_to_char(ps)
                                results.append(
                                    LocationMatch(region, name, offset, mode)
                                )
                pos = bend
                continue
        nxt = bisect_right(starts, ps)
        if nxt >= len(spans):
            break
        pos = starts[nxt]
        if ps == pe and pos <= ps:
            pos = ps + 1


def _apply_flexible_bytes(
    table: _ByteSpanTable,
    needle: str,
    allow_newline_flex: bool,
    allow_pid_auto: bool,
    matched: set[tuple[str, str]],
    results: list[LocationMatch],
    *,
    mode_newline: str,
    mode_to: str,
    mode_pid: str,
    allowed: Optional[frozenset[str]] = None,
) -> None:
    """Byte-regex equivalent of ``_apply_flexible`` (faster on large buffers)."""
    if not table.spans:
        return

    if allow_newline_flex and "\n" in needle:
        rx = _compile_needle_rx_b(needle, True, False, False)
        _scan_regex_bytes(
            table, rx, matched, results, mode_newline, allowed=allowed
        )

    if "[to]" in needle:
        prefix, suffix = needle.split("[to]", 1)
        prx = _compile_needle_rx_b(
            prefix, allow_newline_flex, allow_pid_auto, False
        )
        srx = _compile_needle_rx_b(
            suffix, allow_newline_flex, allow_pid_auto, False
        )
        _scan_to_wildcard_bytes(
            table, prx, srx, matched, results, mode_to, allowed=allowed
        )

    if allow_pid_auto and _PID_AUTO_RE.search(needle):
        rx = _compile_needle_rx_b(needle, allow_newline_flex, True, False)
        _scan_regex_bytes(
            table, rx, matched, results, mode_pid, allowed=allowed
        )


def _sort_and_cache(
    tables: _IndexTables,
    results: list[LocationMatch],
) -> list[LocationMatch]:
    results.sort(
        key=lambda m: tables.order_map.get((m.region, m.target_name), 999999)
    )
    return results


# ---------------------------------------------------------------------------
# Public locators
# ---------------------------------------------------------------------------


def locate_needle(
    index: CanonicalIndex,
    needle: str,
    *,
    allow_quote_fallback: bool = True,
    allow_newline_flex: bool = True,
    allow_pid_auto: bool = True,
) -> list[LocationMatch]:
    """Locate ``needle`` across head/sugarcube, JS, CSS and passages.

    Head and SugarCube engine matches are returned first so the classifier can
    flag T3/BL7 boundary violations.
    """
    if not needle:
        return []

    tables = _get_tables(index)
    key = (needle, allow_quote_fallback, allow_newline_flex, allow_pid_auto)
    cached = tables.needle_cache.get(key)
    if cached is not None:
        return list(cached)

    results: list[LocationMatch] = []
    matched: set[tuple[str, str]] = set()

    # 1. Exact raw scan over JS/CSS/passages first (one memmem/bytes.find
    #    pass).  <head> and the SugarCube engine are scanned only when the
    #    story regions had no exact hit, so T3/BL7 probes are still caught
    #    while ordinary passage/JS targets avoid the 13 MB head scan.
    _scan_exact_bytes(tables.flex_b, needle, matched, results, "exact")
    exact_story = bool(results)
    if not exact_story:
        _scan_exact_bytes(tables.head_b, needle, matched, results, "exact")
        _scan_exact_bytes(tables.sugar_b, needle, matched, results, "exact")

    # 2. Flexible raw scan over JS/CSS/passages only.  It is a single regex
    #    pass; skip it entirely when an exact raw story match already exists
    #    (the exact location is what the classifier routes on) and guard with
    #    the longest literal segment before paying for the pass.
    if not exact_story and _flex_guard(needle, tables.flex_bytes):
        _apply_flexible_bytes(
            tables.flex_b,
            needle,
            allow_newline_flex,
            allow_pid_auto,
            matched,
            results,
            mode_newline="whitespace_newline",
            mode_to="regex",
            mode_pid="pid_auto",
        )

    # 3. JS quote fallback (only when no JS module matched exactly/flexibly).
    if allow_quote_fallback and not any(
        m.region == "js" for m in results
    ):
        variants = _quote_variants(needle)
        if variants:
            # Quick gate: skip variants that cannot match flexible modes too.
            js_allowed = frozenset({"js"})
            for variant in variants:
                _scan_exact_bytes(
                    tables.js_b,
                    variant,
                    matched,
                    results,
                    "quote_fallback",
                    allowed=js_allowed,
                )
                if (
                    (allow_newline_flex and "\n" in variant)
                    or "[to]" in variant
                    or (allow_pid_auto and _PID_AUTO_RE.search(variant))
                ) and _flex_guard(variant, tables.js_bytes):
                    _apply_flexible_bytes(
                        tables.js_b,
                        variant,
                        allow_newline_flex,
                        allow_pid_auto,
                        matched,
                        results,
                        mode_newline="quote_fallback",
                        mode_to="quote_fallback",
                        mode_pid="quote_fallback",
                        allowed=js_allowed,
                    )

    # 4. Decoded passage bodies (exact via bytes.find; passages already
    #    matched in raw form are skipped via the shared ``matched`` set).
    _scan_exact_bytes(tables.dec_b, needle, matched, results, "decoded")
    passage_matched = any(m.region == "passage" for m in results)
    if (
        not passage_matched
        and _flex_guard(needle, tables.dec_bytes)
    ):
        _apply_flexible_bytes(
            tables.dec_b,
            needle,
            allow_newline_flex,
            allow_pid_auto,
            matched,
            results,
            mode_newline="decoded",
            mode_to="regex",
            mode_pid="pid_auto",
        )
        passage_matched = any(m.region == "passage" for m in results)

    # 5. Open-tag + decoded-body combination (only anchors that include '>').
    if ">" in needle and not passage_matched:
        dec_full = tables.get_dec_full()
        _scan_exact_bytes(dec_full, needle, matched, results, "decoded")
        if (
            not any(m.region == "passage" for m in results)
            and _flex_guard(needle, dec_full.buf)
        ):
            _apply_flexible_bytes(
                dec_full,
                needle,
                allow_newline_flex,
                allow_pid_auto,
                matched,
                results,
                mode_newline="decoded",
                mode_to="decoded",
                mode_pid="decoded",
            )

    _sort_and_cache(tables, results)
    tables.needle_cache[key] = tuple(results)
    return results


def locate_regex(index: CanonicalIndex, pattern: str) -> list[LocationMatch]:
    """Locate a regular expression across head/sugarcube, JS, CSS and passages."""
    try:
        rx = re.compile(pattern, re.DOTALL)
    except re.error:
        return []

    tables = _get_tables(index)
    cached = tables.regex_cache.get(pattern)
    if cached is not None:
        return list(cached)

    results: list[LocationMatch] = []
    matched: set[tuple[str, str]] = set()
    lf = index.raw_html_lf

    m = rx.search(lf, 0, index.story_start)
    if m:
        results.append(LocationMatch("head", "<head>", m.start(), "regex"))
    m = rx.search(lf, index.sugarcube_start, index.sugarcube_end)
    if m:
        results.append(
            LocationMatch("sugarcube", "script-sugarcube", m.start(), "regex")
        )

    # Raw JS/CSS/passages (one pass), then decoded passage bodies.
    _scan_regex(
        tables.flex, rx, matched, results, lambda _m: "regex"
    )
    _scan_regex(
        tables.dec, rx, matched, results, lambda _m: "regex"
    )

    _sort_and_cache(tables, results)
    tables.regex_cache[pattern] = tuple(results)
    return results


@lru_cache(maxsize=1024)
def _function_pattern(func_name: str) -> re.Pattern[str]:
    name = re.escape(func_name)
    return re.compile(
        r"(?:"
        r"\bfunction\s+" + name + r"\s*\("
        r"|(?:^|[^\w$.])(?:setup|window)\." + name
        + r"\s*=\s*(?:async\s+)?function\b"
        r"|(?:^|[^\w$.])(?:setup|window)\." + name
        + r"\s*=\s*(?:async\s+)?(?:\([^)]*\)|[A-Za-z_$][\w$]*)\s*=>"
        r"|(?:^|[\s;,(])" + name + r"\s*=\s*(?:async\s+)?function\b"
        r"|(?:^|[\s;,(])" + name
        + r"\s*=\s*(?:async\s+)?(?:\([^)]*\)|[A-Za-z_$][\w$]*)\s*=>"
        r"|(?:^|\n)[ \t]*(?:static\s+)?(?:async\s+)?" + name
        + r"\s*\([^)\n]*\)\s*\{"
        r")",
        re.MULTILINE,
    )


def _scan_js_regex_by_literal(
    tables: _IndexTables,
    literal: str,
    rx: re.Pattern[str],
    matched: set[tuple[str, str]],
    results: list[LocationMatch],
) -> None:
    """Find JS modules containing ``literal`` via bytes.find, then run ``rx``
    only on those (small) module contents.

    Running the heavy function/identifier regex across the whole 6 MB joined
    script buffer costs ~1s; the literal prefilter reduces it to one
    C-level ``bytes.find`` plus a regex on 1-2 candidate modules (~5 ms).
    """
    table = tables.js_b
    spans = table.spans
    if not spans or not literal:
        return
    needle_b = literal.encode("utf-8")
    needle_addr = _bytes_addr(needle_b)
    buf = table.buf
    starts = table.starts
    pos = spans[0][0]
    end_limit = spans[-1][1]
    index = tables.index

    while pos < end_limit:
        idx = _mem_find(table, needle_b, needle_addr, pos, end_limit)
        if idx == -1:
            break
        si = bisect_right(starts, idx) - 1
        if si >= 0:
            sp = spans[si]
            bstart, bend, base, region, name, _order = sp
            if idx < bend:
                key = (region, name)
                if key in matched:
                    pos = bend
                    continue
                mod = index.js_modules.get(name)
                if mod is not None:
                    char_concat = table.utf8map.byte_to_char(idx)
                    global_char = base + char_concat
                    local = global_char - mod.start
                    lo = max(0, local - 200)
                    hi = min(len(mod.content), local + len(literal) + 600)
                    m = rx.search(mod.content, lo, hi)
                    if m is not None:
                        matched.add(key)
                        results.append(
                            LocationMatch(
                                "js", name, mod.start + m.start(), "regex"
                            )
                        )
                        # First definition per module is enough.
                        pos = bend
                        continue
                # This occurrence did not validate; try the next one.
                pos = idx + len(needle_b)
                continue
        nxt = bisect_right(starts, idx)
        if nxt >= len(spans):
            break
        pos = starts[nxt]


def locate_function(index: CanonicalIndex, func_name: str) -> list[LocationMatch]:
    """Locate JS function definitions for ``func_name`` across JS modules."""
    if not func_name:
        return []
    tables = _get_tables(index)
    cached = tables.function_cache.get(func_name)
    if cached is not None:
        return list(cached)

    rx = _function_pattern(func_name)
    results: list[LocationMatch] = []
    matched: set[tuple[str, str]] = set()
    _scan_js_regex_by_literal(tables, func_name, rx, matched, results)
    _sort_and_cache(tables, results)
    tables.function_cache[func_name] = tuple(results)
    return results


@lru_cache(maxsize=1024)
def _identifier_pattern(ident: str) -> re.Pattern[str]:
    name = re.escape(ident)
    return re.compile(
        r"(?:"
        r"\b(?:const|let|var)\s+" + name + r"\s*="
        r"|\bclass\s+" + name + r"\b"
        r"|\b(?:setup|window)\." + name + r"\s*="
        r"|(?:^|[\s;,(])" + name + r"\s*[:=]\s*(?:\[|\{)"
        r"|\bfunction\s+" + name + r"\s*\("
        r")",
        re.MULTILINE,
    )


def locate_identifier_in_js(
    index: CanonicalIndex, ident: str
) -> list[LocationMatch]:
    """Locate a JS module that defines an array/object/class/var ``ident``."""
    if not ident:
        return []
    tables = _get_tables(index)
    cached = tables.ident_cache.get(ident)
    if cached is not None:
        return list(cached)

    rx = _identifier_pattern(ident)
    results: list[LocationMatch] = []
    matched: set[tuple[str, str]] = set()
    _scan_js_regex_by_literal(tables, ident, rx, matched, results)
    _sort_and_cache(tables, results)
    tables.ident_cache[ident] = tuple(results)
    return results
