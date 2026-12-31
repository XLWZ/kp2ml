# SPDX-License-Identifier: LicenseRef-MITNC-1.1
# Rights-Reserved: TDM reserved under EU 2019/790 Art. 4(3), subject to LICENSE
"""Directive classifier for kp2ml: T1/T2/T3 tiers, Route D gatekeeping, report.

The classifier consumes parsed KittyPatcher directives plus the canonical CoT
ModLoader index and produces :class:`ClassifiedDirective` records with:

* target locations in the baseline (passages / JS / CSS / engine boundary);
* all eight Route D hard blacklists (BL1..BL8);
* the strict Route D whitelist (single-mod, conflict-free text anchors);
* T-tier + RouteStrategy assignment matching Section 4 of the feasibility
  report;
* diagnostics for version drift (anchors that no longer exist in v0.8.5e);
* a Markdown migration report.

Canonical locator helpers are imported at call time so unit tests can run
even while ``kp2ml.canonical`` is mocked or unavailable.
"""

from __future__ import annotations

import json
import re
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

from .models import (
    ALL_DIRECTIVES,
    BlacklistReason,
    CanonicalIndex,
    ClassifiedDirective,
    Directive,
    DYNAMIC_GUARD_KINDS,
    GuardClause,
    LocationMatch,
    ParsedMod,
    RouteStrategy,
    Tier,
    TopoOrderResult,
    has_forbidden_twee_name_chars,
    normalize_cot_version_semver,
    strip_e_tags,
    unescape_html_once,
)

# Directives that are explicitly blacklisted from Route D (BL1 / BL2 / BL6).
BL1_KINDS = frozenset({"replace_in_all_passages"})
BL2_KINDS = frozenset({"merge_into_object"})
BL6_KINDS = frozenset(
    {
        "add_storyvar",
        "append_array",
        "insert_into_array",
        "insert_into_object",
        "add_events",
        "append_function_to_class",
        "append_variable_to_class",
    }
)

# Strict Route D whitelist (Section 5.4 item 2).
ROUTE_D_WHITELIST = frozenset(
    {
        "replace",
        "legacy_replace",
        "replace_in_passage",
        "delete_in_passage",
        "prepend_to_passage",
        "append_to_passage",
        "insert_before",
        "insert_after",
        "add_passage",
        "clone_passage",
    }
)

# Only these complex Phase 1/2 text anchor kinds are actually delegated to the
# C# oracle when Route D is enabled.
PHASE12_ROUTE_D_KINDS = frozenset(
    {
        "replace",
        "legacy_replace",
        "replace_in_passage",
        "insert_before",
        "insert_after",
    }
)

# Kinds whose target is a passage (by name) and that need passage location checks.
_PASSAGE_TARGET_KINDS = frozenset(
    {
        "delete_in_passage",
        "replace_in_passage",
        "prepend_to_passage",
        "append_to_passage",
        "wrap_passage",
        "add_tag_to_passage",
        "remove_tag_from_passage",
        "rename_passage",
        "move_passage",
        "clone_passage",
        "delete_block",
    }
)

# Kinds that carry a search anchor and therefore can suffer version drift.
_ANCHOR_KINDS = frozenset(
    {
        "replace",
        "legacy_replace",
        "replace_reg",
        "insert_before",
        "insert_after",
        "delete_span",
        "delete_block",
        "delete_in_passage",
        "replace_in_passage",
        "replace_in_all_passages",
    }
)

_JS_FUNCTION_KINDS = frozenset(
    {
        "hook",
        "add_function",
        "replace_function",
        "replace_function_signature",
        "insert_into_function",
        "replace_in_function",
    }
)

_JS_STRUCT_KINDS = frozenset(
    {
        "append_array",
        "insert_into_array",
        "insert_into_object",
        "merge_into_object",
        "append_variable_to_class",
        "append_function_to_class",
    }
)


# ---------------------------------------------------------------------------
# Canonical locator access (call-time import + defensive fallback)
# ---------------------------------------------------------------------------


def _canonical_api() -> Any | None:
    try:
        from . import canonical as _canonical  # noqa: PLC0415 - optional at test time

        return _canonical
    except Exception:  # pragma: no cover - only when canonical.py is absent
        return None


def _safe_call(
    fn_name: str,
    index: CanonicalIndex,
    arg: str,
    *,
    kwargs: dict[str, Any] | None = None,
) -> list[LocationMatch] | None:
    api = _canonical_api()
    if api is None:
        return None
    fn = getattr(api, fn_name, None)
    if not callable(fn):
        return None
    try:
        result = fn(index, arg, **(kwargs or {}))
    except Exception:
        return None
    if isinstance(result, list):
        return [m for m in result if isinstance(m, LocationMatch)]
    return None


def _module_content(index: CanonicalIndex, name: str, region: str) -> str:
    if region == "js":
        mod = index.js_modules.get(name)
    elif region == "css":
        mod = index.css_modules.get(name)
    else:
        return ""
    return mod.content if mod is not None else ""


def _passage_bodies(index: CanonicalIndex, name: str) -> tuple[str, str]:
    passage = index.passages.get(name)
    if passage is None:
        return "", ""
    return passage.raw_body, passage.decoded_body


def _fallback_locate_needle(index: CanonicalIndex, needle: str) -> list[LocationMatch]:
    if not needle:
        return []
    out: list[LocationMatch] = []
    raw = index.raw_html_lf or ""
    if raw:
        head_end = index.story_start if index.story_start > 0 else 0
        pos = raw.find(needle, 0, head_end)
        if pos != -1:
            out.append(LocationMatch("head", "<head>", pos, "exact"))
        if 0 <= index.sugarcube_start < index.sugarcube_end:
            pos = raw.find(needle, index.sugarcube_start, index.sugarcube_end)
            if pos != -1:
                out.append(
                    LocationMatch("sugarcube", "script-sugarcube", pos, "exact")
                )
    for name in index.js_order:
        mod = index.js_modules.get(name)
        if mod is None:
            continue
        pos = mod.content.find(needle)
        if pos != -1:
            out.append(LocationMatch("js", name, mod.start + pos, "exact"))
    for name in index.css_order:
        mod = index.css_modules.get(name)
        if mod is None:
            continue
        pos = mod.content.find(needle)
        if pos != -1:
            out.append(LocationMatch("css", name, mod.start + pos, "exact"))
    for name in index.passage_order:
        passage = index.passages.get(name)
        if passage is None:
            continue
        if needle in passage.decoded_body:
            out.append(LocationMatch("passage", name, passage.start, "decoded"))
        elif needle in passage.raw_body:
            out.append(LocationMatch("passage", name, passage.start, "exact"))
    return out


