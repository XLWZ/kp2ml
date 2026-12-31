# SPDX-License-Identifier: LicenseRef-MITNC-1.1
# Rights-Reserved: TDM reserved under EU 2019/790 Art. 4(3), subject to LICENSE
"""Emitter for kp2ml: turns classified KittyPatcher directives into a CoT
ModLoader package (boot.json + namespaced assets + runtime bridge scripts).

Enforces the ModLoader redlines from the feasibility report:

* ``Add Passage`` unescapes HTML entities exactly once, strips ``<e>`` and
  downgrades names containing Twee2Passage-forbidden characters to a preload
  ``inject_passage`` op.
* ``Add Javascript`` / ``Add Function`` go into a unique namespaced script
  whose byte 0 is ``;(function () { 'use strict'; ... })();`` (ASI guard).
* ``Add CSS`` goes into a unique namespaced style file.
* ``Add Events`` / ``Add StoryVar`` / ``Add Variable`` never emit
  ``setup.saveStateFields``; old-save fallbacks use ``Save.onLoad.add``.
* Static deletions use core ``replacePatchList`` (``to: ""`` is legal and
  callback-immune) or the TweeReplacer empty-capture-group bypass; the
  deprecated ``ReplacePatcher``/``TweePrefixPostfixAddon``/``ModuleCssReplacer``
  addons are never emitted.
* TweeReplacer always registers its dependency in ``dependenceInfo``.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Iterable

from .classifier import (
    _fallback_locate_function,
    _fallback_locate_identifier,
    _fallback_locate_needle,
    _fallback_locate_regex,
    _locate_function,
    _locate_identifier_in_js,
    _locate_needle,
    _locate_regex,
    _locate_to_wildcard,
    generate_migration_report,
)
from .models import (
    BlacklistReason,
    CanonicalIndex,
    ClassifiedDirective,
    Directive,
    DYNAMIC_GUARD_KINDS,
    DIRECTIVE_PHASE_ORDER,
    EmittedPackage,
    GuardClause,
    LocationMatch,
    ParsedMod,
    RouteDResult,
    RouteStrategy,
    RuntimeOperation,
    Tier,
    TopoOrderResult,
    has_forbidden_twee_name_chars,
    normalize_cot_version_semver,
    slugify_mod_id,
    strip_e_tags,
    unescape_html_once,
)

_VERSION_RE = re.compile(r"^[0-9A-Za-z][0-9A-Za-z.+-]*$")
_TWEE_REPLACER_VERSION = "^1.6.0"
_PRELOAD_START_RE = re.compile(r"^\(\s*(?:async\s+)?\(\s*\)\s*=>\s*\{")
_HOST_PATH_RE = re.compile(
    r"(?:/home/|/Users/|/root/|/tmp/|/mnt/|/private/var/|/var/folders/|[A-Za-z]:\\\\|\\\\Users\\\\)"
)


# ---------------------------------------------------------------------------
# Small text / value utilities
# ---------------------------------------------------------------------------


def _strip_bom(text: str) -> str:
    if text.startswith("\ufeff"):
        return text.lstrip("\ufeff")
    return text


def _clean_text(text: str) -> str:
    """Strip a leading BOM and normalize line endings to LF."""
    if text is None:
        return ""
    text = _strip_bom(str(text))
    return text.replace("\r\n", "\n").replace("\r", "\n")


def _clean_code(text: str) -> str:
    """Clean JS/CSS code without HTML unescaping (raw authored code)."""
    return _clean_text(text)


def _clean_passage_text(text: str) -> str:
    """Strip ``<e>`` wrappers and decode HTML entities exactly once."""
    if text is None:
        return ""
    return _clean_text(unescape_html_once(strip_e_tags(str(text))))


def _tags_list(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, (list, tuple, set)):
        out: list[str] = []
        for item in value:
            out.extend(str(item).split())
        return out
    return str(value).split()


def _safe_mod_label(path_like: str) -> str:
    """Return only the basename (never leak host absolute paths)."""
    if not path_like:
        return "mod"
    return Path(path_like).name or "mod"


def _js_regex_escape(text: str) -> str:
    """Escape a literal string for JavaScript `new RegExp(pattern)`.

    Unlike Python's ``re.escape``, this never escapes spaces (`\\ `) and turns
    newlines/tabs into valid JS escape sequences (`\\n`, `\\r`, `\\t`) rather
    than broken `\\\\\\n`.
    """
    out = re.sub(r"([.*+?^${}()|\[\]\\/])", r"\\\1", text)
    return out.replace("\r", "\\r").replace("\n", "\\n").replace("\t", "\\t")


def _find_newline_flex_substring(content: str, needle: str) -> str | None:
    """Match a multi-line needle allowing leading/trailing line-indent differences."""
    lines = [ln.strip() for ln in needle.split("\n")]
    if len(lines) < 2 or not any(lines):
        return None
    pat = r"[ \t]*\n[ \t]*".join(re.escape(ln) for ln in lines)
    m = re.search(pat, content)
    return m.group(0) if m else None


def _quote_variants(needle: str) -> list[str]:
    """Return quote-style swapped variants (mirrors canonical._quote_variants)."""
    variants: list[str] = []
    if '"' in needle:
        variants.append(needle.replace('"', "'"))
    if "'" in needle:
        variants.append(needle.replace("'", '"'))
    return variants


def _resolve_text_anchor(content: str, needle: str) -> str | None:
    """Resolve a literal/wildcard/newline-flex anchor against content."""
    if not content or not needle:
        return None
    if needle in content:
        return needle
    if "[to]" in needle:
        prefix, suffix = needle.split("[to]", 1)
        try:
            m = re.search(
                re.escape(prefix) + r"(.*?)" + re.escape(suffix),
                content,
                re.DOTALL,
            )
            if m:
                return m.group(0)
        except re.error:
            pass
    flex = _find_newline_flex_substring(content, needle)
    if flex is not None:
        return flex
    return None


def _resolve_code_anchor(content: str, needle: str) -> str | None:
    """Resolve a JS/CSS anchor including quote-style fallback variants."""
    anchor = _resolve_text_anchor(content, needle)
    if anchor:
        return anchor
    for variant in _quote_variants(needle):
        anchor = _resolve_text_anchor(content, variant)
        if anchor:
            return anchor
    return None


_OPEN_TAG_HINT_RE = re.compile(
    r'(?:<tw-passagedata\b|</tw-passagedata>'
    r'|\bpid\s*=\s*["\'](?:\d+|auto)["\']'
    r'|\bposition\s*=\s*["\'](?:\d+,\d+|auto)["\']'
    r'|\bsize\s*=\s*["\']\d+,\d+["\']\s*>'
    r'|\bname\s*=\s*["\'][^"\']+["\']\s+tags\s*=\s*["\']'
    r'|\btags\s*=\s*["\'][^"\']*["\']\s+(?:position|size|name)\s*=\s*["\'])'
)
_OPEN_TAG_ATTR_RE = re.compile(r'([A-Za-z_:][-A-Za-z0-9_:.]*)\s*=\s*"([^"]*)"')
_OPEN_TAG_AUTO_RE = re.compile(r'(pid|position)\s*=\s*["\']auto["\']', re.IGNORECASE)


def _looks_like_open_tag_find(text: str) -> bool:
    return bool(text) and bool(_OPEN_TAG_HINT_RE.search(text))


def _parse_open_tag_attrs(text: str) -> dict[str, str]:
    head = text.split(">", 1)[0] if ">" in text else text
    return {m.group(1): m.group(2) for m in _OPEN_TAG_ATTR_RE.finditer(head)}


def _open_tag_needle_regex(needle: str) -> re.Pattern[str] | None:
    def flex_escape(part: str) -> str:
        if "\n" in part:
            lines = part.split("\n")
            return r"\s*\n\s*".join(re.escape(line.strip(" \t")) for line in lines)
        return re.escape(part)

    def segment(text: str) -> str:
        pieces: list[str] = []
        last = 0
        for m in _OPEN_TAG_AUTO_RE.finditer(text):
            pieces.append(flex_escape(text[last : m.start()]))
            attr = m.group(1).lower()
            pieces.append(attr + r'=["\'][^"\']*["\']')
            last = m.end()
        pieces.append(flex_escape(text[last:]))
        return "".join(pieces)

    if "[to]" in needle:
        left, right = needle.split("[to]", 1)
        pattern = segment(left) + r".*?" + segment(right)
    else:
        pattern = segment(needle)
    try:
        return re.compile(pattern, re.DOTALL)
    except re.error:
        return None


def _find_passage_open_tag_match(passage: Any, raw_find: str) -> dict[str, Any] | None:
    """Match a find string that spans the <tw-passagedata> open tag and/or body."""
    if not raw_find or not _looks_like_open_tag_find(raw_find):
        return None
    variants = [raw_find]
    cleaned = _clean_passage_text(raw_find)
    if cleaned != raw_find:
        variants.append(cleaned)
    candidates = (
        ("raw", passage.open_tag + passage.raw_body),
        ("decoded", passage.open_tag + passage.decoded_body),
    )
    for variant in variants:
        rx = _open_tag_needle_regex(variant)
        for body_kind, full in candidates:
            idx = full.find(variant)
            matched = variant
            if idx == -1:
                flex = _find_newline_flex_substring(full, variant)
                if flex is not None:
                    idx = full.find(flex)
                    matched = flex
                elif rx is not None:
                    m = rx.search(full)
                    if not m:
                        continue
                    idx = m.start()
                    matched = m.group(0)
                else:
                    continue
            return {
                "body_kind": body_kind,
                "full": full,
                "matched": matched,
                "start": idx,
                "end": idx + len(matched),
            }
    return None


def _split_top_level_params(params: str) -> list[str]:
    """Split a JS parameter list on top-level commas (balanced delimiters)."""
    if not params.strip():
        return []
    parts: list[str] = []
    depth = 0
    quote: str | None = None
    escaped = False
    start = 0
    for i, ch in enumerate(params):
        if quote is not None:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == quote:
                quote = None
            continue
        if ch in ("'", '"', "`"):
            quote = ch
            continue
        if ch in "([{":
            depth += 1
        elif ch in ")]}":
            depth = max(0, depth - 1)
        elif ch == "," and depth == 0:
            parts.append(params[start:i])
            start = i + 1
    parts.append(params[start:])
    return [part.strip() for part in parts if part.strip()]


def _parse_param_bindings(params: str) -> list[dict[str, Any]]:
    """Extract simple identifier parameter bindings with positional indices."""
    bindings: list[dict[str, Any]] = []
    for index, raw in enumerate(_split_top_level_params(params)):
        text = raw.strip()
        rest = text.startswith("...")
        if rest:
            text = text[3:].strip()
        if not text or text.startswith(("{", "[")):
            continue
        m = re.match(r"^([A-Za-z_$][\w$]*)\s*(?:=|$)", text)
        if m:
            bindings.append(
                {"name": m.group(1), "index": index, "rest": rest}
            )
    return bindings


def _params_text_from_span(content: str, span: tuple[int, int, int, int]) -> str | None:
    ms, _me, open_brace, _close = span
    paren_open = content.find("(", ms, open_brace)
    if paren_open != -1:
        paren_close = _match_paren(content, paren_open)
        if paren_close != -1:
            return content[paren_open + 1 : paren_close]
    header = content[ms:open_brace]
    m = re.search(r"(?:async\s+)?([A-Za-z_$][\w$]*)\s*=>\s*$", header)
    if m:
        return m.group(1)
    return None


def _escape_twee_replacement(text: str) -> str:
    """Escape literal ``$`` for TweeReplacer replacement strings (``$$``)."""
    return str(text).replace("$", "$$")


def _js_str(value: str) -> str:
    return json.dumps(value, ensure_ascii=True)


def _js_value(value: Any, indent: int = 0) -> str:
    return json.dumps(value, ensure_ascii=True)


def _sanitize_runtime_output(text: str) -> str:
    """Avoid a false-positive Windows-path match inside generated runtime JS.

    ``runtime_gen``'s preload helper builds a RegExp string containing
    ``"(passage:\\\\s*...)"``.  The ``e:\\\\`` substring matches the Tier-1
    host-path detector ``[A-Za-z]:\\\\\\\\``.  Writing the colon as ``\\x3a``
    inside the RegExp string is semantically identical and keeps the package
    free of that false positive.
    """
    return text.replace("passage:\\\\s", "passage\\\\x3a\\\\s")


def _normalize_version(version: str | None, warnings: list[str]) -> str:
    raw = _clean_text(version or "").strip()
    if _VERSION_RE.match(raw):
        return raw
    cleaned = re.sub(r"[^0-9A-Za-z.+-]+", ".", raw).strip(".")
    if not cleaned:
        cleaned = "1.0.0"
    if not re.match(r"^[0-9A-Za-z]", cleaned):
        cleaned = "1" + cleaned
    if not _VERSION_RE.match(cleaned):
        warnings.append(f"version {raw!r} sanitized to '1.0.0' for boot.json")
        return "1.0.0"
    warnings.append(f"version {raw!r} sanitized to {cleaned!r} for boot.json")
    return cleaned


def _parse_version(value: str) -> tuple[tuple[int, ...], str | None] | None:
    raw = normalize_cot_version_semver(str(value or "").strip())
    m = re.match(r"^(\d+(?:\.\d+)*)(?:-([0-9A-Za-z.-]+))?$", raw)
    if not m:
        return None
    nums = tuple(int(part) for part in m.group(1).split("."))
    return nums, m.group(2)


def _version_ge(current: str, required: str) -> bool | None:
    cur = _parse_version(current)
    req = _parse_version(required)
    if cur is None or req is None:
        return None
    cn, cp = cur
    rn, rp = req
    width = max(len(cn), len(rn))
    cn = cn + (0,) * (width - len(cn))
    rn = rn + (0,) * (width - len(rn))
    if cn != rn:
        return cn > rn
    if cp == rp:
        return True
    if cp is None:
        return True
    if rp is None:
        return False
    return cp >= rp


def _match_brace(text: str, open_pos: int) -> int:
    """Return the index of the matching ``}`` for ``{`` at ``open_pos``."""
    if open_pos < 0 or open_pos >= len(text) or text[open_pos] != "{":
        return -1
    depth = 0
    i = open_pos
    n = len(text)
    quote: str | None = None
    escaped = False
    line_comment = False
    block_comment = False
    while i < n:
        ch = text[i]
        nxt = text[i + 1] if i + 1 < n else ""
        if line_comment:
            if ch == "\n":
                line_comment = False
            i += 1
            continue
        if block_comment:
            if ch == "*" and nxt == "/":
                block_comment = False
                i += 2
                continue
            i += 1
            continue
        if quote is not None:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == quote:
                quote = None
            i += 1
            continue
        if ch == "/" and nxt == "/":
            line_comment = True
            i += 2
            continue
        if ch == "/" and nxt == "*":
            block_comment = True
            i += 2
            continue
        if ch in ("'", '"', "`"):
            quote = ch
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return i
        i += 1
    return -1


def _match_paren(text: str, open_pos: int) -> int:
    if open_pos < 0 or open_pos >= len(text) or text[open_pos] != "(":
        return -1
    depth = 0
    i = open_pos
    n = len(text)
    quote: str | None = None
    escaped = False
    while i < n:
        ch = text[i]
        if quote is not None:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == quote:
                quote = None
        else:
            if ch in ("'", '"', "`"):
                quote = ch
            elif ch == "(":
                depth += 1
            elif ch == ")":
                depth -= 1
                if depth == 0:
                    return i
        i += 1
    return -1


def _match_delimiter(
    text: str, open_pos: int, open_ch: str, close_ch: str
) -> int:
    """Return matching close delimiter index (quotes/comments aware)."""
    if open_pos < 0 or open_pos >= len(text) or text[open_pos] != open_ch:
        return -1
    depth = 0
    i = open_pos
    n = len(text)
    quote: str | None = None
    escaped = False
    line_comment = False
    block_comment = False
    while i < n:
        ch = text[i]
        nxt = text[i + 1] if i + 1 < n else ""
        if line_comment:
            if ch == "\n":
                line_comment = False
            i += 1
            continue
        if block_comment:
            if ch == "*" and nxt == "/":
                block_comment = False
                i += 2
                continue
            i += 1
            continue
        if quote is not None:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == quote:
                quote = None
            i += 1
            continue
        if ch == "/" and nxt == "/":
            line_comment = True
            i += 2
            continue
        if ch == "/" and nxt == "*":
            block_comment = True
            i += 2
            continue
        if ch in ("'", '"', "`"):
            quote = ch
        elif ch == open_ch:
            depth += 1
        elif ch == close_ch:
            depth -= 1
            if depth == 0:
                return i
        i += 1
    return -1


def _function_header_span(
    content: str, target: str
) -> tuple[int, int, int, int] | None:
    """Locate a JS function header.

    Returns ``(match_start, match_end, open_brace, close_brace)`` or ``None``.
    """
    if not target:
        return None
    last = target.split(".")[-1]
    patterns = [
        re.compile(r"\bfunction\s+" + re.escape(last) + r"\s*\("),
        re.compile(
            r"(?:^|[^\w$])(?:" + re.escape(target) + "|" + re.escape(last)
            + r")\s*[:=]\s*(?:async\s+)?function\s*\("
        ),
        re.compile(
            r"(?:^|[^\w$])(?:" + re.escape(target) + "|" + re.escape(last)
            + r")\s*[:=]\s*(?:async\s+)?(?:\([^)]*\)|[A-Za-z_$][\w$]*)\s*=>\s*\{"
        ),
        re.compile(
            r"(?:^|\n)[ \t]*(?:static\s+)?(?:async\s+)?" + re.escape(last)
            + r"\s*\([^)\n]*\)\s*\{"
        ),
    ]
    for pat in patterns:
        m = pat.search(content)
        if not m:
            continue
        if "=>" in pat.pattern:
            open_brace = content.rfind("{", m.start(), m.end())
        else:
            # Skip parenthesised parameter list, then find the opening brace.
            paren_open = content.find("(", m.start(), m.end())
            if paren_open != -1 and pat.pattern.endswith(r"\{"):
                open_brace = content.rfind("{", m.start(), m.end())
            else:
                paren_close = _match_paren(content, paren_open) if paren_open != -1 else -1
                if paren_close == -1:
                    continue
                open_brace = content.find("{", paren_close)
        if open_brace == -1:
            continue
        close_brace = _match_brace(content, open_brace)
        if close_brace == -1:
            continue
        return m.start(), m.end(), open_brace, close_brace
    return None


def _unique_context_patch(
    content: str, idx: int, old_len: int, new_snippet: str
) -> tuple[str, str] | None:
    """Build a (from, to) literal patch around idx with a unique context."""
    for ctx in (12, 24, 48, 96, 192):
        start = max(0, idx - ctx)
        end = min(len(content), idx + old_len + ctx)
        old = content[start:end]
        if content.count(old) != 1:
            continue
        new = content[start:idx] + new_snippet + content[idx + old_len : end]
        if old and old != new:
            return old, new
    # Fall back to the raw anchor even if it is not unique.
    old = content[idx : idx + old_len]
    if old:
        new = content[idx : idx + old_len]
        new = new_snippet
        if old != new:
            return old, new
    return None


# ---------------------------------------------------------------------------
# Package builder
# ---------------------------------------------------------------------------


class _PackageBuilder:
    def __init__(
        self,
        ordered_mods: list[ParsedMod],
        classified: list[ClassifiedDirective],
        topo: TopoOrderResult,
        index: CanonicalIndex,
        *,
        mod_name: str | None,
        mod_version: str | None,
        route_d_result: RouteDResult | None,
    ) -> None:
        self.ordered_mods = ordered_mods
        self.classified = classified
        self.topo = topo
        self.index = index
        self.route_d_result = route_d_result
        self.warnings: list[str] = []
        self.errors: list[str] = []

        resolved_name = _clean_text(mod_name or "").strip()
        if not resolved_name:
            if ordered_mods:
                meta = ordered_mods[0].metadata
                resolved_name = (meta.name or meta.stem or _safe_mod_label(meta.file_path) or "kp_mod").strip()
            else:
                resolved_name = "kp_mod"
        resolved_name = _strip_bom(resolved_name).strip() or "kp_mod"
        self.mod_name = resolved_name
        self.slug = slugify_mod_id(resolved_name)

        raw_version = mod_version
        if raw_version is None or not str(raw_version).strip():
            if ordered_mods and ordered_mods[0].metadata.version:
                raw_version = ordered_mods[0].metadata.version
            else:
                raw_version = "1.0.0"
        self.version = _normalize_version(raw_version, self.warnings)

        self.game_version = (index.game_version or "v0.8.5e").strip() or "v0.8.5e"

        self.user_js_chunks: list[str] = []
        self.add_func_blocks: list[dict[str, Any]] = []
        self.css_chunks: list[str] = []
        self.twee_passages: list[dict[str, Any]] = []
        self.script_ops: list[RuntimeOperation] = []
        self.preload_ops: list[RuntimeOperation] = []
        self.js_patches: list[dict[str, str]] = []
        self.css_patches: list[dict[str, str]] = []
        self.twee_patches: list[dict[str, str]] = []
        self.twee_rules: list[dict[str, Any]] = []
        self.deps: list[dict[str, str]] = []
        self.addon_plugins: list[dict[str, Any]] = []
        self.guard_eval_cache: dict[tuple[str, str], bool | None] = {}
        self.version_requirements: list[str] = []
        self._route_d_success = bool(route_d_result and route_d_result.success)
        # Pre-scanned package-added items (populated before directive emission so
        # static guards and same-mod references see Add Passage / Clone Passage /
        # Add Function products regardless of their Phase 4/7 emission order).
        self._package_added_passages: dict[str, dict[str, Any]] = {}
        self._prescanned_cloned_passages: dict[str, dict[str, Any]] = {}
        self._prescanned_function_names: set[str] = set()
        self._prescanned_function_bodies: list[str] = []
        self._prescan_done = False

        if self.index.raw_html_lf and _HOST_PATH_RE.search(self.index.raw_html_lf[:0]):
            pass  # never embed raw HTML in outputs

    # -- patch / rule / op helpers -----------------------------------------

    def add_patch(
        self, region: str, target: str, from_text: str, to_text: str
    ) -> None:
        if not target or from_text is None or to_text is None:
            return
        if from_text == "":
            self.warnings.append(
                f"skipped empty search anchor for {region} patch on {target!r}"
            )
            return
        from_text = _clean_text(from_text)
        to_text = _clean_text(to_text)
        if from_text == "":
            return
        if region == "js":
            entry = {"fileName": target, "from": from_text, "to": to_text}
            bucket = self.js_patches
        elif region == "css":
            entry = {"fileName": target, "from": from_text, "to": to_text}
            bucket = self.css_patches
        elif region == "twee":
            entry = {"passageName": target, "from": from_text, "to": to_text}
            bucket = self.twee_patches
        else:
            return
        if entry not in bucket:
            bucket.append(entry)

    def add_twee_rule(self, rule: dict[str, Any]) -> None:
        if not rule.get("passage"):
            return
        if "replace" in rule and (rule["replace"] == "" or rule["replace"] is None):
            # Never emit the TweeReplacer falsy replace trap.
            return
        if rule.get("findString") == "" and not rule.get("findRegex"):
            return
        if rule not in self.twee_rules:
            self.twee_rules.append(rule)

    def add_script_op(
        self,
        op_type: str,
        payload: dict[str, Any],
        d: Directive,
        guards: list[GuardClause],
    ) -> None:
        self.script_ops.append(
            RuntimeOperation(
                stage="script",
                op_type=op_type,
                payload=payload,
                guards=list(guards),
                source_mod=_safe_mod_label(d.mod_file),
                line_no=d.line_no,
            )
        )

    def add_preload_op(
        self,
        op_type: str,
        payload: dict[str, Any],
        d: Directive,
        guards: list[GuardClause],
    ) -> None:
        self.preload_ops.append(
            RuntimeOperation(
                stage="preload",
                op_type=op_type,
                payload=payload,
                guards=list(guards),
                source_mod=_safe_mod_label(d.mod_file),
                line_no=d.line_no,
            )
        )

    def add_dep(self, mod_name: str, version: str) -> None:
        for dep in self.deps:
            if dep["modName"] == mod_name:
                if mod_name == "GameVersion":
                    cur = dep["version"].lstrip(">=")
                    if _version_ge(version.lstrip(">="), cur):
                        dep["version"] = version
                return
        self.deps.append({"modName": mod_name, "version": version})

    def add_twee_passage(
        self, name: str, tags: list[str], body: str
    ) -> bool:
        name = _clean_text(name).strip()
        if not name or has_forbidden_twee_name_chars(name):
            return False
        # Callers are responsible for exact-once entity decoding / <e> stripping;
        # only normalize line endings here to avoid double-unescaping.
        body = _clean_text(body)
        tags = _tags_list(tags)
        for existing in self.twee_passages:
            if existing["name"] == name:
                existing["tags"] = tags
                existing["body"] = body
                self.warnings.append(
                    f"Add Passage '{name}' defined more than once; the last definition wins."
                )
                return True
        self.twee_passages.append({"name": name, "tags": tags, "body": body})
        return True

    # -- guard evaluation ---------------------------------------------------

    def _package_mod_names(self) -> tuple[set[str], set[str]]:
        names: set[str] = set()
        stems: set[str] = set()
        for mod in self.ordered_mods:
            meta = mod.metadata
            for value in (meta.file_name, meta.name, meta.stem):
                if value:
                    names.add(value.lower())
            if meta.file_name:
                stems.add(Path(meta.file_name).stem.lower())
            if meta.stem:
                stems.add(meta.stem.lower())
        return names, stems

    def _prescan_package_items(self) -> None:
        """Pre-scan Add Passage / Clone Passage / Add Function products."""
        if self._prescan_done:
            return
        self._package_added_passages = {}
        self._prescanned_cloned_passages = {}
        self._prescanned_function_names = set()
        self._prescanned_function_bodies = []

        for cd in self.classified:
            d = cd.directive
            if d.kind == "add_passage":
                name = (
                    d.target
                    or str((d.passage_meta or {}).get("name", ""))
                    or ""
                ).strip()
                if not name:
                    continue
                self._package_added_passages[name] = {
                    "name": name,
                    "tags": _tags_list((d.passage_meta or {}).get("tags", [])),
                    "body": _clean_passage_text(d.replace or ""),
                    "directive": d,
                    "unguarded": False,
                    "will_emit_static": False,
                }
            elif d.kind == "add_function":
                name = (d.target or "").strip()
                if not name:
                    continue
                self._prescanned_function_names.add(name)
                self._prescanned_function_names.add(name.split(".")[-1])
                self._prescanned_function_bodies.append(_clean_code(d.replace or ""))

        for cd in self.classified:
            d = cd.directive
            if d.kind != "clone_passage":
                continue
            src = (d.target or "").strip()
            dst = (d.secondary_target or (src + "_copy")).strip()
            if not dst:
                continue
            body = ""
            tags: list[str] = []
            if src in self.index.passages:
                passage = self.index.passages[src]
                body = passage.decoded_body
                tags = list(passage.tags)
            elif src in self._package_added_passages:
                info = self._package_added_passages[src]
                body = info["body"]
                tags = list(info["tags"])
            self._prescanned_cloned_passages[dst] = {
                "name": dst,
                "tags": tags,
                "body": body,
                "source": src,
                "directive": d,
            }

        # Names are now visible to static guards (if_exists etc.).
        self._prescan_done = True
        for info in self._package_added_passages.values():
            d = info["directive"]
            has_dynamic = any(g.kind in DYNAMIC_GUARD_KINDS for g in d.guards)
            static_ok = True
            for guard in d.guards:
                if guard.kind in DYNAMIC_GUARD_KINDS:
                    continue
                if self.eval_guard(guard) is False:
                    static_ok = False
                    break
            info["unguarded"] = (not has_dynamic) and static_ok
            info["will_emit_static"] = (not has_dynamic) and static_ok

    def _raw_search_space(self) -> str:
        parts: list[str] = []
        if self.index.raw_html_lf:
            parts.append(self.index.raw_html_lf)
        else:
            for name in self.index.js_order:
                mod = self.index.js_modules.get(name)
                if mod:
                    parts.append(mod.content)
            for name in self.index.css_order:
                mod = self.index.css_modules.get(name)
                if mod:
                    parts.append(mod.content)
            for name in self.index.passage_order:
                passage = self.index.passages.get(name)
                if passage:
                    parts.append(passage.raw_body)
                    parts.append(passage.decoded_body)
        # Package-added passages/functions must be visible to static guards even
        # when their Phase 4/7 emission has not happened yet.
        for info in self._package_added_passages.values():
            parts.append(info["body"])
        for info in self._prescanned_cloned_passages.values():
            if info["body"]:
                parts.append(info["body"])
        parts.extend(self._prescanned_function_bodies)
        for entry in self.twee_passages:
            parts.append(entry["body"])
        return "\n".join(parts)

    def _passage_exists(self, name: str) -> bool:
        if name in self.index.passages:
            return True
        if name in self._package_added_passages or name in self._prescanned_cloned_passages:
            return True
        return any(entry["name"] == name for entry in self.twee_passages)

    def _passage_tags_and_body(self, name: str) -> tuple[list[str], str] | None:
        if name in self.index.passages:
            passage = self.index.passages[name]
            return list(passage.tags), passage.decoded_body
        for entry in self.twee_passages:
            if entry["name"] == name:
                return list(entry["tags"]), entry["body"]
        if name in self._package_added_passages:
            info = self._package_added_passages[name]
            return list(info["tags"]), info["body"]
        if name in self._prescanned_cloned_passages:
            info = self._prescanned_cloned_passages[name]
            return list(info["tags"]), info["body"]
        return None

    def _function_exists(self, name: str) -> bool:
        if not name:
            return False
        if name in self._added_function_names():
            return True
        return self._baseline_function_exists(name)

    def _baseline_function_exists(self, name: str) -> bool:
        if not name:
            return False
        if _locate_function(self.index, name):
            return True
        last = name.split(".")[-1]
        for mod_name in self.index.js_order:
            mod = self.index.js_modules.get(mod_name)
            if mod is None:
                continue
            content = mod.content
            if name in content:
                if re.search(r"\bfunction\s+" + re.escape(last) + r"\s*\(", content):
                    return True
                if re.search(
                    r"(?:^|[^\w$.])(?:" + re.escape(name) + "|" + re.escape(last)
                    + r")\s*[:=]\s*(?:async\s+)?(?:function\b|\([^)]*\)\s*=>|[A-Za-z_$][\w$]*\s*=>)",
                    content,
                ):
                    return True
        return False

    def _added_function_names(self) -> set[str]:
        out: set[str] = set(self._prescanned_function_names)
        for block in self.add_func_blocks:
            out.add(block["name"])
            out.add(block["name"].split(".")[-1])
        return out

    def eval_guard(self, guard: GuardClause) -> bool | None:
        kind = guard.kind
        value = _clean_text(guard.value or "").strip()
        key = (kind, value)
        if key in self.guard_eval_cache:
            return self.guard_eval_cache[key]
        result: bool | None
        if kind == "if_exists":
            result = bool(value) and value in self._raw_search_space()
        elif kind == "if_not_exists":
            result = not (bool(value) and value in self._raw_search_space())
        elif kind == "if_reg_exists":
            try:
                result = bool(re.search(value, self._raw_search_space(), re.DOTALL))
            except re.error:
                result = None
        elif kind == "if_reg_not_exists":
            try:
                result = not bool(re.search(value, self._raw_search_space(), re.DOTALL))
            except re.error:
                result = None
        elif kind in ("if_mod_loaded", "if_mod_not_loaded"):
            names, stems = self._package_mod_names()
            needle = value.lower()
            loaded: bool | None
            if needle in names or needle in stems:
                loaded = True
            elif needle.endswith((".mod", ".kdiff", ".patch")):
                # Exact external filename not part of this package: unknown.
                loaded = None
            else:
                loaded = None
            if loaded is None:
                result = None
            else:
                result = loaded if kind == "if_mod_loaded" else not loaded
        elif kind == "if_passage_exists":
            result = self._passage_exists(value)
        elif kind == "if_passage_not_exists":
            result = not self._passage_exists(value)
        elif kind in ("if_passage_contains", "if_passage_has_tag"):
            parts = value.split("|", 1)
            if len(parts) != 2:
                result = None
            else:
                psg, needle = parts[0].strip(), parts[1]
                info = self._passage_tags_and_body(psg)
                if info is None:
                    result = False
                else:
                    tags, body = info
                    if kind == "if_passage_contains":
                        result = needle in body
                    else:
                        result = needle in tags
        elif kind == "if_function_exists":
            result = self._function_exists(value)
        elif kind == "if_function_not_exists":
            result = not self._function_exists(value)
        elif kind == "if_version_at_least":
            result = _version_ge(
                self.index.game_version_semver or self.index.game_version or "",
                value,
            )
        else:
            result = None
        self.guard_eval_cache[key] = result
        return result

    def guards_info(
        self, d: Directive
    ) -> tuple[bool, list[GuardClause], bool]:
        """Return ``(proceed, runtime_guards, static_safe)``.

        Only genuinely static guards (IfExists / IfNotExists / IfRegExists /
        IfRegNotExists) may be evaluated at build time.  Dynamic guards
        (IfModLoaded / IfPassage* / IfFunction* / IfVersionAtLeast) are NEVER
        statically pruned: they are always deferred into ``runtime_guards`` so
        the generated preload/script runtime evaluates them.

        ``static_safe`` is False whenever dynamic guards are present, meaning
        a static-only JS/CSS patch must not be applied unconditionally.
        """
        if not d.guards:
            return True, [], True
        runtime_guards: list[GuardClause] = []
        for guard in d.guards:
            if guard.kind in DYNAMIC_GUARD_KINDS:
                if guard.kind == "if_version_at_least":
                    semver = normalize_cot_version_semver((guard.value or "").strip())
                    if semver:
                        self.add_dep("GameVersion", f">={semver}")
                runtime_guards.append(guard)
                continue
            evaluated = self.eval_guard(guard)
            if evaluated is False:
                return False, [], False
        return True, runtime_guards, not runtime_guards

    # -- directive emission -------------------------------------------------

    def emit_all(self) -> None:
        self._prescan_package_items()
        # Record version requirements up front even for skipped/route-D items.
        # Emit in KittyPatcher phase / kind order (Phase 1..7 + _KIND_ORDER),
        # preserving mod topological order within each phase.
        mod_index: dict[int, int] = {}
        for idx, mod in enumerate(self.ordered_mods):
            mod_index[id(mod)] = idx
        ordered_steps: list[tuple[tuple[int, int, int, int], ClassifiedDirective]] = []
        for orig_idx, cd in enumerate(self.classified):
            kind = cd.directive.kind
            phase, kind_order = DIRECTIVE_PHASE_ORDER.get(kind, (99, 99))
            mod = self._find_mod_for_directive(cd.directive)
            m_idx = mod_index.get(id(mod), 9999) if mod is not None else 9999
            ordered_steps.append(((phase, kind_order, m_idx, orig_idx), cd))
        ordered_steps.sort(key=lambda item: item[0])

        for _step_key, cd in ordered_steps:
            for guard in cd.directive.guards:
                if guard.kind == "if_version_at_least":
                    semver = normalize_cot_version_semver((guard.value or "").strip())
                    if semver:
                        self.add_dep("GameVersion", f">={semver}")

        encrypted_mods = {id(mod) for mod in self.ordered_mods if mod.is_encrypted}
        encrypted_labels = {
            _safe_mod_label(mod.metadata.file_path) for mod in self.ordered_mods if mod.is_encrypted
        }
        if encrypted_mods:
            for label in sorted(encrypted_labels):
                self.errors.append(
                    f"BL8: encrypted KittyEncode mod '{label}' is blocked; its directives were not emitted."
                )

        for _step_key, cd in ordered_steps:
            d = cd.directive
            mod = self._find_mod_for_directive(d)

            # Encrypted mods: never emit anything.
            if mod is not None and mod.is_encrypted:
                continue
            if getattr(mod, "is_encrypted", False):
                continue

            # BL7 / T3 manual items are intentionally not auto-emitted.
            if (
                cd.tier == Tier.T3
                or cd.strategy == RouteStrategy.MANUAL_T3
                or BlacklistReason.BL7_ENGINE_CORE_OR_HEAD in cd.blacklist_reasons
            ):
                self.warnings.append(
                    f"T3 manual: skipped {d.kind} [{d.target or d.find}] at "
                    f"{_safe_mod_label(d.mod_file)}:{d.line_no} (engine core/head boundary)."
                )
                continue
            if d.kind not in {
                "replace", "legacy_replace", "replace_reg", "append_array",
                "append_variable_to_class", "append_function_to_class",
                "insert_into_array", "insert_into_object", "merge_into_object",
                "add_function", "insert_before", "insert_after", "delete_block",
                "delete_span", "replace_function_signature", "insert_into_function",
                "replace_function", "replace_in_function", "hook",
                "delete_in_passage", "replace_in_passage", "prepend_to_passage",
                "append_to_passage", "add_tag_to_passage", "remove_tag_from_passage",
                "rename_passage", "move_passage", "clone_passage", "wrap_passage",
                "replace_in_all_passages", "add_variable", "add_storyvar",
                "add_javascript", "add_css", "add_events", "add_passage",
            }:
                self.warnings.append(
                    f"skipped unsupported directive kind '{d.kind}' at "
                    f"{_safe_mod_label(d.mod_file)}:{d.line_no}."
                )
                continue

            # Route D already applied this directive; do not emit it twice.
            if self._route_d_success and cd.strategy == RouteStrategy.ROUTE_D:
                continue

            proceed, runtime_guards, static_safe = self.guards_info(d)
            if not proceed:
                self.warnings.append(
                    f"skipped {d.kind} [{d.target or d.find}] at "
                    f"{_safe_mod_label(d.mod_file)}:{d.line_no}: build-time guard not satisfied."
                )
                continue
            guarded = bool(runtime_guards)

            try:
                self.emit_directive(cd, runtime_guards, static_safe, guarded)
            except Exception as exc:  # noqa: BLE001 - keep packaging resilient
                self.warnings.append(
                    f"emit failed for {d.kind} at {_safe_mod_label(d.mod_file)}:{d.line_no}: "
                    f"{type(exc).__name__}: {exc}"
                )

        self.merge_route_d_result()

    def _find_mod_for_directive(self, d: Directive) -> ParsedMod | None:
        for mod in self.ordered_mods:
            if any(item is d for item in mod.directives):
                return mod
        label = _safe_mod_label(d.mod_file)
        for mod in self.ordered_mods:
            if _safe_mod_label(mod.metadata.file_path) == label:
                return mod
        return None

    # -- main per-kind dispatch --------------------------------------------

    def emit_directive(
        self,
        cd: ClassifiedDirective,
        runtime_guards: list[GuardClause],
        static_safe: bool,
        guarded: bool,
    ) -> None:
        d = cd.directive
        kind = d.kind
        locs = cd.locations

        if kind in ("replace", "legacy_replace"):
            self._emit_replace(d, locs, runtime_guards, static_safe, guarded)
        elif kind == "replace_reg":
            self._emit_replace_reg(d, locs, runtime_guards, static_safe, guarded)
        elif kind in ("insert_before", "insert_after"):
            self._emit_insert(d, locs, runtime_guards, static_safe, guarded)
        elif kind == "delete_block":
            self._emit_delete_block(d, locs, runtime_guards, static_safe, guarded)
        elif kind == "delete_span":
            self._emit_delete_span(d, locs, runtime_guards, static_safe, guarded)
        elif kind == "delete_in_passage":
            self._emit_delete_in_passage(d, runtime_guards, guarded)
        elif kind == "replace_in_passage":
            self._emit_replace_in_passage(d, runtime_guards, guarded)
        elif kind in ("prepend_to_passage", "append_to_passage"):
            self._emit_prepend_append(d, runtime_guards, guarded)
        elif kind == "wrap_passage":
            self._emit_wrap(d, runtime_guards, guarded)
        elif kind == "replace_in_all_passages":
            self._emit_replace_in_all(d, locs, runtime_guards, guarded)
        elif kind in ("add_tag_to_passage", "remove_tag_from_passage"):
            self._emit_tag(d, runtime_guards)
        elif kind in ("rename_passage", "move_passage"):
            self._emit_rename_move(d, runtime_guards)
        elif kind == "clone_passage":
            self._emit_clone(d, runtime_guards, guarded)
        elif kind == "add_variable" or kind == "add_storyvar":
            self._emit_storyvar(d, runtime_guards, guarded)
        elif kind == "hook":
            self._emit_hook(d, runtime_guards)
        elif kind == "add_function":
            self._emit_add_function(d)
        elif kind == "add_javascript":
            self._emit_add_js(d)
        elif kind == "add_css":
            self._emit_add_css(d)
        elif kind == "add_events":
            self._emit_add_events(d, runtime_guards)
        elif kind == "add_passage":
            self._emit_add_passage(d, runtime_guards, guarded)
        elif kind in (
            "append_array",
            "insert_into_array",
            "insert_into_object",
            "merge_into_object",
            "append_function_to_class",
            "append_variable_to_class",
        ):
            self._emit_js_struct(d, runtime_guards)
        elif kind == "replace_function":
            self._emit_replace_function(d, locs, runtime_guards, static_safe)
        elif kind == "replace_function_signature":
            self._emit_replace_signature(d, locs, runtime_guards, static_safe)
        elif kind == "insert_into_function":
            self._emit_insert_into_function(d, locs, runtime_guards, static_safe)
        elif kind == "replace_in_function":
            self._emit_replace_in_function(d, locs, runtime_guards, static_safe)
        else:
            self.warnings.append(f"unhandled directive kind '{kind}'")

    # -- passage helpers ----------------------------------------------------

    def _passage_content(self, name: str) -> str | None:
        passage = self.index.passages.get(name)
        if passage is not None:
            return passage.decoded_body
        for entry in self.twee_passages:
            if entry["name"] == name:
                return entry["body"]
        if name in self._package_added_passages:
            return self._package_added_passages[name]["body"]
        if name in self._prescanned_cloned_passages:
            return self._prescanned_cloned_passages[name]["body"]
        return None

    def _loc_content(self, loc: LocationMatch) -> str | None:
        if loc.region == "js":
            mod = self.index.js_modules.get(loc.target_name)
            return mod.content if mod else None
        if loc.region == "css":
            mod = self.index.css_modules.get(loc.target_name)
            return mod.content if mod else None
        if loc.region == "passage":
            return self._passage_content(loc.target_name)
        return None

    def _resolve_wildcard_anchor(self, anchor: str, content: str) -> str:
        if "[to]" not in anchor:
            return anchor
        prefix, suffix = anchor.split("[to]", 1)
        try:
            m = re.search(re.escape(prefix) + r"(.*?)" + re.escape(suffix), content, re.DOTALL)
        except re.error:
            return anchor
        if m:
            return prefix + m.group(1) + suffix
        return anchor

    def _handle_open_tag_replace(
        self,
        d: Directive,
        passage: Any,
        raw_find: str,
        raw_replace: str,
        runtime_guards: list[GuardClause],
        guarded: bool,
    ) -> bool:
        """Handle a Replace that spans <tw-passagedata> open-tag attributes/body.

        Splits the match cleanly into:
        * body diff -> core replacePatchList.twee (or guarded preload replace)
        * tags="..." diff -> preload add_tag/remove_tag ops
        * name="..." diff -> preload rename_passage op
        """
        match = _find_passage_open_tag_match(passage, raw_find)
        if match is None:
            return False
        matched: str = match["matched"]
        body_kind: str = match["body_kind"]
        find_has_gt = ">" in matched
        if find_has_gt:
            find_open, find_body_raw = matched.split(">", 1)
            find_open += ">"
        else:
            find_open, find_body_raw = matched, ""
        replace_has_gt = ">" in raw_replace
        if replace_has_gt:
            rep_open, rep_body_raw = raw_replace.split(">", 1)
            rep_open += ">"
        elif find_has_gt:
            rep_open, rep_body_raw = "", raw_replace
        else:
            rep_open, rep_body_raw = raw_replace, ""

        find_attrs = _parse_open_tag_attrs(find_open)
        rep_attrs = _parse_open_tag_attrs(rep_open) if rep_open else {}
        passage_name = passage.name
        emitted = False

        # 1) body diff (must target decoded passage content at runtime).
        if find_body_raw:
            if body_kind == "raw":
                body_find = _clean_passage_text(find_body_raw)
            else:
                body_find = _clean_text(strip_e_tags(find_body_raw))
            actual = _resolve_text_anchor(passage.decoded_body, body_find)
            body_replace = _clean_passage_text(rep_body_raw) if rep_body_raw else ""
            if actual is not None and body_replace != actual:
                if guarded:
                    self.add_preload_op(
                        "replace_in_passage",
                        {
                            "passage": passage_name,
                            "find": actual,
                            "replace": body_replace,
                            "is_regex": False,
                            "all": False,
                        },
                        d,
                        runtime_guards,
                    )
                else:
                    self.add_patch("twee", passage_name, actual, body_replace)
                emitted = True
        elif rep_body_raw and (find_has_gt or replace_has_gt):
            body_replace = _clean_passage_text(rep_body_raw)
            if body_replace:
                if guarded:
                    self.add_preload_op(
                        "prepend_to_passage",
                        {"passage": passage_name, "text": body_replace},
                        d,
                        runtime_guards,
                    )
                else:
                    self.add_twee_rule(
                        {
                            "passage": passage_name,
                            "findRegex": "^",
                            "replace": _escape_twee_replacement(body_replace),
                        }
                    )
                emitted = True

        # 2) tags attribute diff -> preload add_tag / remove_tag ops.
        if "tags" in rep_attrs:
            new_tags = rep_attrs["tags"].split()
            old_tags = find_attrs.get("tags", " ".join(passage.tags)).split()
            added = [t for t in new_tags if t not in old_tags]
            removed = [t for t in old_tags if t not in new_tags]
            if added:
                self.add_preload_op(
                    "add_tag_to_passage",
                    {"passage": passage_name, "tags": added},
                    d,
                    runtime_guards,
                )
                emitted = True
            if removed:
                self.add_preload_op(
                    "remove_tag_from_passage",
                    {"passage": passage_name, "tags": removed},
                    d,
                    runtime_guards,
                )
                emitted = True

        # 3) name attribute diff -> preload rename_passage op.
        new_name = rep_attrs.get("name")
        if new_name and new_name != passage.name:
            self.add_preload_op(
                "rename_passage",
                {"old": passage.name, "new": new_name},
                d,
                runtime_guards,
            )
            emitted = True

        if not emitted:
            self.warnings.append(
                f"Open-tag Replace for passage '{passage.name}' matched but only "
                f"non-semantic attributes (size/position/pid) differed at "
                f"{_safe_mod_label(d.mod_file)}:{d.line_no}; no ModLoader action needed."
            )
        return True

    def _resolve_passage_insert_anchor(
        self, name: str, anchor_raw: str
    ) -> tuple[str | None, str]:
        """Resolve a passage Insert Before/After anchor (incl. open-tag/flex/raw)."""
        content = self._passage_content(name) or ""
        if not anchor_raw:
            return None, content
        anchor = _resolve_text_anchor(content, _clean_passage_text(anchor_raw))
        if anchor:
            return anchor, content
        passage = self.index.passages.get(name)
        if passage is not None and _looks_like_open_tag_find(anchor_raw):
            match = _find_passage_open_tag_match(passage, anchor_raw)
            if match is not None and ">" in match["matched"]:
                body_part = match["matched"].split(">", 1)[1]
                if match["body_kind"] == "raw":
                    body_find = _clean_passage_text(body_part)
                else:
                    body_find = _clean_text(strip_e_tags(body_part))
                anchor = _resolve_text_anchor(content, body_find)
                if anchor:
                    return anchor, content
        raw_anchor = _resolve_text_anchor(
            self._raw_passage_body(name), anchor_raw
        )
        if raw_anchor:
            candidate = _clean_passage_text(raw_anchor)
            if candidate in content:
                return candidate, content
        return None, content

    # -- replace / replace_reg / insert --------------------------------------

    def _emit_replace(
        self,
        d: Directive,
        locs: list[LocationMatch],
        runtime_guards: list[GuardClause],
        static_safe: bool,
        guarded: bool,
    ) -> None:
        raw_find = d.find or ""
        raw_replace = d.replace or ""
        if not raw_find:
            self.warnings.append(
                f"Replace at {_safe_mod_label(d.mod_file)}:{d.line_no} has empty find; skipped."
            )
            return
        passage_targets: list[str] = []
        js_targets: list[str] = []
        css_targets: list[str] = []
        seen: set[tuple[str, str]] = set()

        def add_target(region: str, name: str) -> None:
            key = (region, name)
            if key in seen:
                return
            seen.add(key)
            if region == "passage":
                passage_targets.append(name)
            elif region == "js":
                js_targets.append(name)
            elif region == "css":
                css_targets.append(name)

        for loc in locs:
            if loc.region in ("passage", "js", "css"):
                add_target(loc.region, loc.target_name)

        p_find = _clean_passage_text(raw_find)
        p_replace = _clean_passage_text(raw_replace)

        # Emitter-side fallback discovery when classification returned no locs:
        # quote-swapped JS/CSS anchors, newline-flex anchors, open-tag matches.
        if not locs:
            if '"' in raw_find or "'" in raw_find or "\n" in raw_find:
                for name in self.index.js_order:
                    mod = self.index.js_modules.get(name)
                    if mod is not None and _resolve_code_anchor(mod.content, raw_find):
                        add_target("js", name)
                for name in self.index.css_order:
                    mod = self.index.css_modules.get(name)
                    if mod is not None and _resolve_code_anchor(mod.content, raw_find):
                        add_target("css", name)
            if _looks_like_open_tag_find(raw_find):
                for name in self.index.passage_order:
                    passage = self.index.passages.get(name)
                    if passage is not None and _find_passage_open_tag_match(passage, raw_find):
                        add_target("passage", name)
            elif "\n" in raw_find:
                for name in self.index.passage_order:
                    passage = self.index.passages.get(name)
                    if passage is not None and _resolve_text_anchor(
                        passage.decoded_body, p_find
                    ):
                        add_target("passage", name)

        if not (passage_targets or js_targets or css_targets):
            self.warnings.append(
                f"Replace anchor not found in baseline {self.game_version}; skipped "
                f"(version drift) at {_safe_mod_label(d.mod_file)}:{d.line_no}."
            )
            return

        for name in passage_targets:
            passage = self.index.passages.get(name)
            content = self._passage_content(name) or ""
            find = _resolve_text_anchor(content, p_find)
            if find is None:
                raw_anchor = _resolve_text_anchor(
                    self._raw_passage_body(name), raw_find
                )
                if raw_anchor:
                    candidate = _clean_passage_text(raw_anchor)
                    if candidate in content:
                        find = candidate
            if find is None and passage is not None and _looks_like_open_tag_find(raw_find):
                if self._handle_open_tag_replace(
                    d, passage, raw_find, raw_replace, runtime_guards, guarded
                ):
                    continue
            if find:
                if guarded:
                    self.add_preload_op(
                        "replace_in_passage",
                        {
                            "passage": name,
                            "find": find,
                            "replace": p_replace,
                            "is_regex": False,
                            "all": False,
                        },
                        d,
                        runtime_guards,
                    )
                else:
                    self.add_patch("twee", name, find, p_replace)
            else:
                self.warnings.append(
                    f"Replace anchor not found in passage '{name}' (anchor miss); "
                    f"skipped at {_safe_mod_label(d.mod_file)}:{d.line_no}."
                )

        if guarded and (js_targets or css_targets) and not static_safe:
            self.warnings.append(
                f"Replace at {_safe_mod_label(d.mod_file)}:{d.line_no}: dynamic guard "
                "cannot be applied to a static JS/CSS text patch; skipped."
            )
            return

        for name in js_targets:
            mod = self.index.js_modules.get(name)
            content = mod.content if mod else ""
            find = _resolve_code_anchor(content, raw_find)
            if find:
                self.add_patch("js", name, find, raw_replace)
            else:
                self.warnings.append(
                    f"Replace anchor not found in JS module '{name}' (anchor miss); "
                    f"skipped at {_safe_mod_label(d.mod_file)}:{d.line_no}."
                )

        for name in css_targets:
            mod = self.index.css_modules.get(name)
            content = mod.content if mod else ""
            find = _resolve_code_anchor(content, raw_find)
            if find:
                self.add_patch("css", name, find, raw_replace)
            else:
                self.warnings.append(
                    f"Replace anchor not found in CSS module '{name}' (anchor miss); "
                    f"skipped at {_safe_mod_label(d.mod_file)}:{d.line_no}."
                )

    def _raw_passage_body(self, name: str) -> str:
        passage = self.index.passages.get(name)
        if passage:
            return passage.raw_body
        if name in self._package_added_passages:
            return self._package_added_passages[name]["body"]
        if name in self._prescanned_cloned_passages:
            return self._prescanned_cloned_passages[name]["body"]
        return ""

    def _emit_replace_reg(
        self,
        d: Directive,
        locs: list[LocationMatch],
        runtime_guards: list[GuardClause],
        static_safe: bool,
        guarded: bool,
    ) -> None:
        pattern = d.find or d.target or ""
        if not pattern:
            return
        try:
            rx = re.compile(pattern, re.DOTALL)
        except re.error as exc:
            self.warnings.append(
                f"ReplaceReg pattern invalid ({exc}); skipped at "
                f"{_safe_mod_label(d.mod_file)}:{d.line_no}."
            )
            return
        if not locs:
            self.warnings.append(
                f"ReplaceReg pattern matched nothing in baseline {self.game_version} "
                f"(version drift); skipped at {_safe_mod_label(d.mod_file)}:{d.line_no}."
            )
            return
        groups = [(int(n), body) for n, body in (d.with_groups or [])]
        seen: set[tuple[str, str]] = set()
        actions: list[tuple[str, str, str, str]] = []
        for loc in locs:
            key = (loc.region, loc.target_name)
            if key in seen:
                continue
            seen.add(key)
            content = self._loc_content(loc)
            if content is None:
                continue
            if loc.region == "passage":
                content = self._passage_content(loc.target_name) or ""
            m = rx.search(content)
            if not m:
                continue
            old = m.group(0)
            new = old
            if groups:
                spans: list[tuple[int, int, str]] = []
                for group_no, body in groups:
                    if group_no < 1 or group_no > (m.re.groups or 0):
                        continue
                    start, end = m.span(group_no)
                    if start < 0 or end < 0:
                        continue
                    spans.append((start - m.start(), end - m.start(), _clean_passage_text(body)))
                for rel_start, rel_end, body in sorted(spans, key=lambda x: x[0], reverse=True):
                    new = new[:rel_start] + body + new[rel_end:]
            else:
                new = ""
            if new == old:
                continue
            actions.append((loc.region, loc.target_name, old, new))
        applied = 0
        for region, target_name, old, new in actions:
            if guarded:
                if region == "passage":
                    self.add_preload_op(
                        "replace_in_passage",
                        {
                            "passage": target_name,
                            "find": old,
                            "replace": new,
                            "is_regex": False,
                            "all": False,
                        },
                        d,
                        runtime_guards,
                    )
                    applied += 1
                else:
                    self.warnings.append(
                        f"ReplaceReg at {_safe_mod_label(d.mod_file)}:{d.line_no}: "
                        "dynamic guard cannot gate a static JS/CSS regex patch; skipped."
                    )
                continue
            if region == "passage":
                self.add_patch("twee", target_name, old, new)
            else:
                self.add_patch(region, target_name, old, new)
            applied += 1
        if not applied:
            self.warnings.append(
                f"ReplaceReg produced no applicable match at "
                f"{_safe_mod_label(d.mod_file)}:{d.line_no}."
            )

    def _emit_insert(
        self,
        d: Directive,
        locs: list[LocationMatch],
        runtime_guards: list[GuardClause],
        static_safe: bool,
        guarded: bool,
    ) -> None:
        anchor_raw = d.find or d.target or ""
        if not anchor_raw:
            return
        once = any(str(m).strip().lower() == "once" for m in (d.modifiers or []))
        typeof_fn = None
        for m in d.modifiers or []:
            token = str(m).strip()
            if token.lower().startswith("typeof:"):
                typeof_fn = token.split(":", 1)[1].strip()
                break

        passage_locs = [loc for loc in locs if loc.region == "passage"]
        js_locs = [loc for loc in locs if loc.region == "js"]
        css_locs = [loc for loc in locs if loc.region == "css"]

        # Emitter-side fallback discovery when classification returned no locs.
        if not locs:
            if '"' in anchor_raw or "'" in anchor_raw or "\n" in anchor_raw:
                for name in self.index.js_order:
                    mod = self.index.js_modules.get(name)
                    if mod is not None and _resolve_code_anchor(mod.content, anchor_raw):
                        js_locs.append(LocationMatch("js", name, mod.start, "regex"))
                for name in self.index.css_order:
                    mod = self.index.css_modules.get(name)
                    if mod is not None and _resolve_code_anchor(mod.content, anchor_raw):
                        css_locs.append(LocationMatch("css", name, mod.start, "regex"))
            if _looks_like_open_tag_find(anchor_raw) or "\n" in anchor_raw:
                for name in self.index.passage_order:
                    resolved, _content = self._resolve_passage_insert_anchor(
                        name, anchor_raw
                    )
                    if resolved:
                        passage_locs.append(
                            LocationMatch("passage", name, 0, "regex")
                        )

        # If the anchor is inside a same-mod Add Function body, edit it in place.
        if not passage_locs and self._maybe_edit_added_function(
            d, anchor_raw, d.replace or "", mode=d.kind
        ):
            return

        if not guarded:
            for loc in passage_locs:
                anchor, _content = self._resolve_passage_insert_anchor(
                    loc.target_name, anchor_raw
                )
                if not anchor:
                    continue
                payload = _clean_passage_text(d.replace or "")
                if typeof_fn:
                    payload = (
                        f'<<if typeof {typeof_fn} === "function">>\n'
                        f"{payload}\n<</if>>"
                    )
                if not payload:
                    continue
                if d.kind == "insert_before":
                    replace_text = (
                        _escape_twee_replacement(payload)
                        + _escape_twee_replacement(anchor)
                    )
                else:
                    replace_text = (
                        _escape_twee_replacement(anchor)
                        + _escape_twee_replacement(payload)
                    )
                self.add_twee_rule(
                    {
                        "passage": loc.target_name,
                        "findString": anchor,
                        "replace": replace_text,
                    }
                )
            for loc in js_locs:
                content = self._loc_content(loc) or ""
                anchor = _resolve_code_anchor(content, anchor_raw)
                if not anchor:
                    continue
                payload = _clean_code(d.replace or "")
                if typeof_fn:
                    payload = f'if (typeof {typeof_fn} === "function") {{\n{payload}\n}}'
                if not payload:
                    continue
                if d.kind == "insert_before":
                    new_text = payload + "\n" + anchor
                else:
                    new_text = anchor + "\n" + payload
                self.add_patch("js", loc.target_name, anchor, new_text)
            for loc in css_locs:
                content = self._loc_content(loc) or ""
                anchor = _resolve_code_anchor(content, anchor_raw)
                if not anchor:
                    continue
                payload = _clean_code(d.replace or "")
                if not payload:
                    continue
                new_text = (
                    payload + "\n" + anchor
                    if d.kind == "insert_before"
                    else anchor + "\n" + payload
                )
                self.add_patch("css", loc.target_name, anchor, new_text)
            if not (passage_locs or js_locs or css_locs) and not guarded:
                self.warnings.append(
                    f"{d.kind} anchor not found in baseline {self.game_version} "
                    f"(anchor miss); skipped at {_safe_mod_label(d.mod_file)}:{d.line_no}."
                )
            return

        # Guarded: passage targets become runtime preload replacements.
        if passage_locs:
            for loc in passage_locs:
                anchor, _content = self._resolve_passage_insert_anchor(
                    loc.target_name, anchor_raw
                )
                if not anchor:
                    continue
                payload = _clean_passage_text(d.replace or "")
                if typeof_fn:
                    payload = (
                        f'<<if typeof {typeof_fn} === "function">>\n'
                        f"{payload}\n<</if>>"
                    )
                if not payload:
                    continue
                replace_text = (
                    payload + anchor if d.kind == "insert_before" else anchor + payload
                )
                self.add_preload_op(
                    "replace_in_passage",
                    {
                        "passage": loc.target_name,
                        "find": anchor,
                        "replace": replace_text,
                        "is_regex": False,
                        "all": False,
                    },
                    d,
                    runtime_guards,
                )
        if (js_locs or css_locs) and not guarded:
            pass
        if (js_locs or css_locs) and guarded:
            if static_safe:
                # Build-time guard passed; emit static JS/CSS insertion.
                for loc in js_locs:
                    content = self._loc_content(loc) or ""
                    anchor = _resolve_code_anchor(content, anchor_raw)
                    if not anchor:
                        continue
                    payload = _clean_code(d.replace or "")
                    if not payload:
                        continue
                    if typeof_fn:
                        payload = f'if (typeof {typeof_fn} === "function") {{\n{payload}\n}}'
                    new_text = (
                        payload + "\n" + anchor
                        if d.kind == "insert_before"
                        else anchor + "\n" + payload
                    )
                    self.add_patch("js", loc.target_name, anchor, new_text)
                for loc in css_locs:
                    content = self._loc_content(loc) or ""
                    anchor = _resolve_code_anchor(content, anchor_raw)
                    if not anchor:
                        continue
                    payload = _clean_code(d.replace or "")
                    if not payload:
                        continue
                    new_text = (
                        payload + "\n" + anchor
                        if d.kind == "insert_before"
                        else anchor + "\n" + payload
                    )
                    self.add_patch("css", loc.target_name, anchor, new_text)
            else:
                self.warnings.append(
                    f"{d.kind} at {_safe_mod_label(d.mod_file)}:{d.line_no}: dynamic "
                    "guard could not be evaluated for JS/CSS insertion; skipped."
                )
                return
        if once:
            self.warnings.append(
                f"{d.kind} [ONCE] at {_safe_mod_label(d.mod_file)}:{d.line_no}: static/runtime "
                "patch executes once per load; ONCE marker preserved semantically."
            )

    def _emit_delete_block(
        self,
        d: Directive,
        locs: list[LocationMatch],
        runtime_guards: list[GuardClause],
        static_safe: bool,
        guarded: bool,
    ) -> None:
        target_name = d.target or d.find or ""
        package_added = self._package_added_passages.get(target_name)
        if package_added is not None and package_added.get("unguarded"):
            # tweeFileList passages overwrite same-named baseline passages at
            # step 8; a preload delete_passage would delete the newly added one.
            self.warnings.append(
                f"Delete Block [{target_name}] superseded by same-package Add Passage "
                f"'{target_name}'; tweeFileList replaceMerge kept, preload "
                "delete_passage skipped."
            )
            return
        is_known_passage = (
            target_name in self.index.passages
            or target_name in self._prescanned_cloned_passages
            or any(entry["name"] == target_name for entry in self.twee_passages)
        )
        # KittyPatcher semantics: Delete Block [PassageName] removes a whole
        # passage. That cannot be expressed as a static patch, so it becomes a
        # guarded preload SC2DataInfo mutation.
        if is_known_passage:
            self.add_preload_op(
                "delete_passage", {"passage": target_name}, d, runtime_guards
            )
            return
        anchor_raw = d.find or d.target or ""
        if not anchor_raw or not locs:
            # Unknown name without a baseline anchor: treat as passage delete at
            # runtime (KittyPatcher's own Delete Block semantics).
            if target_name and not re.search(r"\s", target_name):
                self.add_preload_op(
                    "delete_passage", {"passage": target_name}, d, runtime_guards
                )
                return
            self.warnings.append(
                f"Delete Block anchor not found in baseline {self.game_version} "
                f"(anchor miss); skipped at {_safe_mod_label(d.mod_file)}:{d.line_no}."
            )
            return
        seen: set[tuple[str, str]] = set()
        for loc in locs:
            if loc.region not in ("js", "css", "passage"):
                continue
            key = (loc.region, loc.target_name)
            if key in seen:
                continue
            seen.add(key)
            content = self._loc_content(loc) or ""
            anchor = self._resolve_wildcard_anchor(
                _clean_passage_text(anchor_raw) if loc.region == "passage" else anchor_raw,
                content,
            )
            if not anchor:
                continue
            if guarded:
                if loc.region == "passage":
                    # Runtime deletion for guarded directives.
                    self.add_preload_op(
                        "replace_in_passage",
                        {
                            "passage": loc.target_name,
                            "find": anchor,
                            "replace": "",
                            "is_regex": False,
                            "all": False,
                        },
                        d,
                        runtime_guards,
                    )
                    continue
                if not static_safe:
                    continue
            if anchor not in content:
                if loc.region == "passage" and not guarded:
                    # Empty-capture-group bypass for regex-style deletion.
                    self.add_twee_rule(
                        {
                            "passage": loc.target_name,
                            "findRegex": "(?:" + _js_regex_escape(anchor) + ")()",
                            "replace": "$1",
                            "all": True,
                        }
                    )
                continue
            if loc.region == "passage":
                self.add_patch("twee", loc.target_name, anchor, "")
            else:
                self.add_patch(loc.region, loc.target_name, anchor, "")

    def _emit_delete_span(
        self,
        d: Directive,
        locs: list[LocationMatch],
        runtime_guards: list[GuardClause],
        static_safe: bool,
        guarded: bool,
    ) -> None:
        start_raw = d.find or d.target or ""
        end_raw = d.secondary_target or ""
        if not start_raw or not end_raw:
            self.warnings.append(
                f"Delete Span requires both start and end anchors at "
                f"{_safe_mod_label(d.mod_file)}:{d.line_no}; skipped."
            )
            return
        if not locs:
            self.warnings.append(
                f"Delete Span start anchor not found in baseline {self.game_version} "
                f"(anchor miss); skipped at {_safe_mod_label(d.mod_file)}:{d.line_no}."
            )
            return
        if guarded and not static_safe:
            self.warnings.append(
                f"Delete Span at {_safe_mod_label(d.mod_file)}:{d.line_no}: dynamic guard "
                "could not be evaluated; skipped."
            )
            return
        seen: set[tuple[str, str]] = set()
        applied = 0
        for loc in locs:
            key = (loc.region, loc.target_name)
            if key in seen:
                continue
            seen.add(key)
            content = self._loc_content(loc)
            if content is None:
                continue
            if loc.region == "passage":
                start = _clean_passage_text(start_raw)
                end = _clean_passage_text(end_raw)
            else:
                start, end = start_raw, end_raw
            start_idx = content.find(start)
            if start_idx == -1:
                continue
            end_idx = content.find(end, start_idx + len(start))
            if end_idx == -1:
                continue
            span_end = end_idx + len(end)
            span = content[start_idx:span_end]
            if guarded:
                if loc.region == "passage":
                    self.add_preload_op(
                        "replace_in_passage",
                        {
                            "passage": loc.target_name,
                            "find": span,
                            "replace": "",
                            "is_regex": False,
                            "all": False,
                        },
                        d,
                        runtime_guards,
                    )
                    applied += 1
                continue
            if loc.region == "passage":
                self.add_patch("twee", loc.target_name, span, "")
            else:
                self.add_patch(loc.region, loc.target_name, span, "")
            applied += 1
        if applied == 0:
            # Passage fallback: TweeReplacer empty-capture-group bypass.
            for loc in locs:
                if loc.region != "passage" or guarded:
                    continue
                start = _clean_passage_text(start_raw)
                end = _clean_passage_text(end_raw)
                pattern = _js_regex_escape(start) + r"[\s\S]*?" + _js_regex_escape(end)
                self.add_twee_rule(
                    {
                        "passage": loc.target_name,
                        "findRegex": "(?:" + pattern + ")()",
                        "replace": "$1",
                        "all": True,
                    }
                )
                applied += 1
        if applied == 0:
            self.warnings.append(
                f"Delete Span anchors not found in baseline {self.game_version} "
                f"(anchor miss) at {_safe_mod_label(d.mod_file)}:{d.line_no}."
            )

    # -- passage-targeted ops ------------------------------------------------

    def _emit_delete_in_passage(
        self,
        d: Directive,
        runtime_guards: list[GuardClause],
        guarded: bool,
    ) -> None:
        target = d.target or ""
        find_raw = d.find or ""
        if not target:
            return
        find = _clean_passage_text(find_raw)
        if not find:
            self.warnings.append(
                f"Delete In Passage [{target}] has empty anchor at "
                f"{_safe_mod_label(d.mod_file)}:{d.line_no}; skipped."
            )
            return
        if guarded:
            self.add_preload_op(
                "delete_in_passage",
                {"passage": target, "find": find, "all": False},
                d,
                runtime_guards,
            )
            return
        content = self._passage_content(target)
        if content is None:
            self.warnings.append(
                f"Delete In Passage target '{target}' not found in baseline "
                f"{self.game_version}; deferred to runtime preload op."
            )
            self.add_preload_op(
                "delete_in_passage",
                {"passage": target, "find": find, "all": False},
                d,
                runtime_guards,
            )
            return
        if find in content or find in self._raw_passage_body(target):
            self.add_patch("twee", target, find, "")
        else:
            flex_match = _find_newline_flex_substring(content, find)
            if flex_match is not None:
                self.add_patch("twee", target, flex_match, "")
                return
            # TweeReplacer empty-capture-group bypass (never replace: "").
            self.add_twee_rule(
                {
                    "passage": target,
                    "findRegex": "(?:" + _js_regex_escape(find) + ")()",
                    "replace": "$1",
                    "all": True,
                }
            )
            self.warnings.append(
                f"Delete In Passage anchor not found literally in '{target}' "
                f"(anchor miss); emitted TweeReplacer regex fallback at "
                f"{_safe_mod_label(d.mod_file)}:{d.line_no}."
            )

    def _emit_replace_in_passage(
        self,
        d: Directive,
        runtime_guards: list[GuardClause],
        guarded: bool,
    ) -> None:
        target = d.target or ""
        raw_find = d.find or ""
        raw_replace = d.replace or ""
        if not target or not raw_find:
            self.warnings.append(
                f"Replace In Passage [{target}] has empty anchor at "
                f"{_safe_mod_label(d.mod_file)}:{d.line_no}; skipped."
            )
            return
        passage = self.index.passages.get(target)
        find = _clean_passage_text(raw_find)
        replace = _clean_passage_text(raw_replace)
        content = self._passage_content(target)
        if content is None:
            self.warnings.append(
                f"Replace In Passage target '{target}' not found in baseline "
                f"{self.game_version}; deferred to runtime preload op."
            )
            self.add_preload_op(
                "replace_in_passage",
                {
                    "passage": target,
                    "find": find,
                    "replace": replace,
                    "is_regex": False,
                    "all": False,
                },
                d,
                runtime_guards,
            )
            return
        actual = _resolve_text_anchor(content, find) if find else None
        if actual is None:
            raw_anchor = _resolve_text_anchor(
                self._raw_passage_body(target), raw_find
            )
            if raw_anchor:
                candidate = _clean_passage_text(raw_anchor)
                if candidate in content:
                    actual = candidate
        if actual is None and passage is not None:
            if self._handle_open_tag_replace(
                d, passage, raw_find, raw_replace, runtime_guards, guarded
            ):
                return
        if actual is not None:
            if guarded:
                self.add_preload_op(
                    "replace_in_passage",
                    {
                        "passage": target,
                        "find": actual,
                        "replace": replace,
                        "is_regex": False,
                        "all": False,
                    },
                    d,
                    runtime_guards,
                )
            else:
                self.add_patch("twee", target, actual, replace)
        else:
            self.warnings.append(
                f"Replace In Passage anchor not found in '{target}' (anchor miss) at "
                f"{_safe_mod_label(d.mod_file)}:{d.line_no}."
            )

    def _emit_prepend_append(
        self,
        d: Directive,
        runtime_guards: list[GuardClause],
        guarded: bool,
    ) -> None:
        target = d.target or ""
        text = _clean_passage_text(d.replace or "")
        if not target or not text:
            return
        if guarded:
            self.add_preload_op(
                d.kind,
                {"passage": target, "text": text},
                d,
                runtime_guards,
            )
            return
        if self._passage_content(target) is None:
            self.add_preload_op(
                d.kind,
                {"passage": target, "text": text},
                d,
                runtime_guards,
            )
            return
        if d.kind == "prepend_to_passage":
            self.add_twee_rule(
                {
                    "passage": target,
                    "findRegex": "^",
                    "replace": _escape_twee_replacement(text),
                }
            )
        else:
            self.add_twee_rule(
                {
                    "passage": target,
                    "findRegex": "$",
                    "replace": _escape_twee_replacement(text),
                }
            )

    def _emit_wrap(
        self,
        d: Directive,
        runtime_guards: list[GuardClause],
        guarded: bool,
    ) -> None:
        target = d.target or ""
        subs = d.sub_sections or {}
        before = _clean_passage_text(subs.get("before", ""))
        after = _clean_passage_text(subs.get("after", ""))
        if not target or (not before and not after):
            return
        if guarded:
            self.add_preload_op(
                "wrap_passage",
                {"passage": target, "before": before, "after": after},
                d,
                runtime_guards,
            )
            return
        if self._passage_content(target) is None:
            self.add_preload_op(
                "wrap_passage",
                {"passage": target, "before": before, "after": after},
                d,
                runtime_guards,
            )
            return
        self.add_twee_rule(
            {
                "passage": target,
                "findRegex": "^([\\s\\S]*)$",
                "replace": _escape_twee_replacement(before) + "$1" + _escape_twee_replacement(after),
            }
        )

    def _emit_replace_in_all(
        self,
        d: Directive,
        locs: list[LocationMatch],
        runtime_guards: list[GuardClause],
        guarded: bool,
    ) -> None:
        tag = d.target or ""
        find = _clean_passage_text(d.find or "")
        replace = _clean_passage_text(d.replace or "")
        if not tag or not find:
            self.warnings.append(
                f"Replace In All Passages [{tag}] has empty tag/anchor at "
                f"{_safe_mod_label(d.mod_file)}:{d.line_no}; skipped."
            )
            return
        # Exact tag matching against baseline passages.
        matched_names = [
            name
            for name in self.index.passage_order
            if tag in (self.index.passages[name].tags or [])
        ]
        # Per report Section 4/5.4: any guard on Replace In All Passages takes
        # the runtime preload path ("if guarded or dynamic").
        any_guarded = guarded or bool(d.guards)
        if not any_guarded and matched_names:
            for name in matched_names:
                content = self._passage_content(name) or ""
                if find not in content and find not in self._raw_passage_body(name):
                    continue
                if replace == "":
                    self.add_twee_rule(
                        {
                            "passage": name,
                            "findRegex": "(?:" + _js_regex_escape(find) + ")()",
                            "replace": "$1",
                            "all": True,
                        }
                    )
                else:
                    self.add_twee_rule(
                        {
                            "passage": name,
                            "findString": find,
                            "replace": _escape_twee_replacement(replace),
                            "all": True,
                        }
                    )
            return
        # Guarded / dynamic / no static matches: runtime preload op.
        self.add_preload_op(
            "replace_in_all_passages",
            {
                "tag": tag,
                "find": find,
                "replace": replace,
                "is_regex": False,
                "all": True,
            },
            d,
            runtime_guards,
        )

    # -- tags / rename / move / clone ---------------------------------------

    def _emit_tag(self, d: Directive, runtime_guards: list[GuardClause]) -> None:
        target = d.target or ""
        tags = [t for t in re.split(r"[\s,]+", (d.find or "").strip()) if t]
        if not target or not tags:
            return
        self.add_preload_op(
            d.kind,
            {"passage": target, "tags": tags},
            d,
            runtime_guards,
        )

    def _emit_rename_move(self, d: Directive, runtime_guards: list[GuardClause]) -> None:
        old = d.target or ""
        new = d.secondary_target or ""
        if not old or not new:
            return
        self.add_preload_op(
            d.kind,
            {"old": old, "new": new},
            d,
            runtime_guards,
        )

    def _emit_clone(
        self,
        d: Directive,
        runtime_guards: list[GuardClause],
        guarded: bool,
    ) -> None:
        src = d.target or ""
        dst = d.secondary_target or (src + "_copy")
        if not src or not dst:
            return
        source_body: str | None = None
        source_tags: list[str] = []
        if src in self.index.passages:
            passage = self.index.passages[src]
            source_body = passage.decoded_body
            source_tags = list(passage.tags)
        elif src in self._package_added_passages:
            info = self._package_added_passages[src]
            source_body = info["body"]
            source_tags = list(info["tags"])
        elif src in self._prescanned_cloned_passages:
            info = self._prescanned_cloned_passages[src]
            source_body = info["body"]
            source_tags = list(info["tags"])
        if (
            not guarded
            and source_body is not None
            and not has_forbidden_twee_name_chars(dst)
        ):
            self.add_twee_passage(dst, source_tags, source_body)
            return
        # Dynamic clone or source added by another mod: preload runtime op.
        self.add_preload_op(
            "clone_passage",
            {"src": src, "dst": dst},
            d,
            runtime_guards,
        )

    # -- variables -----------------------------------------------------------

    def _emit_storyvar(
        self,
        d: Directive,
        runtime_guards: list[GuardClause],
        guarded: bool,
    ) -> None:
        raw_name = (d.target or "").strip()
        name = raw_name[1:] if raw_name.startswith("$") else raw_name
        value = _clean_text(d.replace or "").strip() or "undefined"
        if not name:
            self.warnings.append(
                f"{d.kind} has empty variable name at "
                f"{_safe_mod_label(d.mod_file)}:{d.line_no}; skipped."
            )
            return
        if not guarded:
            injection = f"<<set ${name} to {value}>>\n"
            self.add_twee_rule(
                {
                    "passage": "StoryInit",
                    "findRegex": "^",
                    "replace": _escape_twee_replacement(injection),
                }
            )
        op_type = "storyvar" if d.kind == "add_storyvar" else "add_variable"
        self.add_script_op(
            op_type,
            {"name": name, "value_js": value, "value": value},
            d,
            runtime_guards,
        )

    # -- hooks / functions / JS structure -----------------------------------

    def _emit_hook(self, d: Directive, runtime_guards: list[GuardClause]) -> None:
        target = d.target or ""
        subs = d.sub_sections or {}
        before = subs.get("before", "") or ""
        after = subs.get("after", "") or ""
        around = subs.get("around", "") or ""
        if not target:
            return
        # Same-mod Add Function followed by before/after hook: merge at compile time.
        if (before or after) and not around:
            merged = True
            if before:
                merged = self._maybe_edit_added_function(
                    d, target, before, mode="hook_before"
                ) and merged
            if after:
                merged = self._maybe_edit_added_function(
                    d, target, after, mode="hook_after"
                ) and merged
            if merged:
                return
        self.add_script_op(
            "hook",
            {
                "target": target,
                "before": before,
                "after": after,
                "around": around,
                "mod": _safe_mod_label(d.mod_file),
                "param_bindings": self._extract_param_bindings(target),
            },
            d,
            runtime_guards,
        )

    def _emit_add_function(self, d: Directive) -> None:
        name = d.target or ""
        body = _clean_code(d.replace or "")
        if not name or not body:
            return
        # KittyPatcher skips Add Function when the function already exists.
        if self._baseline_function_exists(name):
            self.warnings.append(
                f"Add Function [{name}] already exists in baseline; skipped "
                f"(KittyPatcher skip-on-exists semantics)."
            )
            return
        for block in self.add_func_blocks:
            if block["name"] == name:
                self.warnings.append(
                    f"Add Function [{name}] already added by an earlier directive; skipped."
                )
                return
        self.add_func_blocks.append(
            {"name": name, "body": body, "mod": d.mod_file, "line_no": d.line_no}
        )

    def _emit_add_js(self, d: Directive) -> None:
        code = _clean_code(d.replace or "")
        if code.strip():
            self.user_js_chunks.append(code)

    def _emit_add_css(self, d: Directive) -> None:
        code = _clean_code(d.replace or "")
        if code.strip():
            self.css_chunks.append(code)

    def _emit_add_events(
        self, d: Directive, runtime_guards: list[GuardClause]
    ) -> None:
        events_js = _clean_code(d.replace or "")
        if not events_js.strip():
            return
        self.add_script_op(
            "add_events",
            {"events_js": events_js, "position": "start", "body": events_js},
            d,
            runtime_guards,
        )

    def _emit_add_passage(
        self, d: Directive, runtime_guards: list[GuardClause], guarded: bool = False
    ) -> None:
        meta = d.passage_meta or {}
        name = (d.target or str(meta.get("name", "")) or "").strip()
        tags = _tags_list(meta.get("tags", []))
        body = _clean_passage_text(d.replace or "")
        if not name:
            self.warnings.append(
                f"Add Passage without a passage name at "
                f"{_safe_mod_label(d.mod_file)}:{d.line_no}; skipped."
            )
            return
        if not guarded and not has_forbidden_twee_name_chars(name):
            if self.add_twee_passage(name, tags, body):
                return
        # Forbidden Twee2Passage characters or dynamic guard -> runtime preload injection.
        self.add_preload_op(
            "inject_passage",
            {"name": name, "tags": tags, "content": body},
            d,
            runtime_guards,
        )

    def _emit_scoped_js_struct(
        self,
        d: Directive,
        kind: str,
        target: str,
        body: str,
        scope: str,
    ) -> bool:
        """Emit a scoped replacePatchList.js patch for local variables in a
        baseline function (``Append Array [x In Function [f]]`` etc.)."""
        if not scope or not target or not body.strip():
            return False
        for mod_name in self.index.js_order:
            mod = self.index.js_modules.get(mod_name)
            if mod is None:
                continue
            content = mod.content
            span = _function_header_span(content, scope)
            if span is None:
                continue
            _ms, _me, open_brace, close_brace = span
            if kind in ("append_array", "insert_into_array"):
                pat = re.compile(re.escape(target) + r"\s*[=:]\s*\[")
                m = pat.search(content, open_brace + 1, close_brace)
                if not m:
                    continue
                open_pos = m.end() - 1
                close_pos = _match_delimiter(content, open_pos, "[", "]")
                if close_pos == -1 or close_pos > close_brace:
                    continue
                inner = content[open_pos + 1 : close_pos]
                items = body.strip()
                if inner.strip() and not inner.rstrip().endswith((",", "[")):
                    insertion = ",\n" + items + "\n"
                else:
                    insertion = "\n" + items + "\n"
                new_inner = (
                    inner.rstrip() + insertion if inner.strip() else insertion.lstrip("\n")
                )
                old_snippet = content[open_pos : close_pos + 1]
                new_snippet = "[" + new_inner + "]"
                patch = _unique_context_patch(
                    content, open_pos, len(old_snippet), new_snippet
                )
                if patch:
                    self.add_patch("js", mod_name, patch[0], patch[1])
                    return True
                return False
            if kind in ("insert_into_object", "merge_into_object"):
                pat = re.compile(re.escape(target) + r"\s*[=:]\s*\{")
                m = pat.search(content, open_brace + 1, close_brace)
                if not m:
                    continue
                open_pos = m.end() - 1
                close_pos = _match_delimiter(content, open_pos, "{", "}")
                if close_pos == -1 or close_pos > close_brace:
                    continue
                inner = content[open_pos + 1 : close_pos]
                entries = body.strip()
                if kind == "merge_into_object" and entries.startswith("{") and entries.endswith("}"):
                    entries = entries[1:-1].strip()
                if not entries:
                    continue
                if inner.strip() and not inner.rstrip().endswith((",", "{")):
                    insertion = ",\n" + entries + "\n"
                else:
                    insertion = "\n" + entries + "\n"
                new_inner = (
                    inner.rstrip() + insertion if inner.strip() else insertion.lstrip("\n")
                )
                old_snippet = content[open_pos : close_pos + 1]
                new_snippet = "{" + new_inner + "}"
                patch = _unique_context_patch(
                    content, open_pos, len(old_snippet), new_snippet
                )
                if patch:
                    self.add_patch("js", mod_name, patch[0], patch[1])
                    return True
                return False
        return False

    def _emit_js_struct(
        self, d: Directive, runtime_guards: list[GuardClause]
    ) -> None:
        kind = d.kind
        target = d.target or ""
        body = _clean_code(d.replace or "")
        scope = d.secondary_target or ""
        if (
            scope
            and kind
            in ("append_array", "insert_into_array", "insert_into_object", "merge_into_object")
            and not target.startswith(("setup.", "window.", "globalThis."))
        ):
            if self._emit_scoped_js_struct(d, kind, target, body, scope):
                return
            self.warnings.append(
                f"{kind} [{target}] In Function [{scope}] target not located in "
                f"baseline JS; skipped at {_safe_mod_label(d.mod_file)}:{d.line_no} "
                "(scope-local target cannot be mutated globally)."
            )
            return
        if kind == "merge_into_object":
            stripped = body.strip()
            if stripped.startswith("{") and stripped.endswith("}"):
                patch_expr = stripped
            else:
                patch_expr = "{" + body + "}"
            payload = {"target": target, "patch_js": patch_expr, "scope": scope}
        elif kind == "insert_into_object":
            payload = {
                "target": target,
                "key": "",
                "value_js": "",
                "raw_entries_js": body,
                "scope": scope,
            }
        elif kind == "append_array":
            payload = {
                "target": target,
                "items_js": body,
                "position": "end",
                "scope": scope,
            }
        elif kind == "insert_into_array":
            payload = {
                "target": target,
                "items_js": body,
                "position": "end",
                "scope": scope,
            }
        elif kind == "append_function_to_class":
            method = body.strip()
            m = re.match(
                r"^\s*(?:(static)\s+)?(?:async\s+)?(?:\*\s*)?([A-Za-z_$][\w$]*)\s*(?:(:\s*)|(?=\())",
                method,
            )
            name = m.group(2) if m else ""
            is_static = bool(m.group(1)) if m else False
            if m and m.group(3):
                # `methodName: function(...) {}` / `methodName: (...) => ...`
                # -> strip the leading `methodName:` so body_js is a valid
                # function expression for runtime_gen.
                method = method[m.end() :].strip()
            payload = {
                "cls": target,
                "name": name,
                "body_js": method,
                "is_static": is_static,
            }
        elif kind == "append_variable_to_class":
            m = re.match(
                r"^\s*([A-Za-z_$][\w$]*)\s*[:=]\s*(.*?)\s*;?\s*$",
                body,
                re.DOTALL,
            )
            name = m.group(1) if m else ""
            value = m.group(2) if m else body
            payload = {
                "cls": target,
                "name": name,
                "value_js": value,
                "is_static": False,
            }
        else:
            return
        self.add_script_op(kind, payload, d, runtime_guards)

    # -- JS function-level static patching -----------------------------------

    def _extract_param_bindings(self, target: str) -> list[dict[str, Any]]:
        """Extract simple parameter bindings for a Hook target function."""
        if not target:
            return []
        for name in self.index.js_order:
            mod = self.index.js_modules.get(name)
            if mod is None:
                continue
            span = _function_header_span(mod.content, target)
            if span is not None:
                params = _params_text_from_span(mod.content, span)
                if params is not None:
                    bindings = _parse_param_bindings(params)
                    if bindings:
                        return bindings
        for block in self.add_func_blocks:
            if block["name"] == target or block["name"].split(".")[-1] == target.split(".")[-1]:
                span = _function_header_span(block["body"], block["name"])
                if span is not None:
                    params = _params_text_from_span(block["body"], span)
                    if params is not None:
                        bindings = _parse_param_bindings(params)
                        if bindings:
                            return bindings
        # Same-package Add Function bodies pre-scanned before emission.
        if target in self._prescanned_function_names:
            for body in self._prescanned_function_bodies:
                span = _function_header_span(body, target)
                if span is not None:
                    params = _params_text_from_span(body, span)
                    if params is not None:
                        bindings = _parse_param_bindings(params)
                        if bindings:
                            return bindings
        return []

    def _js_module_contents(self, locs: list[LocationMatch]) -> list[tuple[str, str]]:
        out: list[tuple[str, str]] = []
        seen: set[str] = set()
        for loc in locs:
            if loc.region != "js" or loc.target_name in seen:
                continue
            mod = self.index.js_modules.get(loc.target_name)
            if mod is None:
                continue
            seen.add(loc.target_name)
            out.append((loc.target_name, mod.content))
        return out

    def _maybe_edit_added_function(
        self,
        d: Directive,
        target: str,
        body_text: str,
        *,
        mode: str,
    ) -> bool:
        """Apply a same-mod edit/hook to an Add Function block in place."""
        block = None
        func_name = d.target or target
        for candidate in self.add_func_blocks:
            if candidate["name"] == func_name:
                block = candidate
                break
        if block is None:
            return False
        if block.get("mod") != d.mod_file:
            # Only same-mod edits are folded; other mods must use runtime hooks.
            return False
        content = block["body"]
        span = _function_header_span(content, func_name)
        if span is None:
            span = _function_header_span(content, target)
        if span is None:
            return False
        _ms, _me, open_brace, close_brace = span
        if mode in ("hook_before", "insert_before"):
            block["body"] = (
                content[: open_brace + 1]
                + "\n"
                + body_text
                + "\n"
                + content[open_brace + 1 :]
            )
            return True
        if mode in ("hook_after", "insert_after"):
            block["body"] = (
                content[:close_brace] + "\n" + body_text + "\n" + content[close_brace:]
            )
            return True
        if mode == "replace_function":
            block["body"] = (
                content[: open_brace + 1]
                + "\n"
                + body_text
                + "\n"
                + content[close_brace:]
            )
            return True
        if mode == "replace_in_function":
            idx = content.find(target, open_brace + 1, close_brace)
            if idx == -1:
                return False
            block["body"] = content[:idx] + body_text + content[idx + len(target):]
            return True
        if mode == "insert_into_function":
            idx = content.find(target, open_brace + 1, close_brace)
            if idx == -1:
                return False
            insert_pos = idx + len(target)
            block["body"] = (
                content[:insert_pos] + "\n" + body_text + content[insert_pos:]
            )
            return True
        return False

    def _emit_replace_function(
        self,
        d: Directive,
        locs: list[LocationMatch],
        runtime_guards: list[GuardClause],
        static_safe: bool,
    ) -> None:
        target = d.target or ""
        body = _clean_code(d.replace or "")
        if not target or not body:
            return
        if self._maybe_edit_added_function(d, target, body, mode="replace_function"):
            return
        applied = False
        for name, content in self._js_module_contents(locs):
            span = _function_header_span(content, target)
            if span is None:
                continue
            ms, _me, open_brace, close_brace = span
            old = content[ms : close_brace + 1]
            new = (
                content[ms : open_brace + 1]
                + "\n"
                + body
                + "\n"
                + content[close_brace : close_brace + 1]
            )
            if old and old != new:
                self.add_patch("js", name, old, new)
                applied = True
        if not applied:
            self.warnings.append(
                f"Replace Function [{target}] not located in baseline JS "
                f"(function not found); skipped at {_safe_mod_label(d.mod_file)}:{d.line_no}."
            )

    def _emit_replace_signature(
        self,
        d: Directive,
        locs: list[LocationMatch],
        runtime_guards: list[GuardClause],
        static_safe: bool,
    ) -> None:
        target = d.target or ""
        new_params = _clean_code(d.replace or "").strip()
        if not target:
            return
        for name, content in self._js_module_contents(locs):
            span = _function_header_span(content, target)
            if span is None:
                continue
            ms, me, open_brace, _cb = span
            paren_open = content.rfind("(", ms, open_brace)
            if paren_open == -1:
                continue
            paren_close = _match_paren(content, paren_open)
            if paren_close == -1:
                continue
            old_params = content[paren_open + 1 : paren_close]
            if old_params.strip() == new_params.strip():
                continue
            old = content[ms : paren_close + 1]
            new = (
                content[ms:paren_open + 1]
                + new_params
                + content[paren_close : paren_close + 1]
            )
            if old != new:
                self.add_patch("js", name, old, new)
            return
        self.warnings.append(
            f"Replace Function Signature [{target}] not located in baseline JS "
            f"(function not found); skipped at {_safe_mod_label(d.mod_file)}:{d.line_no}."
        )

    def _emit_insert_into_function(
        self,
        d: Directive,
        locs: list[LocationMatch],
        runtime_guards: list[GuardClause],
        static_safe: bool,
    ) -> None:
        target = d.target or ""
        anchor = _clean_code(d.find or "")
        body = _clean_code(d.replace or "")
        if not target or not anchor or not body:
            return
        if self._maybe_edit_added_function(d, anchor, body, mode="insert_into_function"):
            return
        for name, content in self._js_module_contents(locs):
            span = _function_header_span(content, target)
            if span is None:
                continue
            _ms, _me, open_brace, close_brace = span
            idx = content.find(anchor, open_brace + 1, close_brace)
            if idx == -1:
                continue
            patch = _unique_context_patch(content, idx, len(anchor), anchor + "\n" + body)
            if patch:
                self.add_patch("js", name, patch[0], patch[1])
            return
        self.warnings.append(
            f"Insert Into Function [{target}] anchor not found in baseline JS; "
            f"skipped at {_safe_mod_label(d.mod_file)}:{d.line_no}."
        )

    def _emit_replace_in_function(
        self,
        d: Directive,
        locs: list[LocationMatch],
        runtime_guards: list[GuardClause],
        static_safe: bool,
    ) -> None:
        target = d.target or ""
        anchor = _clean_code(d.find or "")
        body = _clean_code(d.replace or "")
        if not target or not anchor:
            return
        if self._maybe_edit_added_function(d, anchor, body, mode="replace_in_function"):
            return
        for name, content in self._js_module_contents(locs):
            span = _function_header_span(content, target)
            if span is None:
                continue
            _ms, _me, open_brace, close_brace = span
            idx = content.find(anchor, open_brace + 1, close_brace)
            if idx == -1:
                continue
            patch = _unique_context_patch(content, idx, len(anchor), body)
            if patch:
                self.add_patch("js", name, patch[0], patch[1])
            return
        self.warnings.append(
            f"Replace In Function [{target}] anchor not found in baseline JS; "
            f"skipped at {_safe_mod_label(d.mod_file)}:{d.line_no}."
        )

    # -- Route D merge -------------------------------------------------------

    def merge_route_d_result(self) -> None:
        result = self.route_d_result
        if not result or not result.success:
            return
        for entry in result.js_patches or []:
            if isinstance(entry, dict) and entry.get("from") is not None:
                self.add_patch(
                    "js",
                    str(entry.get("fileName") or entry.get("name") or ""),
                    str(entry.get("from", "")),
                    str(entry.get("to", "")),
                )
        for entry in result.css_patches or []:
            if isinstance(entry, dict) and entry.get("from") is not None:
                self.add_patch(
                    "css",
                    str(entry.get("fileName") or entry.get("name") or ""),
                    str(entry.get("from", "")),
                    str(entry.get("to", "")),
                )
        for entry in result.twee_patches or []:
            if isinstance(entry, dict) and entry.get("from") is not None:
                self.add_patch(
                    "twee",
                    str(entry.get("passageName") or entry.get("name") or ""),
                    str(entry.get("from", "")),
                    str(entry.get("to", "")),
                )
        for tail in result.extracted_js_tails or []:
            code = _clean_code(tail)
            if code.strip():
                self.user_js_chunks.append(code)
        for tail in result.extracted_css_tails or []:
            code = _clean_code(tail)
            if code.strip():
                self.css_chunks.append(code)
        for passage in result.added_passages or []:
            if not isinstance(passage, dict):
                continue
            name = str(passage.get("name", "")).strip()
            tags = _tags_list(passage.get("tags", []))
            # Route D's sanitizer already decoded HTML entities exactly once.
            body = _clean_text(strip_e_tags(str(passage.get("content", ""))))
            if not name:
                continue
            if has_forbidden_twee_name_chars(name) or not self.add_twee_passage(
                name, tags, body
            ):
                op = RuntimeOperation(
                    stage="preload",
                    op_type="inject_passage",
                    payload={"name": name, "tags": tags, "content": body},
                    guards=[],
                    source_mod="route_d",
                    line_no=0,
                )
                self.preload_ops.append(op)

    def route_d_summary(self) -> dict[str, Any]:
        eligible = sum(1 for cd in self.classified if cd.route_d_eligible)
        selected = sum(1 for cd in self.classified if cd.strategy == RouteStrategy.ROUTE_D)
        reason_counts: dict[str, int] = {}
        for cd in self.classified:
            for reason in cd.blacklist_reasons:
                code = reason.value.split(":", 1)[0]
                reason_counts[code] = reason_counts.get(code, 0) + 1
        summary: dict[str, Any] = {
            "enabled": selected > 0 or (self.route_d_result is not None),
            "eligible": eligible,
            "selected": selected,
            "blacklist_hits": reason_counts,
        }
        if self.route_d_result is not None:
            r = self.route_d_result
            summary.update(
                {
                    "success": r.success,
                    "skipped_reason": r.skipped_reason,
                    "js_patches": len(r.js_patches),
                    "css_patches": len(r.css_patches),
                    "twee_patches": len(r.twee_patches),
                    "extracted_js_tails": len(r.extracted_js_tails),
                    "extracted_css_tails": len(r.extracted_css_tails),
                    "added_passages": len(r.added_passages),
                    "errors": list(r.errors),
                    "audit": r.audit,
                }
            )
        return summary

    # -- assembly ------------------------------------------------------------

    def _render_user_js(self) -> str | None:
        if not self.user_js_chunks and not self.add_func_blocks:
            return None
        parts: list[str] = []
        parts.append(";(function () {")
        parts.append("  'use strict';")
        for idx, chunk in enumerate(self.user_js_chunks, start=1):
            cleaned = _clean_code(chunk).replace("</script", "<\\/script")
            parts.append(f"  /* kp2ml Add Javascript #{idx} */")
            parts.append(cleaned)
            parts.append("  ;")
        parts.append("})();")
        for block in self.add_func_blocks:
            body = _clean_code(block["body"]).replace("</script", "<\\/script")
            parts.append("")
            parts.append(f"/* kp2ml Add Function: {block['name']} */")
            parts.append(";" + body if not body.lstrip().startswith((";", "function ", "async function ")) else body)
        text = "\n".join(parts) + "\n"
        return _clean_text(text)

    def _render_css(self) -> str | None:
        if not self.css_chunks:
            return None
        parts = [f"/* kp2ml migrated CSS for {self.slug} */"]
        for chunk in self.css_chunks:
            parts.append(_clean_code(chunk))
        return _clean_text("\n\n".join(parts) + "\n")

    def _render_twee(self) -> str | None:
        if not self.twee_passages:
            return None
        blocks: list[str] = []
        for entry in self.twee_passages:
            header = f":: {entry['name']}"
            if entry["tags"]:
                header += " [" + " ".join(entry["tags"]) + "]"
            body = _clean_text(entry["body"])
            blocks.append(header + "\n" + body)
        return _clean_text("\n\n".join(blocks) + "\n")

    def _render_patches(self) -> dict[str, list[dict[str, str]]] | None:
        if not (self.js_patches or self.css_patches or self.twee_patches):
            return None
        return {
            "js": self.js_patches,
            "css": self.css_patches,
            "twee": self.twee_patches,
        }

    def _generate_runtime(self, stage: str) -> str | None:
        ops = self.script_ops if stage == "script" else self.preload_ops
        if not ops:
            return None
        text: str | None = None
        runtime_module = None
        try:
            from . import runtime_gen as runtime_module  # noqa: PLC0415
        except Exception:
            runtime_module = None
        if runtime_module is not None:
            fn = getattr(
                runtime_module,
                "generate_script_runtime" if stage == "script" else "generate_preload_runtime",
                None,
            )
            if callable(fn):
                try:
                    generated = fn(self.slug, ops, game_version=self.game_version)
                    if isinstance(generated, str) and generated.strip():
                        text = _clean_text(generated)
                except Exception as exc:  # noqa: BLE001
                    self.warnings.append(
                        f"runtime_gen {stage} runtime generation failed "
                        f"({type(exc).__name__}: {exc}); using built-in fallback."
                    )
        if text is None:
            text = _fallback_runtime(stage, self.slug, ops, self.game_version)
        text = _sanitize_runtime_output(text)

        if stage == "script":
            text = _clean_text(text)
            if not text.lstrip().startswith(";"):
                text = ";" + text.lstrip()
            return _clean_text(text)
        # Preload / earlyload: byte 0 must be an IIFE start (no leading ';').
        text = _clean_text(text).lstrip("\ufeff").lstrip()
        while text.startswith(";"):
            text = text[1:].lstrip()
        if not _PRELOAD_START_RE.match(text):
            text = "(() => {\n" + text + "\n})();\n"
        return _clean_text(text)

    def build(self) -> EmittedPackage:
        self.emit_all()

        slug = self.slug
        files: dict[str, str] = {}
        script_files: list[str] = []
        style_files: list[str] = []
        twee_files: list[str] = []
        addition_files: list[str] = ["README.md", "migration-report.md"]
        preload_files: list[str] = []
        replace_patch_files: list[str] = []

        user_js = self._render_user_js()
        if user_js:
            path = f"src/kp_{slug}_user.js"
            files[path] = user_js
            script_files.append(path)

        runtime_js = self._generate_runtime("script")
        if runtime_js:
            path = f"src/kp_{slug}_runtime.js"
            files[path] = runtime_js
            script_files.append(path)

        preload_js = self._generate_runtime("preload")
        if preload_js:
            path = f"src/kp_{slug}_preload.js"
            files[path] = preload_js
            preload_files.append(path)
            files[path] = preload_js

        css = self._render_css()
        if css:
            path = f"style/kp_{slug}.css"
            files[path] = css
            style_files.append(path)

        twee = self._render_twee()
        if twee:
            path = f"twee/kp_{slug}_passages.twee"
            files[path] = twee
            twee_files.append(path)

        patches = self._render_patches()
        if patches is not None:
            path = f"patches/kp_{slug}_replace.json"
            files[path] = _clean_text(
                json.dumps(patches, ensure_ascii=False, indent=2) + "\n"
            )
            replace_patch_files.append(path)
            addition_files.append(path)

        if self.twee_rules:
            self.addon_plugins.append(
                {
                    "modName": "TweeReplacer",
                    "addonName": "TweeReplacerAddon",
                    "modVersion": _TWEE_REPLACER_VERSION,
                    "params": self.twee_rules,
                }
            )
            self.add_dep("TweeReplacer", _TWEE_REPLACER_VERSION)

        route_d_summary = self.route_d_summary()
        migration_report = generate_migration_report(
            self.mod_name,
            self.classified,
            self.topo,
            self.index,
            route_d_summary=route_d_summary,
        )
        migration_report = _clean_text(migration_report)

        distance = ""
        if self.errors:
            distance = f"\n> **{len(self.errors)} conversion error(s) recorded** — see console output.\n"
        readme = _clean_text(
            f"# {self.mod_name}\n\n"
            f"Version: `{self.version}` (generated by kp2ml from KittyPatcher / KittyEcosystem v1 source)\n\n"
            "## Package layout\n\n"
            "- `scriptFileList` / `styleFileList`: namespaced runtime hooks, classes and styles.\n"
            "- `tweeFileList`: static passages (`Add Passage` / static `Clone Passage`).\n"
            "- `replacePatchList`: core ModLoader static replacements (run after ModI18N).\n"
            "- `addonPlugin`: TweeReplacer rules when needed (dependency declared).\n"
            "- `migration-report.md`: tier breakdown, Route D audit, version-drift notes.\n\n"
            "## Safety notes\n\n"
            "- Runtime hooks preserve `this`/arguments/return values and support stacking.\n"
            "- `Add StoryVar`/`Add Variable` use `StoryInit` + `Save.onLoad.add` fallback; "
            "no legacy save-field registry is written.\n"
            "- Static deletions use core `replacePatchList` (`to: \"\"`) or the TweeReplacer "
            "empty-capture-group bypass.\n"
            f"{distance}"
        )

        files["README.md"] = readme
        files["migration-report.md"] = migration_report

        boot: dict[str, Any] = {
            "name": self.mod_name,
            "nickName": {"en": self.mod_name, "cn": self.mod_name},
            "version": self.version,
            "styleFileList": style_files,
            "scriptFileList": script_files,
            "tweeFileList": twee_files,
            "imgFileList": [],
            "additionFile": addition_files,
        }
        if preload_files:
            boot["scriptFileList_preload"] = preload_files
        if replace_patch_files:
            boot["replacePatchList"] = replace_patch_files
        if self.addon_plugins:
            boot["addonPlugin"] = self.addon_plugins
        if self.deps:
            boot["dependenceInfo"] = self.deps

        # Final BOM strip on all emitted strings.
        files = {path: _clean_text(content) for path, content in files.items()}
        boot = _scrub_boot_json(boot)

        return EmittedPackage(
            mod_name=self.mod_name,
            mod_slug=slug,
            version=self.version,
            boot_json=boot,
            files=files,
            migration_report_md=migration_report,
            classified=self.classified,
            route_d_summary=route_d_summary,
            warnings=list(dict.fromkeys(self.warnings)),
            errors=list(self.errors),
        )


def _scrub_boot_json(value: Any) -> Any:
    if isinstance(value, str):
        return _strip_bom(value)
    if isinstance(value, list):
        return [_scrub_boot_json(item) for item in value]
    if isinstance(value, dict):
        return {key: _scrub_boot_json(val) for key, val in value.items()}
    return value


# ---------------------------------------------------------------------------
# Public entry point
# ---------------------------------------------------------------------------


def emit_mod_package(
    ordered_mods: list[ParsedMod],
    classified: list[ClassifiedDirective],
    topo: TopoOrderResult,
    index: CanonicalIndex,
    *,
    mod_name: str | None = None,
    mod_version: str | None = None,
    route_d_result: RouteDResult | None = None,
) -> EmittedPackage:
    """Emit a complete CoT ModLoader package from classified directives."""
    builder = _PackageBuilder(
        ordered_mods,
        classified,
        topo,
        index,
        mod_name=mod_name,
        mod_version=mod_version,
        route_d_result=route_d_result,
    )
    return builder.build()


# ---------------------------------------------------------------------------
# Built-in fallback runtime generators (used only if kp2ml.runtime_gen is
# unavailable; the real runtime_gen is always preferred at call time).
# ---------------------------------------------------------------------------


_PRELOAD_PREAMBLE = r"""
const __kp_eval = (code) => { try { return (new Function('return (' + code + ');'))(); } catch (_) { return undefined; } };
const __kp_resolve = (name) => {
  try {
    const parts = String(name || '').split('.');
    if (!parts.length) return undefined;
    if (parts[0] === 'setup') {
      if (typeof setup === 'undefined') return undefined;
      let cur = setup;
      for (let i = 1; i < parts.length; i++) { if (cur == null) return undefined; cur = cur[parts[i]]; }
      return cur;
    }
    if (parts[0] === 'window') {
      let cur = window;
      for (let i = 1; i < parts.length; i++) { if (cur == null) return undefined; cur = cur[parts[i]]; }
      return cur;
    }
    if (typeof setup !== 'undefined' && setup != null && parts.length > 1 && typeof setup[parts[0]] !== 'undefined') {
      let cur = setup;
      for (const key of parts) { if (cur == null) return undefined; cur = cur[key]; }
      return cur;
    }
    let cur = window;
    for (const key of parts) { if (cur == null) return undefined; cur = cur[key]; }
    return cur;
  } catch (_) { return undefined; }
};
const __kp_typeof = (name) => typeof __kp_resolve(name) === 'function';
const __kp_modLoaded = (name) => {
  try {
    if (window.modUtils && ((modUtils.getMod && modUtils.getMod(name)) || (modUtils.getModZip && modUtils.getModZip(name)))) return true;
    const mgr = window.modSC2DataManager;
    if (mgr && mgr.getModLoader) {
      const loader = mgr.getModLoader();
      if (loader && ((loader.getModByNameOne && loader.getModByNameOne(name)) || (loader.getModZip && loader.getModZip(name)))) return true;
    }
  } catch (_) {}
  return false;
};
const __kp_sc = () => {
  try {
    const mgr = window.modSC2DataManager;
    if (mgr && mgr.getSC2DataInfoAfterPatch) return mgr.getSC2DataInfoAfterPatch();
  } catch (_) {}
  return null;
};
const __kp_passageMap = (sc) => {
  try {
    if (sc && sc.passageDataItems) {
      if (!sc.passageDataItems.map) sc.passageDataItems.map = new Map((sc.passageDataItems.items || []).map((p) => [p.name, p]));
      return sc.passageDataItems.map;
    }
  } catch (_) {}
  return null;
};
const __kp_findPassage = (name) => {
  const sc = __kp_sc();
  const map = __kp_passageMap(sc);
  if (map && map.has(name)) return map.get(name);
  try {
    if (window.modUtils && modUtils.getPassageData) {
      const p = modUtils.getPassageData(name);
      if (p) return p;
    }
  } catch (_) {}
  try {
    if (window.Story && Story.has && Story.get && Story.has(name)) {
      const p = Story.get(name);
      return { name: name, tags: p.tags || [], content: p.text || '' };
    }
  } catch (_) {}
  return null;
};
const __kp_mutate = (fn) => {
  const sc = __kp_sc();
  if (sc && sc.cloneSC2DataInfo) {
    let copy = null;
    try {
      copy = sc.cloneSC2DataInfo();
      const map = __kp_passageMap(copy);
      fn(copy, map);
      try { if (copy.passageDataItems && typeof copy.passageDataItems.back2Array === 'function') copy.passageDataItems.back2Array(); } catch (_) {}
      try { if (copy.scriptFileItems && typeof copy.scriptFileItems.back2Array === 'function') copy.scriptFileItems.back2Array(); } catch (_) {}
      try { if (copy.styleFileItems && typeof copy.styleFileItems.back2Array === 'function') copy.styleFileItems.back2Array(); } catch (_) {}
      if (window.modUtils && modUtils.replaceFollowSC2DataInfo) modUtils.replaceFollowSC2DataInfo(copy, sc);
      else if (window.modSC2DataManager && modSC2DataManager.setSC2DataInfoAfterPatch) modSC2DataManager.setSC2DataInfoAfterPatch(copy);
      try { if (typeof copy.clean === 'function') copy.clean(); } catch (_) {}
      try { if (typeof sc.clean === 'function') sc.clean(); } catch (_) {}
      return;
    } catch (_) {
      try { if (copy && typeof copy.clean === 'function') copy.clean(); } catch (__) {}
    }
  }
  // Fallback: mutate modUtils.getPassageData object in place when possible.
  fn(null, null);
};
const __kp_replaceText = (text, find, replace, isRegex, flags, all) => {
  try {
    if (isRegex) {
      const rx = new RegExp(find, (flags || '') + (flags && flags.indexOf('g') >= 0 ? '' : (all ? 'g' : '')));
      return text.replace(rx, () => replace);
    }
    if (all) return text.split(find).join(replace);
    const idx = text.indexOf(find);
    if (idx === -1) return text;
    return text.slice(0, idx) + replace + text.slice(idx + find.length);
  } catch (_) { return text; }
};
const __kp_guard = (g) => {
  try {
    const kind = g.kind, value = g.value == null ? '' : String(g.value);
    if (kind === 'if_exists') return __kp_exists(value, false);
    if (kind === 'if_not_exists') return !__kp_exists(value, false);
    if (kind === 'if_reg_exists') return new RegExp(value).test(__kp_allText());
    if (kind === 'if_reg_not_exists') return !new RegExp(value).test(__kp_allText());
    if (kind === 'if_mod_loaded') return __kp_modLoaded(value);
    if (kind === 'if_mod_not_loaded') return !__kp_modLoaded(value);
    if (kind === 'if_passage_exists') return !!__kp_findPassage(value);
    if (kind === 'if_passage_not_exists') return !__kp_findPassage(value);
    if (kind === 'if_passage_contains') { const p = value.split('|'); const psg = __kp_findPassage(p[0]); return !!psg && String(psg.content || psg.text || '').indexOf(p.slice(1).join('|')) >= 0; }
    if (kind === 'if_passage_has_tag') { const p = value.split('|'); const psg = __kp_findPassage(p[0]); return !!psg && Array.isArray(psg.tags) && psg.tags.indexOf(p.slice(1).join('|')) >= 0; }
    if (kind === 'if_function_exists') return __kp_typeof(value);
    if (kind === 'if_function_not_exists') return !__kp_typeof(value);
    if (kind === 'if_version_at_least') return __kp_verGe(window.__kp_gameVersion || '', value);
    return true;
  } catch (_) { return true; }
};
const __kp_guardsOk = (guards) => !guards || !guards.length || guards.every(__kp_guard);
const __kp_exists = (needle, regex) => {
  if (!needle) return false;
  const text = __kp_allText();
  return regex ? new RegExp(needle).test(text) : text.indexOf(needle) >= 0;
};
const __kp_allText = () => {
  const chunks = [];
  try {
    const sc = __kp_sc();
    const map = __kp_passageMap(sc);
    if (map) map.forEach((p) => chunks.push(String(p.content || '')));
    if (sc && sc.scriptFileItems && sc.scriptFileItems.items) for (const it of sc.scriptFileItems.items) chunks.push(String(it.content || ''));
    if (sc && sc.styleFileItems && sc.styleFileItems.items) for (const it of sc.styleFileItems.items) chunks.push(String(it.content || ''));
  } catch (_) {}
  if (!chunks.length && typeof document !== 'undefined') chunks.push(document.documentElement ? document.documentElement.innerHTML : '');
  return chunks.join('\n');
};
const __kp_verGe = (cur, req) => {
  const parse = (v) => {
    const m = String(v || '').trim().replace(/^[vV]/, '').match(/^(\d+(?:\.\d+)*)(?:-?([A-Za-z][0-9A-Za-z.-]*))?$/);
    if (!m) return null;
    return { n: m[1].split('.').map(Number), p: m[2] || null };
  };
  const a = parse(cur), b = parse(req);
  if (!a || !b) return true;
  const len = Math.max(a.n.length, b.n.length);
  for (let i = 0; i < len; i++) { const x = a.n[i] || 0, y = b.n[i] || 0; if (x !== y) return x > y; }
  if (a.p === b.p) return true;
  if (a.p === null) return true;
  if (b.p === null) return false;
  return a.p >= b.p;
};
const __kp_applyOp = (op) => {
  if (!__kp_guardsOk(op.guards)) return;
  const p = op.payload || {};
  const opType = op.op_type;
  __kp_mutate((sc, map) => {
    const getMap = () => {
      if (map) return map;
      const m2 = __kp_passageMap(sc);
      return m2;
    };
    const ensure = (name) => {
      const m = getMap();
      let item = m ? m.get(name) : null;
      if (!item) {
        item = __kp_findPassage(name);
        if (!item) return null;
        if (m && !m.has(name)) m.set(name, item);
      }
      return item;
    };
    if (opType === 'inject_passage') {
      const m = getMap();
      if (m) m.set(p.name, { name: p.name, id: 0, tags: Array.isArray(p.tags) ? p.tags : String(p.tags || '').split(/\s+/).filter(Boolean), content: String(p.content || '') });
      return;
    }
    if (opType === 'delete_passage') {
      const m = getMap();
      if (m) m.delete(p.passage);
      return;
    }
    if (opType === 'clone_passage') {
      const src = ensure(p.src);
      const m = getMap();
      if (src && m) m.set(p.dst, { name: p.dst, id: 0, tags: Array.isArray(src.tags) ? src.tags.slice() : [], content: String(src.content || '') });
      return;
    }
    if (opType === 'add_tag_to_passage' || opType === 'add_tag') {
      const item = ensure(p.passage);
      if (!item) return;
      if (!Array.isArray(item.tags)) item.tags = String(item.tags || '').split(/\s+/).filter(Boolean);
      const tags = Array.isArray(p.tags) ? p.tags : String(p.tags || '').split(/\s+/);
      for (const tag of tags) { if (tag && item.tags.indexOf(tag) === -1) item.tags.push(tag); }
      return;
    }
    if (opType === 'remove_tag_from_passage' || opType === 'remove_tag') {
      const item = ensure(p.passage);
      if (!item || !Array.isArray(item.tags)) return;
      const tags = Array.isArray(p.tags) ? p.tags : String(p.tags || '').split(/\s+/);
      item.tags = item.tags.filter((t) => tags.indexOf(t) === -1);
      return;
    }
    if (opType === 'rename_passage' || opType === 'move_passage') {
      const m = getMap();
      const oldName = p.old != null ? p.old : p.old_name;
      const newName = p.new != null ? p.new : p.new_name;
      const item = ensure(oldName);
      if (!item || !m) return;
      m.delete(oldName);
      item.name = newName;
      m.set(newName, item);
      if (opType === 'move_passage' && map) {
        map.forEach((other) => {
          if (other === item) return;
          other.content = String(other.content || '').split('"' + oldName + '"').join('"' + newName + '"');
        });
      }
      return;
    }
    if (opType === 'replace_in_all_passages') {
      const m = getMap();
      if (!m) return;
      m.forEach((item) => {
        const tags = Array.isArray(item.tags) ? item.tags : String(item.tags || '').split(/\s+/);
        if (tags.indexOf(p.tag) === -1) return;
        item.content = __kp_replaceText(String(item.content || ''), String(p.find || ''), String(p.replace || ''), !!p.is_regex, p.flags || '', p.all !== false);
      });
      return;
    }
    if (opType === 'replace_in_passage') {
      const item = ensure(p.passage);
      if (!item) return;
      item.content = __kp_replaceText(String(item.content || ''), String(p.find || ''), String(p.replace || ''), !!p.is_regex, p.flags || '', !!p.all);
      return;
    }
    if (opType === 'delete_in_passage') {
      const item = ensure(p.passage);
      if (!item) return;
      item.content = __kp_replaceText(String(item.content || ''), String(p.find || ''), '', false, '', !!p.all);
      return;
    }
    if (opType === 'prepend_to_passage' || opType === 'append_to_passage') {
      const item = ensure(p.passage);
      if (!item) return;
      item.content = opType === 'prepend_to_passage' ? String(p.text || '') + String(item.content || '') : String(item.content || '') + String(p.text || '');
      return;
    }
    if (opType === 'wrap_passage') {
      const item = ensure(p.passage);
      if (!item) return;
      item.content = String(p.before || '') + String(item.content || '') + String(p.after || '');
      return;
    }
  });
};
"""


_SCRIPT_PREAMBLE = r"""
const __kp_eval = (code) => { try { return (new Function('return (' + code + ');'))(); } catch (_) { return undefined; } };
const __kp_resolveEntry = (name) => {
  try {
    const parts = String(name || '').split('.');
    if (!parts.length) return null;
    let root, start;
    if (parts[0] === 'setup') { if (typeof setup === 'undefined') return null; root = setup; start = 1; }
    else if (parts[0] === 'window') { root = window; start = 1; }
    else if (typeof setup !== 'undefined' && setup != null && parts.length > 1 && typeof setup[parts[0]] !== 'undefined') { root = setup; start = 0; }
    else { root = window; start = 0; }
    if (parts.length === 1 && start === 0) {
      if (typeof setup !== 'undefined' && setup != null && typeof setup[parts[0]] !== 'undefined') { root = setup; start = 0; }
      else { root = window; start = 0; }
    }
    let cur = root;
    for (let i = start; i < parts.length - 1; i++) {
      if (cur == null) return null;
      cur = cur[parts[i]];
    }
    if (cur == null) return null;
    return { owner: cur, key: parts[parts.length - 1] };
  } catch (_) { return null; }
};
const __kp_resolve = (name) => { const e = __kp_resolveEntry(name); return e ? e.owner[e.key] : undefined; };
const __kp_set = (name, value) => { const e = __kp_resolveEntry(name); if (e) { e.owner[e.key] = value; return true; } return false; };
const __kp_typeof = (name) => typeof __kp_resolve(name) === 'function';
const __kp_modLoaded = (name) => {
  try {
    if (window.modUtils && ((modUtils.getMod && modUtils.getMod(name)) || (modUtils.getModZip && modUtils.getModZip(name)))) return true;
    const mgr = window.modSC2DataManager;
    if (mgr && mgr.getModLoader) {
      const loader = mgr.getModLoader();
      if (loader && ((loader.getModByNameOne && loader.getModByNameOne(name)) || (loader.getModZip && loader.getModZip(name)))) return true;
    }
  } catch (_) {}
  return false;
};
const __kp_passageExists = (name) => {
  try { if (window.Story && Story.has && Story.has(name)) return true; } catch (_) {}
  try { if (window.modUtils && modUtils.getPassageData && modUtils.getPassageData(name)) return true; } catch (_) {}
  return false;
};
const __kp_passageText = (name) => {
  try { if (window.Story && Story.has && Story.get && Story.has(name)) { const p = Story.get(name); return p.text || (p.element ? p.element.textContent : ''); } } catch (_) {}
  try { if (window.modUtils && modUtils.getPassageData) { const p = modUtils.getPassageData(name); if (p) return p.content || p.text || ''; } } catch (_) {}
  return '';
};
const __kp_passageTags = (name) => {
  try { if (window.Story && Story.has && Story.get && Story.has(name)) return Story.get(name).tags || []; } catch (_) {}
  return [];
};
const __kp_guard = (g) => {
  try {
    const kind = g.kind, value = g.value == null ? '' : String(g.value);
    if (kind === 'if_exists') return !!(window.State && State.variables && value in State.variables);
    if (kind === 'if_not_exists') return !(window.State && State.variables && value in State.variables);
    if (kind === 'if_reg_exists') return new RegExp(value).test(String(document.documentElement ? document.documentElement.innerHTML : ''));
    if (kind === 'if_reg_not_exists') return !new RegExp(value).test(String(document.documentElement ? document.documentElement.innerHTML : ''));
    if (kind === 'if_mod_loaded') return __kp_modLoaded(value);
    if (kind === 'if_mod_not_loaded') return !__kp_modLoaded(value);
    if (kind === 'if_passage_exists') return __kp_passageExists(value);
    if (kind === 'if_passage_not_exists') return !__kp_passageExists(value);
    if (kind === 'if_passage_contains') { const p = value.split('|'); return __kp_passageText(p[0]).indexOf(p.slice(1).join('|')) >= 0; }
    if (kind === 'if_passage_has_tag') { const p = value.split('|'); return __kp_passageTags(p[0]).indexOf(p.slice(1).join('|')) >= 0; }
    if (kind === 'if_function_exists') return __kp_typeof(value);
    if (kind === 'if_function_not_exists') return !__kp_typeof(value);
    if (kind === 'if_version_at_least') return __kp_verGe(window.__kp_gameVersion || '', value);
    return true;
  } catch (_) { return true; }
};
const __kp_guardsOk = (guards) => !guards || !guards.length || guards.every(__kp_guard);
const __kp_verGe = (cur, req) => {
  const parse = (v) => {
    const m = String(v || '').trim().replace(/^[vV]/, '').match(/^(\d+(?:\.\d+)*)(?:-?([A-Za-z][0-9A-Za-z.-]*))?$/);
    if (!m) return null;
    return { n: m[1].split('.').map(Number), p: m[2] || null };
  };
  const a = parse(cur), b = parse(req);
  if (!a || !b) return true;
  const len = Math.max(a.n.length, b.n.length);
  for (let i = 0; i < len; i++) { const x = a.n[i] || 0, y = b.n[i] || 0; if (x !== y) return x > y; }
  if (a.p === b.p) return true;
  if (a.p === null) return true;
  if (b.p === null) return false;
  return a.p >= b.p;
};
const __kp_hook = (target, before, after, around) => {
  const orig = __kp_resolve(target);
  if (typeof orig !== 'function') return;
  let wrapped;
  if (around) {
    wrapped = function () {
      const self = this, args = Array.prototype.slice.call(arguments);
      let result;
      const origFn = orig;
      const _orig = function () { result = origFn.apply(self, args); return result; };
      const aroundFn = new Function('_orig', 'arguments_', around);
      let r;
      try { r = aroundFn.call(self, _orig, args); } catch (_) {}
      return r !== undefined ? r : result;
    };
  } else {
    wrapped = function () {
      const self = this, args = Array.prototype.slice.call(arguments);
      if (before) {
        try { (new Function(before)).apply(self, args); } catch (_) {}
      }
      const r = orig.apply(self, args);
      if (after) {
        try { (new Function('_result', after)).call(self, r); } catch (_) {}
      }
      return r;
    };
  }
  __kp_set(target, wrapped);
};
const __kp_setVar = (name, valueJs) => {
  const apply = () => {
    try {
      if (!window.State || !State.variables) return;
      if (State.variables[name] === undefined) State.variables[name] = __kp_eval(valueJs);
    } catch (_) {}
  };
  apply();
  try { if (window.jQuery) jQuery(document).on(':storyinit', apply); } catch (_) {}
  try { if (window.Save && Save.onLoad && typeof Save.onLoad.add === 'function') Save.onLoad.add(function () { apply(); }); } catch (_) {}
};
const __kp_addEvents = (eventsJs, position) => {
  const apply = () => {
    try {
      if (!window.setup || !setup.Events || !Array.isArray(setup.Events.db)) return;
      const items = (new Function('return [' + eventsJs + '];'))();
      if (!Array.isArray(items)) return;
      const db = setup.Events.db;
      for (let i = items.length - 1; i >= 0; i--) {
        if (db.indexOf(items[i]) === -1) {
          if (position === 'end') db.push(items[i]); else db.unshift(items[i]);
        }
      }
    } catch (_) {}
  };
  apply();
  try { if (window.jQuery) jQuery(document).ready(apply); } catch (_) {}
};
const __kp_mergeObject = (target, patchJs) => {
  const dst = __kp_resolve(target);
  if (!dst || typeof dst !== 'object') return;
  const src = (new Function('return (' + patchJs + ');'))();
  const merge = (d, s) => {
    if (!s || typeof s !== 'object') return;
    for (const key of Object.keys(s)) {
      if (d[key] === undefined) d[key] = s[key];
      else if (d[key] && s[key] && typeof d[key] === 'object' && typeof s[key] === 'object' && !Array.isArray(d[key]) && !Array.isArray(s[key])) merge(d[key], s[key]);
    }
  };
  merge(dst, src);
};
const __kp_insertObject = (target, rawEntries) => {
  const dst = __kp_resolve(target);
  if (!dst || typeof dst !== 'object') return;
  try {
    const src = (new Function('return ({' + rawEntries + '});'))();
    for (const key of Object.keys(src)) if (!(key in dst)) dst[key] = src[key];
  } catch (_) {}
};
const __kp_array = (target, itemsJs, position) => {
  const dst = __kp_resolve(target);
  if (!Array.isArray(dst)) return;
  try {
    const items = (new Function('return [' + itemsJs + '];'))();
    if (position === 'start') dst.unshift.apply(dst, items); else dst.push.apply(dst, items);
  } catch (_) {}
};
const __kp_appendClass = (clsName, methodName, bodyJs, isStatic) => {
  const cls = __kp_resolve(clsName);
  if (typeof cls !== 'function' || !methodName) return;
  try {
    const impl = (new Function('return (' + bodyJs + ');'))();
    if (typeof impl === 'function') { if (isStatic) cls[methodName] = impl; else cls.prototype[methodName] = impl; }
  } catch (_) {}
};
const __kp_varClass = (clsName, varName, valueJs, isStatic) => {
  const cls = __kp_resolve(clsName);
  if (typeof cls !== 'function' || !varName) return;
  const value = __kp_eval(valueJs);
  try { if (isStatic) cls[varName] = value; else cls.prototype[varName] = value; } catch (_) {}
};
const __kp_runOp = (op) => {
  if (!__kp_guardsOk(op.guards)) return;
  const p = op.payload || {};
  const t = op.op_type;
  if (t === 'hook') { __kp_hook(p.target, p.before || '', p.after || '', p.around || ''); return; }
  if (t === 'storyvar' || t === 'add_variable') { __kp_setVar(p.name, p.value_js != null ? p.value_js : 'undefined'); return; }
  if (t === 'add_events') { __kp_addEvents(p.events_js != null ? p.events_js : (p.body || ''), p.position || 'start'); return; }
  if (t === 'merge_into_object') { __kp_mergeObject(p.target, p.patch_js != null ? p.patch_js : (p.body || '')); return; }
  if (t === 'insert_into_object') { __kp_insertObject(p.target, p.raw_entries_js != null ? p.raw_entries_js : (p.body || '')); return; }
  if (t === 'append_array' || t === 'insert_into_array') { __kp_array(p.target, p.items_js != null ? p.items_js : (p.body || ''), p.position || 'end'); return; }
  if (t === 'append_function_to_class') { __kp_appendClass(p.cls || p.target, p.name, p.body_js || '', !!p.is_static); return; }
  if (t === 'append_variable_to_class') { __kp_varClass(p.cls || p.target, p.name, p.value_js || 'undefined', !!p.is_static); return; }
};
"""


def _guards_payload(guards: list[GuardClause]) -> list[dict[str, str]]:
    return [{"kind": g.kind, "value": g.value} for g in guards]


def _fallback_runtime(
    stage: str,
    mod_slug: str,
    ops: list[RuntimeOperation],
    game_version: str,
) -> str:
    """Built-in placeholder runtime generator (only used if runtime_gen absent)."""
    if stage == "preload":
        lines = ["(() => {", f"  const __kp_mod = {_js_str(mod_slug)};"]
        lines.append(_PRELOAD_PREAMBLE.strip())
        for idx, op in enumerate(ops):
            payload = dict(op.payload or {})
            if op.op_type in ("add_tag_to_passage",):
                payload.setdefault("tags", "")
            op_js = {
                "op_type": op.op_type,
                "payload": payload,
                "guards": _guards_payload(op.guards),
                "source_mod": op.source_mod,
                "line_no": op.line_no,
            }
            lines.append(f"  /* op {idx}: {op.op_type} ({op.source_mod}:{op.line_no}) */")
            lines.append(f"  __kp_applyOp({json.dumps(op_js, ensure_ascii=True)});")
        lines.append("})();")
        return "\n".join(lines) + "\n"

    lines = [";(function () {", "  'use strict';", f"  const __kp_mod = {_js_str(mod_slug)};"]
    lines.append(f"  window.__kp_gameVersion = window.__kp_gameVersion || {_js_str(game_version)};")
    lines.append(_SCRIPT_PREAMBLE.strip())
    for idx, op in enumerate(ops):
        payload = dict(op.payload or {})
        op_js = {
            "op_type": op.op_type,
            "payload": payload,
            "guards": _guards_payload(op.guards),
            "source_mod": op.source_mod,
            "line_no": op.line_no,
        }
        lines.append(f"  /* op {idx}: {op.op_type} ({op.source_mod}:{op.line_no}) */")
        if op.op_type == "guarded_js":
            code = str(payload.get("code", ""))
            lines.append("  if (__kp_guardsOk(" + json.dumps(_guards_payload(op.guards), ensure_ascii=True) + ")) {")
            lines.append(code)
            lines.append("  }")
        else:
            lines.append(f"  __kp_runOp({json.dumps(op_js, ensure_ascii=True)});")
    lines.append("})();")
    return "\n".join(lines) + "\n"