def _fallback_locate_regex(index: CanonicalIndex, pattern: str) -> list[LocationMatch]:
    if not pattern:
        return []
    try:
        rx = re.compile(pattern, re.DOTALL)
    except re.error:
        return []
    out: list[LocationMatch] = []
    raw = index.raw_html_lf or ""
    if raw:
        head_end = index.story_start if index.story_start > 0 else 0
        m = rx.search(raw, 0, head_end)
        if m:
            out.append(LocationMatch("head", "<head>", m.start(), "regex"))
        if 0 <= index.sugarcube_start < index.sugarcube_end:
            m = rx.search(raw, index.sugarcube_start, index.sugarcube_end)
            if m:
                out.append(
                    LocationMatch("sugarcube", "script-sugarcube", m.start(), "regex")
                )
    for name in index.js_order:
        mod = index.js_modules.get(name)
        if mod is None:
            continue
        m = rx.search(mod.content)
        if m:
            out.append(LocationMatch("js", name, mod.start + m.start(), "regex"))
    for name in index.css_order:
        mod = index.css_modules.get(name)
        if mod is None:
            continue
        m = rx.search(mod.content)
        if m:
            out.append(LocationMatch("css", name, mod.start + m.start(), "regex"))
    for name in index.passage_order:
        passage = index.passages.get(name)
        if passage is None:
            continue
        if rx.search(passage.decoded_body):
            out.append(LocationMatch("passage", name, passage.start, "regex"))
        elif rx.search(passage.raw_body):
            out.append(LocationMatch("passage", name, passage.start, "regex"))
    return out


def _function_patterns(func_name: str) -> list[re.Pattern[str]]:
    escaped_full = re.escape(func_name)
    last = func_name.split(".")[-1]
    escaped_last = re.escape(last)
    return [
        re.compile(r"\bfunction\s+" + escaped_last + r"\s*\("),
        re.compile(
            r"(?:^|[^\w$.])(?:setup|window)\." + escaped_last
            + r"\s*=\s*(?:async\s+)?function\b"
        ),
        re.compile(
            r"(?:^|[^\w$])" + escaped_full + r"\s*[:=]\s*(?:async\s+)?function\b"
        ),
        re.compile(
            r"(?:^|[^\w$])" + escaped_last + r"\s*[:=]\s*(?:async\s+)?function\b"
        ),
        re.compile(
            r"(?:^|[^\w$])(?:setup|window)\." + escaped_last
            + r"\s*=\s*(?:async\s+)?(?:\([^)]*\)|[A-Za-z_$][\w$]*)\s*=>"
        ),
        re.compile(
            r"(?:^|[\s;,(])" + escaped_last
            + r"\s*=\s*(?:async\s+)?(?:\([^)]*\)|[A-Za-z_$][\w$]*)\s*=>"
        ),
        re.compile(
            r"(?:^|\n)[ \t]*(?:static\s+)?(?:async\s+)?" + escaped_last
            + r"\s*\([^)\n]*\)\s*\{"
        ),
    ]


def _fallback_locate_function(index: CanonicalIndex, func_name: str) -> list[LocationMatch]:
    if not func_name:
        return []
    patterns = _function_patterns(func_name)
    out: list[LocationMatch] = []
    for name in index.js_order:
        mod = index.js_modules.get(name)
        if mod is None:
            continue
        content = mod.content
        best: int | None = None
        for pat in patterns:
            m = pat.search(content)
            if m and (best is None or m.start() < best):
                best = m.start()
        if best is not None:
            out.append(LocationMatch("js", name, mod.start + best, "regex"))
    return out


def _fallback_locate_identifier(index: CanonicalIndex, ident: str) -> list[LocationMatch]:
    if not ident:
        return []
    last = ident.split(".")[-1]
    patterns = [
        re.compile(r"\b(?:const|let|var)\s+" + re.escape(ident) + r"\s*="),
        re.compile(r"\bclass\s+" + re.escape(last) + r"\b"),
        re.compile(r"\b(?:setup|window)\." + re.escape(last) + r"\s*="),
        re.compile(r"\bfunction\s+" + re.escape(last) + r"\s*\("),
    ]
    out: list[LocationMatch] = []
    for name in index.js_order:
        mod = index.js_modules.get(name)
        if mod is None:
            continue
        content = mod.content
        if ident not in content and last not in content:
            continue
        best: int | None = None
        for pat in patterns:
            m = pat.search(content)
            if m and (best is None or m.start() < best):
                best = m.start()
        if best is not None:
            out.append(LocationMatch("js", name, mod.start + best, "regex"))
    return out


def _locate_needle(index: CanonicalIndex, needle: str) -> list[LocationMatch]:
    found = _safe_call("locate_needle", index, needle)
    if found is not None:
        return found
    return _fallback_locate_needle(index, needle)


def _locate_regex(index: CanonicalIndex, pattern: str) -> list[LocationMatch]:
    found = _safe_call("locate_regex", index, pattern)
    if found is not None:
        return found
    return _fallback_locate_regex(index, pattern)


def _locate_function(index: CanonicalIndex, target: str) -> list[LocationMatch]:
    found = _safe_call("locate_function", index, target)
    if found:
        return found
    if "." in target:
        found = _safe_call("locate_function", index, target.split(".")[-1])
        if found:
            return found
    return _fallback_locate_function(index, target)


def _locate_identifier_in_js(index: CanonicalIndex, ident: str) -> list[LocationMatch]:
    found = _safe_call("locate_identifier_in_js", index, ident)
    if found:
        return found
    if "." in ident:
        found = _safe_call("locate_identifier_in_js", index, ident.split(".")[-1])
        if found:
            return found
    return _fallback_locate_identifier(index, ident)


def _locate_to_wildcard(index: CanonicalIndex, needle: str) -> list[LocationMatch]:
    """Locate a KittyPatcher ``[to]`` wildcard anchor in the baseline."""
    if "[to]" not in needle:
        return []
    prefix, suffix = needle.split("[to]", 1)
    try:
        rx = re.compile(re.escape(prefix) + r"(.*?)" + re.escape(suffix), re.DOTALL)
    except re.error:
        return []
    out: list[LocationMatch] = []
    raw = index.raw_html_lf or ""
    if raw:
        head_end = index.story_start if index.story_start > 0 else 0
        m = rx.search(raw, 0, head_end)
        if m:
            out.append(LocationMatch("head", "<head>", m.start(), "regex"))
        if 0 <= index.sugarcube_start < index.sugarcube_end:
            m = rx.search(raw, index.sugarcube_start, index.sugarcube_end)
            if m:
                out.append(
                    LocationMatch("sugarcube", "script-sugarcube", m.start(), "regex")
                )
    for name in index.js_order:
        mod = index.js_modules.get(name)
        if mod is None:
            continue
        m = rx.search(mod.content)
        if m:
            out.append(LocationMatch("js", name, mod.start + m.start(), "regex"))
    for name in index.css_order:
        mod = index.css_modules.get(name)
        if mod is None:
            continue
        m = rx.search(mod.content)
        if m:
            out.append(LocationMatch("css", name, mod.start + m.start(), "regex"))
    for name in index.passage_order:
        passage = index.passages.get(name)
        if passage is None:
            continue
        if rx.search(passage.decoded_body):
            out.append(LocationMatch("passage", name, passage.start, "regex"))
        elif rx.search(passage.raw_body):
            out.append(LocationMatch("passage", name, passage.start, "regex"))
    return out


# ---------------------------------------------------------------------------
# Complex Hook parameter detection (BL4)
# ---------------------------------------------------------------------------


def _extract_parens(content: str, open_pos: int) -> str:
    if open_pos < 0 or open_pos >= len(content) or content[open_pos] != "(":
        return ""
    depth = 0
    quote: str | None = None
    escaped = False
    i = open_pos
    while i < len(content):
        ch = content[i]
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
                    return content[open_pos + 1 : i]
        i += 1
    return content[open_pos + 1 :]


def _params_are_complex(params: str) -> bool:
    s = params.strip()
    if not s:
        return False
    if "=" in s or "..." in s:
        return True
    # Destructured parameters at the top level (object/array patterns).
    if re.search(r"(^|,)\s*[\[{]", s):
        return True
    return False


def _function_params_are_complex(index: CanonicalIndex, target: str) -> bool:
    """Return True if the baseline function's parameter list is complex (BL4)."""
    if not target:
        return False
    last = target.split(".")[-1]
    patterns = [
        (
            re.compile(r"\bfunction\s+" + re.escape(last) + r"\s*\("),
            "paren_at_end",
        ),
        (
            re.compile(
                r"(?:^|[^\w$])" + re.escape(target)
                + r"\s*[:=]\s*(?:async\s+)?function\s*\("
            ),
            "paren_at_end",
        ),
        (
            re.compile(
                r"(?:^|[^\w$])" + re.escape(last)
                + r"\s*[:=]\s*(?:async\s+)?function\s*\("
            ),
            "paren_at_end",
        ),
        (
            re.compile(
                r"(?:^|\n)[ \t]*(?:static\s+)?(?:async\s+)?" + re.escape(last)
                + r"\s*\("
            ),
            "paren_at_end",
        ),
        (
            re.compile(
                r"(?:^|[^\w$])(?:" + re.escape(target) + "|" + re.escape(last)
                + r")\s*=\s*(?:async\s+)?\("
            ),
            "paren_at_end",
        ),
    ]
    for name in index.js_order:
        mod = index.js_modules.get(name)
        if mod is None:
            continue
        content = mod.content
        for pat, _mode in patterns:
            for m in pat.finditer(content):
                open_pos = m.end() - 1
                params = _extract_parens(content, open_pos)
                if _params_are_complex(params):
                    return True
        # Single-identifier arrow functions are not complex.
    return False


# ---------------------------------------------------------------------------
# Location planning
# ---------------------------------------------------------------------------


def _passage_loc(index: CanonicalIndex, name: str, mode: str = "exact") -> list[LocationMatch]:
    passage = index.passages.get(name)
    if passage is None:
        return []
    return [LocationMatch("passage", name, passage.start, mode)]


def _locate_directive(d: Directive, index: CanonicalIndex) -> list[LocationMatch]:
    kind = d.kind
    target = d.target or ""
    find = d.find or ""

    if kind in ("replace", "legacy_replace"):
        needle = find
        locs = _locate_needle(index, needle) if needle else []
        if not locs and "[to]" in needle:
            locs = _locate_to_wildcard(index, needle)
        return locs

    if kind == "replace_reg":
        pattern = find or target
        return _locate_regex(index, pattern) if pattern else []

    if kind in ("insert_before", "insert_after"):
        needle = find or target
        locs = _locate_needle(index, needle) if needle else []
        if not locs and "[to]" in needle:
            locs = _locate_to_wildcard(index, needle)
        return locs

    if kind == "delete_block":
        # KittyPatcher v0.7.1 Delete Block removes a whole passage by name.
        name = target or find
        if name in index.passages:
            return _passage_loc(index, name)
        needle = find or target
        return _locate_needle(index, needle) if needle else []

    if kind == "delete_span":
        start = find or target
        return _locate_needle(index, start) if start else []

    if kind in (
        "delete_in_passage",
        "replace_in_passage",
        "prepend_to_passage",
        "append_to_passage",
        "wrap_passage",
    ):
        return _passage_loc(index, target)

    if kind == "replace_in_all_passages":
        tag = target
        if not tag:
            return []
        out: list[LocationMatch] = []
        for name in index.passage_order:
            passage = index.passages.get(name)
            if passage is not None and tag in passage.tags:
                out.append(LocationMatch("passage", name, passage.start, "exact"))
        return out

    if kind in (
        "add_tag_to_passage",
        "remove_tag_from_passage",
        "rename_passage",
        "move_passage",
        "clone_passage",
    ):
        return _passage_loc(index, target)

    if kind in _JS_FUNCTION_KINDS:
        return _locate_function(index, target)

    if kind in _JS_STRUCT_KINDS:
        locs = _locate_identifier_in_js(index, target)
        if not locs:
            locs = _locate_function(index, target)
        return locs

    if kind in ("add_variable", "add_storyvar"):
        return _passage_loc(index, "StoryInit")

    # add_passage, add_javascript, add_css, add_events: no baseline anchor.
    return []


# ---------------------------------------------------------------------------
# Tier / RouteStrategy assignment
# ---------------------------------------------------------------------------


def _assign_tier_strategy(
    d: Directive,
    index: CanonicalIndex,
    *,
    encrypted: bool,
    reasons: list[BlacklistReason],
    locs: list[LocationMatch],
    route_d_selected: bool,
) -> tuple[Tier, RouteStrategy]:
    if encrypted:
        return Tier.BLOCKED, RouteStrategy.REJECTED

    if BlacklistReason.BL7_ENGINE_CORE_OR_HEAD in reasons:
        return Tier.T3, RouteStrategy.MANUAL_T3

    if d.kind not in ALL_DIRECTIVES:
        return Tier.T3, RouteStrategy.MANUAL_T3

    if route_d_selected:
        return Tier.T2, RouteStrategy.ROUTE_D

    kind = d.kind
    has_any_guard = bool(d.guards)
    guarded = any(g.kind in DYNAMIC_GUARD_KINDS for g in d.guards)

    if kind == "hook":
        return Tier.T1, RouteStrategy.RUNTIME_HOOK

    if kind in ("add_javascript", "add_css", "add_function"):
        return Tier.T1, RouteStrategy.STATIC

    if kind in (
        "add_events",
        "append_array",
        "insert_into_array",
        "insert_into_object",
        "merge_into_object",
        "append_function_to_class",
        "append_variable_to_class",
    ):
        return Tier.T1, RouteStrategy.RUNTIME_BRIDGE

    if kind in ("add_variable", "add_storyvar"):
        return Tier.T1, (
            RouteStrategy.RUNTIME_BRIDGE if guarded else RouteStrategy.STATIC
        )

    if kind == "add_passage":
        name = d.target or str(d.passage_meta.get("name", ""))
        if has_forbidden_twee_name_chars(name) or guarded:
            return Tier.T2, RouteStrategy.RUNTIME_BRIDGE
        return Tier.T1, RouteStrategy.STATIC

    if kind == "clone_passage":
        src = d.target
        dst = d.secondary_target
        if (
            src in index.passages
            and not has_forbidden_twee_name_chars(dst or src)
            and not guarded
        ):
            return Tier.T1, RouteStrategy.STATIC
        return Tier.T2, RouteStrategy.RUNTIME_BRIDGE

    if kind in (
        "add_tag_to_passage",
        "remove_tag_from_passage",
        "rename_passage",
        "move_passage",
    ):
        return Tier.T2, RouteStrategy.RUNTIME_BRIDGE

    if kind == "replace_in_all_passages":
        if not has_any_guard and locs:
            return Tier.T2, RouteStrategy.STATIC
        return Tier.T2, RouteStrategy.RUNTIME_BRIDGE

    if kind in (
        "delete_in_passage",
        "replace_in_passage",
        "prepend_to_passage",
        "append_to_passage",
        "wrap_passage",
    ):
        if guarded:
            return Tier.T1, RouteStrategy.RUNTIME_BRIDGE
        if not locs:
            return Tier.T2, RouteStrategy.RUNTIME_BRIDGE
        return Tier.T1, RouteStrategy.STATIC

    if kind == "delete_span":
        if guarded:
            return Tier.T2, RouteStrategy.RUNTIME_BRIDGE
        return (
            (Tier.T1, RouteStrategy.STATIC)
            if locs
            else (Tier.T2, RouteStrategy.RUNTIME_BRIDGE)
        )

    if kind == "delete_block":
        target_name = d.target or d.find
        if target_name in index.passages or guarded:
            # Removing a whole passage needs a runtime preload op.
            return Tier.T1, RouteStrategy.RUNTIME_BRIDGE
        return (
            (Tier.T1, RouteStrategy.STATIC)
            if locs
            else (Tier.T2, RouteStrategy.RUNTIME_BRIDGE)
        )

    if kind in ("insert_before", "insert_after"):
        wants_runtime = _has_runtime_insert_modifier(d.modifiers)
        if guarded or wants_runtime:
            return Tier.T2, RouteStrategy.RUNTIME_BRIDGE
        if locs and all(loc.region == "passage" for loc in locs):
            return Tier.T1, RouteStrategy.STATIC
        if locs:
            return Tier.T2, RouteStrategy.STATIC
        return Tier.T2, RouteStrategy.STATIC

    if kind in ("replace", "legacy_replace"):
        if guarded:
            return Tier.T2, RouteStrategy.RUNTIME_BRIDGE
        if locs:
            return Tier.T1, RouteStrategy.STATIC
        # Emitted as a static patch but anchor missing -> version drift.
        return Tier.T2, RouteStrategy.STATIC

    if kind == "replace_reg":
        if guarded or not locs:
            return Tier.T2, RouteStrategy.RUNTIME_BRIDGE
        return Tier.T1, RouteStrategy.STATIC

    if kind in ("replace_function", "replace_function_signature"):
        return Tier.T2, (
            RouteStrategy.STATIC
            if any(loc.region == "js" for loc in locs)
            else RouteStrategy.RUNTIME_BRIDGE
        )

    if kind in ("insert_into_function", "replace_in_function"):
        return Tier.T2, (
            RouteStrategy.STATIC
            if any(loc.region == "js" for loc in locs)
            else RouteStrategy.RUNTIME_BRIDGE
        )

    return Tier.T2, RouteStrategy.RUNTIME_BRIDGE


def _has_runtime_insert_modifier(modifiers: list[str]) -> bool:
    for raw in modifiers or []:
        m = raw.strip().lower()
        if m == "once" or m.startswith("typeof:"):
            return True
    return False


# ---------------------------------------------------------------------------
# Passage anchor helpers (used by Route D eligibility gates)
# ---------------------------------------------------------------------------

_OPEN_TAG_HINT_RE = re.compile(
    r'(?:<tw-passagedata\b|\b(?:pid|name|tags|position|size)\s*=\s*["\'])'
)
_AUTO_ATTR_RE = re.compile(r'(pid|position)\s*=\s*["\']auto["\']', re.IGNORECASE)


def _anchor_matches_text(content: str, needle: str) -> bool:
    if not content or not needle:
        return False
    if needle in content:
        return True
    if "[to]" in needle:
        prefix, suffix = needle.split("[to]", 1)
        try:
            if re.search(
                re.escape(prefix) + r"(.*?)" + re.escape(suffix),
                content,
                re.DOTALL,
            ):
                return True
        except re.error:
            pass
    if "\n" in needle:
        lines = [line.strip() for line in needle.split("\n")]
        if len(lines) >= 2 and any(lines):
            try:
                pattern = r"[ \t]*\n[ \t]*".join(re.escape(line) for line in lines)
                if re.search(pattern, content):
                    return True
            except re.error:
                pass
    if _AUTO_ATTR_RE.search(needle):
        pieces: list[str] = []
        last = 0
        for m in _AUTO_ATTR_RE.finditer(needle):
            pieces.append(re.escape(needle[last : m.start()]))
            attr = m.group(1).lower()
            pieces.append(attr + r'=["\'][^"\']*["\']')
            last = m.end()
        pieces.append(re.escape(needle[last:]))
        try:
            if re.search("".join(pieces), content, re.DOTALL):
                return True
        except re.error:
            pass
    return False


def _passage_anchor_matched(index: CanonicalIndex, target: str, find: str) -> bool:
    passage = index.passages.get(target)
    if passage is None or not find:
        return False
    cleaned = unescape_html_once(strip_e_tags(find))
    variants = [find]
    if cleaned != find:
        variants.append(cleaned)
    for variant in variants:
        if _anchor_matches_text(passage.decoded_body, variant):
            return True
        if _anchor_matches_text(passage.raw_body, variant):
            return True
    if _OPEN_TAG_HINT_RE.search(find):
        candidates = (
            passage.open_tag + passage.raw_body,
            passage.open_tag + passage.decoded_body,
        )
        for variant in variants:
            for full in candidates:
                if _anchor_matches_text(full, variant):
                    return True
    return False


def _strip_timing_keys(value: Any) -> Any:
    """Drop nondeterministic timing keys from Route D audit summaries."""
    if isinstance(value, dict):
        return {
            key: _strip_timing_keys(item)
            for key, item in value.items()
            if str(key) not in ("elapsed_sec", "elapsed", "duration_sec", "duration_ms")
        }
    if isinstance(value, list):
        return [_strip_timing_keys(item) for item in value]
    return value


# ---------------------------------------------------------------------------
# Semantic fixes and diagnostics
# ---------------------------------------------------------------------------


_SEMANTIC_FIXES: dict[str, list[str]] = {
    "replace": [
        "Absorbs v0.7.5 _is_in_script_block boundary and script-block quote fallback; "
        "core replacePatchList uses a callback replacement (immune to $& / $' injection).",
        "Multi-mod same-anchor conflicts are merged in topological order instead of "
        "the C#/Python last-wins failure (Failed: -2/-1).",
    ],
    "legacy_replace": [
        "Legacy ~~/~ syntax normalized to the same safe replacePatchList/TweeReplacer path.",
        "Multi-mod same-anchor conflicts merged in topological order (no last-wins loss).",
    ],
    "replace_reg": [
        "Regex capture-group span replacement compiled at build time (right-to-left group "
        "rewrites preserved); DOTALL semantics aligned.",
    ],
    "insert_before": [
        "Avoids Python v0.7.6 stale passage offset truncation; TweeReplacer or runtime op.",
        "ONCE/typeof modifiers handled without unsafe static Text mutations.",
    ],
    "insert_after": [
        "Avoids Python v0.7.6 stale passage offset truncation; TweeReplacer or runtime op.",
        "ONCE/typeof modifiers handled without unsafe static Text mutations.",
    ],
    "delete_block": [
        "Deletes a whole passage via runtime preload SC2DataInfo mutation (cannot be "
        "expressed as a static patch); anchor fallback uses core replacePatchList to: ''.",
    ],
    "delete_span": [
        "Span expanded at build time to an exact literal; static deletions use core "
        "replacePatchList with to: '' (callback immune to $&/$'), never the Addon string patcher.",
    ],
    "delete_in_passage": [
        "Uses core replacePatchList with to: '' or TweeReplacer empty-capture-group "
        "bypass (regex '()' -> '$1'), never the TweeReplacer falsy replace:'' trap.",
    ],
    "replace_in_passage": [
        "Targeted passage patch via core replacePatchList or TweeReplacer (targeted to the "
        "exact passage, avoiding v0.7.6 full-HTML fallback collateral).",
    ],
    "prepend_to_passage": [
        "Uses TweeReplacer findRegex '^' or runtime preload; never the dead Twee prefix/postfix addon.",
    ],
    "append_to_passage": [
        "Uses TweeReplacer findRegex '$' or runtime preload; never the dead Twee prefix/postfix addon.",
    ],
    "wrap_passage": [
        "Combines before/after into a single TweeReplacer ^([\\s\\S]*)$ or runtime wrap op; "
        "avoids Python v0.7.6 stale offset corruption.",
    ],
    "add_tag_to_passage": [
        "Runtime preload mutates SC2DataInfo passage tags (TweeReplacer cannot rewrite the "
        "<tw-passagedata tags> attribute).",
    ],
    "remove_tag_from_passage": [
        "Runtime preload filters SC2DataInfo passage tags.",
    ],
    "rename_passage": [
        "Runtime preload renames SC2DataInfo passage name with collision-safe handling.",
    ],
    "move_passage": [
        "Runtime preload performs rename + rewrites goto/link/display/include/passage: "
        "references, avoiding v0.7.6 stale _passage_meta offsets.",
    ],
    "clone_passage": [
        "Three-way syntax superset (C# / Python / README); static vanilla clones emit a "
        "new .twee passage, dynamic/mod-added clones use preload clone_passage "
        "(avoids Python KeyError guards crash).",
    ],
    "replace_in_all_passages": [
        "Fixes Python v0.7.1 0-match bug, v0.7.6 stale offset truncation of <tw-passagedata> "
        "open tags, and C# v1.0.0 silent unimplemented Failed: 0; exact tag matching.",
    ],
    "add_variable": [
        "StoryInit <<set>> plus runtime Save.onLoad.add idempotent fallback for old saves.",
    ],
    "add_storyvar": [
        "Removes the invalid legacy save-field registration; uses StoryInit initialization + "
        "Save.onLoad.add idempotent fallback (SC2 auto-serializes all $ variables).",
    ],
    "merge_into_object": [
        "Fixes Python flat-regex / C# missing trailing-comma & no-dedup SyntaxError via "
        "runtime kpMergeMissing (non-overwriting, nested-safe).",
    ],
    "insert_into_object": [
        "Runtime property assignment / Object.assign avoids static JS modifications that "
        "break under ModI18N 30-byte fuzzy matching.",
    ],
    "append_array": [
        "Runtime targetArray.push(...) avoids static JS edits and ModI18N offsets.",
    ],
    "insert_into_array": [
        "Runtime indexOf + splice avoids static JS edits and ModI18N offsets.",
    ],
    "append_function_to_class": [
        "Runtime prototype/static method mount supports unlimited stacking, no static JS edits.",
    ],
    "append_variable_to_class": [
        "Runtime Object.defineProperty / assignment mount, no static JS edits.",
    ],
    "add_function": [
        "Namespaced user script with leading ';' + strict IIFE prevents ASI concatenation "
        "crash (e.g. WhoIsHere 1.0.0 missing trailing semicolon).",
    ],
    "replace_function": [
        "Exact JS module replacePatchList (after ModI18N) or runtime override; closure-safe.",
    ],
    "replace_function_signature": [
        "Exact JS module parameter-list patch or runtime wrapper handles defaults/reordering.",
    ],
    "insert_into_function": [
        "Exact JS module context patch (step 8, after ModI18N) or runtime hook; no naive "
        "parameter split.",
    ],
    "replace_in_function": [
        "Scoped to the located function body; exact JS module patch after ModI18N.",
    ],
    "hook": [
        "Replaces KittyPatcher source-rewrite hooks (multi-hook dead code after return, "
        "undefined _result, host path leak) with chainable runtime wrappers preserving "
        "this/args/return value.",
        "Fixes around: no-arg IIFE swallowing return values and naive params.split(',') "
        "breaking default/destructured/...rest parameters.",
    ],
    "add_javascript": [
        "Emitted into a unique namespaced script file with leading ';' + strict IIFE; "
        "never overwrites the 75 vanilla JS modules.",
    ],
    "add_css": [
        "Emitted into a unique namespaced CSS file; never overwrites the 11 vanilla styles.",
    ],
    "add_events": [
        "Runtime setup.Events.db.unshift/push instead of static registry injection "
        "(immune to ModI18N offsets; no route D).",
    ],
    "add_passage": [
        "Strips <e> wrappers and unescapes HTML entities exactly once; valid names emit "
        "Twee 3 into tweeFileList, names with : \" \\ / [ ] downgrade to preload inject_passage.",
    ],
    "append_variable_to_class": [
        "Runtime prototype/static property mount.",
    ],
}


def _semantic_fixes_for(d: Directive, reasons: list[BlacklistReason]) -> list[str]:
    out = list(_SEMANTIC_FIXES.get(d.kind, []))
    if any(g.kind == "if_version_at_least" for g in d.guards):
        out.append(
            "IfVersionAtLeast normalized to CoT semver and emitted as a GameVersion "
            "dependence (fixes Python Tweego-version always-true and C# 99999.0.0 pass)."
        )
    if BlacklistReason.BL5_DYNAMIC_OR_VERSION_GUARD in reasons:
        out.append(
            "Dynamic guard compiled to runtime evaluation in generated bridge script "
            "(offline freezing avoided; excluded from Route D)."
        )
    return out


# ---------------------------------------------------------------------------
# Main classification entry point
# ---------------------------------------------------------------------------


def classify_directives(
    ordered_mods: list[ParsedMod],
    index: CanonicalIndex,
    *,
    enable_route_d: bool = False,
) -> list[ClassifiedDirective]:
    """Classify directives from topologically ordered mods into tiers/strategies."""
    # Pre-compute multi-mod conflict buckets (BL3).
    replace_anchor_mods: dict[tuple[str, str], set[int]] = defaultdict(set)
    hook_target_mods: dict[str, set[int]] = defaultdict(set)
    for mod_idx, mod in enumerate(ordered_mods):
        for d in mod.directives:
            if d.kind in ("replace", "legacy_replace"):
                anchor = (d.find or "").strip()
                key = (d.target or "", anchor)
                if anchor or d.target:
                    replace_anchor_mods[key].add(mod_idx)
            elif d.kind == "hook":
                target = (d.target or "").strip()
                if target:
                    hook_target_mods[target].add(mod_idx)

    conflict_replace = {k for k, mods in replace_anchor_mods.items() if len(mods) > 1}
    conflict_hooks = {k for k, mods in hook_target_mods.items() if len(mods) > 1}

    # Package-declared functions / passages: anchors for these are created by
    # the converted package itself and must not be reported as baseline drift.
    added_function_names: set[str] = set()
    declared_passage_names: set[str] = set()
    for mod in ordered_mods:
        for d in mod.directives:
            if d.kind == "add_function" and d.target:
                added_function_names.add(d.target)
                added_function_names.add(d.target.split(".")[-1])
            elif d.kind == "add_passage":
                pname = d.target or str((d.passage_meta or {}).get("name", ""))
                if pname:
                    declared_passage_names.add(pname)
            elif d.kind == "clone_passage":
                if d.secondary_target:
                    declared_passage_names.add(d.secondary_target)

    results: list[ClassifiedDirective] = []
    for mod in ordered_mods:
        encrypted = bool(mod.is_encrypted)
        for d in mod.directives:
            reasons: list[BlacklistReason] = []
            diagnostics: list[str] = []
            kind = d.kind

            # BL8: encrypted input is hard-blocked.
            if encrypted:
                reasons.append(BlacklistReason.BL8_KITTY_ENCODE_ENCRYPTED)
                diagnostics.append(
                    "BL8: encrypted KittyEncode .mod is a closed-source hard block; "
                    "no conversion performed (obtain plaintext from the author)."
                )

            # Locate directive targets in the baseline.
            locs = _locate_directive(d, index) if not encrypted else []

            # BL1 / BL2 / BL6.
            if kind in BL1_KINDS:
                reasons.append(BlacklistReason.BL1_REPLACE_IN_ALL_PASSAGES)
            if kind in BL2_KINDS:
                reasons.append(BlacklistReason.BL2_MERGE_INTO_OBJECT)
            if kind in BL6_KINDS:
                reasons.append(BlacklistReason.BL6_STORYVAR_OR_JS_STRUCT)

            # BL3: multi-mod same-anchor / same-function conflicts.
            if kind in ("replace", "legacy_replace"):
                key = (d.target or "", (d.find or "").strip())
                if key in conflict_replace:
                    reasons.append(BlacklistReason.BL3_MULTI_MOD_CONFLICT_OR_HOOK)
                    diagnostics.append(
                        "BL3: multi-mod same-anchor Replace conflict; merged in "
                        "topological order by kp2ml, Route D forbidden."
                    )
            elif kind == "hook":
                target = (d.target or "").strip()
                if target in conflict_hooks:
                    reasons.append(BlacklistReason.BL3_MULTI_MOD_CONFLICT_OR_HOOK)
                    diagnostics.append(
                        "BL3: multi-mod Hook on the same function; runtime chain "
                        "wrapper handles stacking, Route D forbidden."
                    )

            # BL4: Hook around / complex parameters.
            if kind == "hook":
                subs = d.sub_sections or {}
                if "around" in subs:
                    reasons.append(BlacklistReason.BL4_HOOK_AROUND_OR_COMPLEX_PARAMS)
                    diagnostics.append(
                        "BL4: Hook around: detected (KittyPatcher no-arg IIFE swallows "
                        "return values); runtime chain wrapper emitted."
                    )
                if _function_params_are_complex(index, d.target):
                    if BlacklistReason.BL4_HOOK_AROUND_OR_COMPLEX_PARAMS not in reasons:
                        reasons.append(BlacklistReason.BL4_HOOK_AROUND_OR_COMPLEX_PARAMS)
                    diagnostics.append(
                        "BL4: target function has default/destructured/...rest params; "
                        "naive params.split(',') would break; runtime ...args wrapper emitted."
                    )

            # BL5: any dynamic guard (including IfVersionAtLeast).
            if any(g.kind in DYNAMIC_GUARD_KINDS for g in d.guards):
                reasons.append(BlacklistReason.BL5_DYNAMIC_OR_VERSION_GUARD)
                diagnostics.append(
                    "BL5: dynamic/version guard present; compiled to runtime evaluation, "
                    "rejected from Route D (offline freezing/always-true hazards)."
                )

            # BL7: engine core / head touches.
            hit_regions = sorted(
                {loc.region for loc in locs if loc.region in ("head", "sugarcube")}
            )
            if hit_regions:
                reasons.append(BlacklistReason.BL7_ENGINE_CORE_OR_HEAD)
                diagnostics.append(
                    "BL7: match touches <head> or <script id='script-sugarcube'> "
                    f"({', '.join(hit_regions)}); T3 hard boundary, manual migration required."
                )

            # Version drift diagnostics for anchor kinds.
            if not encrypted and kind in _ANCHOR_KINDS:
                anchor = (d.find or d.target or "").strip()
                if anchor and not locs:
                    declared_target = (
                        kind in _PASSAGE_TARGET_KINDS
                        and (d.target or "") in declared_passage_names
                    )
                    if not declared_target:
                        diagnostics.append(
                            f"Version drift: anchor miss — {kind} target not found in "
                            f"baseline {index.game_version or 'v?'}; manual review required "
                            f"(target='{anchor[:80]}')."
                        )
                elif anchor and kind == "replace_in_all_passages" and not locs:
                    diagnostics.append(
                        "Version drift: tag matches 0 passages in baseline "
                        f"{index.game_version or 'v?'} (exact tag match)."
                    )
            if not encrypted and kind == "replace_in_all_passages" and not locs:
                # Already recorded above if anchor exists; always record exact-tag miss.
                if not any("tag matches 0 passages" in msg for msg in diagnostics):
                    diagnostics.append(
                        f"Version drift: tag '{d.target}' matches 0 passages in baseline "
                        f"{index.game_version or 'v?'} (exact tag match)."
                    )

            if not encrypted and kind in _PASSAGE_TARGET_KINDS:
                target_name = d.target or ""
                if kind == "clone_passage":
                    if target_name not in index.passages:
                        if target_name in declared_passage_names:
                            diagnostics.append(
                                f"Clone Passage source '{target_name}' is provided by this "
                                "package (not in baseline); static clone emitted from the "
                                "package-added passage."
                            )
                        else:
                            diagnostics.append(
                                f"Clone Passage source '{target_name}' not found in baseline "
                                f"{index.game_version or 'v?'}; will be cloned at preload runtime."
                            )
                elif kind == "delete_block" and target_name not in index.passages:
                    # Anchor form: already diagnosed via _ANCHOR_KINDS if missing.
                    pass
                elif target_name and target_name not in index.passages:
                    if target_name in declared_passage_names:
                        pass
                    else:
                        diagnostics.append(
                            f"Version drift: target passage '{target_name}' not found in "
                            f"baseline {index.game_version or 'v?'}; manual review required."
                        )
                elif kind in ("delete_in_passage", "replace_in_passage"):
                    find = d.find or ""
                    if find and target_name in index.passages:
                        raw_body, decoded_body = _passage_bodies(index, target_name)
                        if find not in decoded_body and find not in raw_body:
                            diagnostics.append(
                                f"Version drift: anchor miss in passage '{target_name}' — "
                                f"anchor not found in baseline {index.game_version or 'v?'}."
                            )

            if (
                not encrypted
                and kind in _JS_FUNCTION_KINDS
                and kind != "add_function"
                and not locs
                and (d.target or "") not in added_function_names
            ):
                diagnostics.append(
                    f"Version drift: function '{d.target}' not found in baseline "
                    f"{index.game_version or 'v?'} JS modules; manual review required."
                )
            if (
                not encrypted
                and kind in _JS_STRUCT_KINDS
                and not locs
                and (d.target or "") not in added_function_names
            ):
                diagnostics.append(
                    f"Version drift: JS identifier '{d.target}' not found in baseline "
                    f"{index.game_version or 'v?'} JS modules."
                )
            if kind == "add_passage":
                name = d.target or str(d.passage_meta.get("name", ""))
                if not name:
                    diagnostics.append("Add Passage has no passage name; skipped at emit.")
                else:
                    if has_forbidden_twee_name_chars(name):
                        diagnostics.append(
                            "Passage name contains Twee2Passage-forbidden characters "
                            "(: \" \\ / [ ]); downgraded to preload inject_passage."
                        )
                    if name in index.passages:
                        diagnostics.append(
                            f"Add Passage overrides existing baseline passage '{name}'."
                        )
            if kind in ("add_variable", "add_storyvar") and "StoryInit" not in index.passages:
                diagnostics.append(
                    "Version drift: StoryInit passage not found in baseline; runtime "
                    "Save.onLoad.add/StoryInit fallback still emitted."
                )
            if kind not in ALL_DIRECTIVES:
                diagnostics.append(
                    f"Unknown directive kind '{kind}'; requires manual migration (T3)."
                )
            for warning in d.warnings or []:
                diagnostics.append(f"parser: {warning}")

            # Remove duplicate reasons preserving enum order.
            reasons = _dedupe_reasons(reasons)

            # Strict Route D whitelist.
            modifiers_block = kind in ("insert_before", "insert_after") and (
                _has_runtime_insert_modifier(d.modifiers)
            )
            route_d_eligible = (
                not encrypted
                and len(ordered_mods) == 1
                and not reasons
                and kind in ROUTE_D_WHITELIST
                and not modifiers_block
            )
            if route_d_eligible:
                if kind in ("replace", "legacy_replace", "insert_before", "insert_after"):
                    # Drifted/missing anchors must never poison Route D.
                    route_d_eligible = bool(locs)
                elif kind in ("replace_in_passage", "delete_in_passage"):
                    route_d_eligible = (
                        bool(locs)
                        and d.target in index.passages
                        and _passage_anchor_matched(index, d.target, d.find or "")
                    )
                elif kind in ("prepend_to_passage", "append_to_passage"):
                    route_d_eligible = d.target in index.passages
                elif kind == "clone_passage":
                    route_d_eligible = d.target in index.passages
                # add_passage: single-mod, conflict-free, no baseline anchor needed.

            route_d_selected = False
            if (
                enable_route_d
                and route_d_eligible
                and kind in PHASE12_ROUTE_D_KINDS
                and locs
            ):
                if kind == "replace_in_passage":
                    find = d.find or ""
                    route_d_selected = bool(find) and _passage_anchor_matched(
                        index, d.target, find
                    )
                else:
                    route_d_selected = True

            tier, strategy = _assign_tier_strategy(
                d,
                index,
                encrypted=encrypted,
                reasons=reasons,
                locs=locs,
                route_d_selected=route_d_selected,
            )

            results.append(
                ClassifiedDirective(
                    directive=d,
                    tier=tier,
                    strategy=strategy,
                    locations=locs,
                    route_d_eligible=route_d_eligible,
                    blacklist_reasons=reasons,
                    semantic_fixes=_semantic_fixes_for(d, reasons),
                    diagnostics=diagnostics,
                )
            )
    return results


def _dedupe_reasons(reasons: list[BlacklistReason]) -> list[BlacklistReason]:
    order = {reason: idx for idx, reason in enumerate(BlacklistReason)}
    unique = list(dict.fromkeys(reasons))
    unique.sort(key=lambda r: order.get(r, 99))
    return unique


# ---------------------------------------------------------------------------
# Migration report
# ---------------------------------------------------------------------------


def _md_cell(value: Any) -> str:
    return str(value).replace("|", "\\|").replace("\n", " ")


_BLACKLIST_DESCRIPTIONS: dict[str, str] = {
    "BL1": "Replace In All Passages (unimplemented in C#, silent 0-change exit 0)",
    "BL2": "Merge Into Object (C# omits trailing comma & dedup -> SyntaxError)",
    "BL3": "Multi-mod same-anchor Replace / same-function Hook conflict",
    "BL4": "Hook around: or default/destructured/...rest params",
    "BL5": "Dynamic guard or IfVersionAtLeast",
    "BL6": "Add StoryVar or JS structural injection (legacy save-field registry / ModI18N static JS hazard)",
    "BL7": "Touches engine script-sugarcube or head (T3 hard boundary)",
    "BL8": "Encrypted KittyEncode .mod (closed-source hard block)",
}


def _safe_basename(path_like: str) -> str:
    """Never echo host absolute paths into generated reports."""
    if not path_like:
        return "<memory>"
    return Path(path_like).name


def generate_migration_report(
    mod_name: str,
    classified: list[ClassifiedDirective],
    topo: TopoOrderResult,
    index: CanonicalIndex,
    route_d_summary: dict[str, Any] | None = None,
) -> str:
    """Render a human-readable Markdown migration/audit report."""
    tier_counts = Counter(cd.tier.value for cd in classified)
    strategy_counts = Counter(cd.strategy.value for cd in classified)
    total = len(classified)

    lines: list[str] = []
    lines.append(f"# kp2ml Migration Report — {_md_cell(mod_name)}")
    lines.append("")
    lines.append(f"- Base game version: `{index.game_version or 'unknown'}` "
                 f"(`{index.game_version_semver or 'unknown'}`)")
    lines.append(f"- Directives classified: {total}")
    lines.append(
        f"- Tiers: T1={tier_counts.get('T1', 0)}, T2={tier_counts.get('T2', 0)}, "
        f"T3={tier_counts.get('T3', 0)}, BLOCKED={tier_counts.get('BLOCKED', 0)}"
    )
    lines.append("")

    lines.append("## Summary table")
    lines.append("")
    lines.append("| Tier | Count |")
    lines.append("| --- | ---: |")
    for tier in Tier:
        lines.append(f"| {tier.value} | {tier_counts.get(tier.value, 0)} |")
    lines.append("")
    lines.append("| Route strategy | Count |")
    lines.append("| --- | ---: |")
    for strategy in RouteStrategy:
        count = strategy_counts.get(strategy.value, 0)
        if count:
            lines.append(f"| {strategy.value} | {count} |")
    lines.append("")

    # Per-directive table.
    lines.append("## Directive classification")
    lines.append("")
    lines.append("| Mod | Line | Kind | Target | Tier | Strategy | Route D eligible | Blacklists |")
    lines.append("| --- | ---: | --- | --- | --- | --- | --- | --- |")
    for cd in classified:
        d = cd.directive
        target = d.target or d.secondary_target or d.find
        if len(target) > 60:
            target = target[:57] + "..."
        bl = ", ".join(_bl_code(r) for r in cd.blacklist_reasons) or "-"
        lines.append(
            f"| {_md_cell(_safe_basename(d.mod_file))} | {d.line_no} | "
            f"{_md_cell(d.kind)} | {_md_cell(target)} | {cd.tier.value} | "
            f"{cd.strategy.value} | {'yes' if cd.route_d_eligible else 'no'} | {bl} |"
        )
    lines.append("")

    # Dependency & topological sort notes.
    lines.append("## Dependency & topological sort notes")
    lines.append("")
    ordered = getattr(topo, "ordered_mods", []) or []
    if ordered:
        lines.append("Load order (Phase 0 topological sort):")
        for idx, mod in enumerate(ordered, start=1):
            label = mod.metadata.name or mod.metadata.stem or _safe_basename(mod.metadata.file_path)
            lines.append(f"{idx}. `{_md_cell(label)}` v{_md_cell(mod.metadata.version)}")
    else:
        lines.append("No mods were provided to the topological sorter.")
    lines.append("")
    lines.append(
        f"- Inner replacements applied: {getattr(topo, 'inner_replacements_applied', 0)}"
    )
    cycle_warnings = list(getattr(topo, "cycle_warnings", []) or [])
    missing_deps = list(getattr(topo, "missing_dependencies", []) or [])
    notes = list(getattr(topo, "resolution_notes", []) or [])
    if cycle_warnings:
        lines.append("- Cycle warnings:")
        for warning in cycle_warnings:
            lines.append(f"  - {_md_cell(warning)}")
    if missing_deps:
        lines.append("- Missing dependencies:")
        for dep in missing_deps:
            lines.append(f"  - {_md_cell(dep)}")
    if notes:
        lines.append("- Resolution notes:")
        for note in notes:
            lines.append(f"  - {_md_cell(note)}")
    lines.append("")

    # Fixed KittyPatcher defects.
    lines.append("## Fixed KittyPatcher defects (semantic fixes)")
    lines.append("")
    fix_counts: Counter[str] = Counter()
    for cd in classified:
        for fix in cd.semantic_fixes:
            fix_counts[fix] += 1
    if fix_counts:
        for fix, count in fix_counts.most_common():
            lines.append(f"- ({count}×) {_md_cell(fix)}")
    else:
        lines.append("- None.")
    lines.append("")

    # Route D audit / blacklist summary.
    lines.append("## Route D audit")
    lines.append("")
    eligible = sum(1 for cd in classified if cd.route_d_eligible)
    selected = sum(1 for cd in classified if cd.strategy == RouteStrategy.ROUTE_D)
    lines.append(f"- Route D eligible directives: {eligible}")
    lines.append(f"- Delegated to Route D: {selected}")
    reason_counts: Counter[BlacklistReason] = Counter()
    for cd in classified:
        for reason in cd.blacklist_reasons:
            reason_counts[reason] += 1
    if reason_counts:
        lines.append("- Blacklist hits:")
        for reason in BlacklistReason:
            if reason_counts.get(reason):
                code = _bl_code(reason)
                desc = _BLACKLIST_DESCRIPTIONS.get(code, code)
                lines.append(f"  - {_md_cell(code)} — {_md_cell(desc)} ({reason_counts[reason]})")
    else:
        lines.append("- Blacklist hits: none")
    if route_d_summary:
        lines.append("- Route D run summary:")
        summary_view = _strip_timing_keys(route_d_summary)
        host_path_re = re.compile(
            r"(?:/home/[^\s\"'<>|`]+|/Users/[^\s\"'<>|`]+|/tmp/[^\s\"'<>|`]+|/var/[^\s\"'<>|`]+|[A-Za-z]:\\[^\s\"'<>|`]+)"
        )
        for key in sorted(summary_view):
            value = summary_view[key]
            if isinstance(value, (dict, list)):
                rendered = json.dumps(value, ensure_ascii=False, sort_keys=True)
                rendered = host_path_re.sub("<PATH>", rendered)
                lines.append(f"  - `{key}`: `{_md_cell(rendered[:400])}`")
            else:
                rendered_val = host_path_re.sub("<PATH>", str(value))
                lines.append(f"  - `{key}`: {_md_cell(rendered_val)}")
    lines.append("")

    # Version drift / unmatched anchors.
    lines.append("## Version-drift unmatched anchors")
    lines.append("")
    unmatched: list[ClassifiedDirective] = []
    for cd in classified:
        text = " ".join(cd.diagnostics)
        if re.search(r"unmatch|not found|no match|no anchor|anchor miss|drift|0 passages", text, re.I):
            unmatched.append(cd)
    if unmatched:
        for cd in unmatched:
            d = cd.directive
            lines.append(
                f"- `{d.kind}` [{_md_cell(d.target or d.secondary_target or d.find)}] "
                f"L{d.line_no} ({cd.tier.value}/{cd.strategy.value}): "
                + "; ".join(_md_cell(x) for x in cd.diagnostics)
            )
    else:
        lines.append("- None. All located anchors matched the baseline.")
    lines.append("")

    # T3 manual intervention items.
    lines.append("## T3 manual-intervention items")
    lines.append("")
    t3_items = [
        cd
        for cd in classified
        if cd.tier == Tier.T3 or cd.strategy == RouteStrategy.MANUAL_T3
    ]
    if t3_items:
        for cd in t3_items:
            d = cd.directive
            lines.append(
                f"- `{d.kind}` [{_md_cell(d.target or d.secondary_target or d.find)}] "
                f"L{d.line_no} ({_md_cell(_safe_basename(d.mod_file))}): "
                + ("; ".join(_md_cell(x) for x in cd.diagnostics) or "manual review required")
            )
    else:
        lines.append("- None.")
    lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def _bl_code(reason: BlacklistReason) -> str:
    # "BL1: ..." -> "BL1"
    return reason.value.split(":", 1)[0]
