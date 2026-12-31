# SPDX-License-Identifier: LicenseRef-MITNC-1.1
# Rights-Reserved: TDM reserved under EU 2019/790 Art. 4(3), subject to LICENSE
"""Superset .mod parser for KittyPatcher / KittyEcosystem v1 syntax.

Covers all 35 directive tokens, legacy ``~~``/``~`` blocks (including ``~~~~``
openers), all 13 guard kinds (pre-directive hoisted or inline in a body), the
``[ONCE]``/``[soft]``/``[typeof:fn]`` modifiers and the three ``Clone Passage``
syntax variants.
"""

from __future__ import annotations

import html
import re
from pathlib import Path

from .models import (
    ALL_DIRECTIVES,
    Directive,
    GuardClause,
    KittyEncodeError,
    ModMetadata,
    ParsedMod,
    unescape_html_once,
)

# ---------------------------------------------------------------------------
# KittyEncode detection
# ---------------------------------------------------------------------------

_ENCODE_MARKERS: tuple[bytes, ...] = (
    b"kitty_encode",
    b"kitty-encode",
    b"kitty_encoded",
    b"kitty-encoded",
    b"-----begin kitty",
    b"ke1:",
    b"kitty_dist_secret",
    b"kitty-dist-secret",
)


def detect_kitty_encode(raw_bytes: bytes, file_path: str = "") -> tuple[bool, str]:
    """Detect a KittyEncode-encrypted .mod without attempting decryption.

    Returns (is_encrypted, reason).
    """
    if not raw_bytes:
        return False, ""

    head = raw_bytes[:8192].lower()
    for marker in _ENCODE_MARKERS:
        if marker in head:
            return True, (
                f"KittyEncode marker {marker.decode('ascii', 'ignore')!r} "
                "found in file header"
            )

    if b"\x00" in raw_bytes:
        return True, "NUL bytes detected (binary or encrypted payload)"

    try:
        raw_bytes.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        return True, (
            f"invalid UTF-8 byte sequence at offset {exc.start} "
            "(binary or encrypted payload)"
        )

    return False, ""


# ---------------------------------------------------------------------------
# Token tables
# ---------------------------------------------------------------------------

_TOKEN_KIND: dict[str, str] = {
    "Replace:": "replace",
    "ReplaceReg [": "replace_reg",
    "Add Passage:": "add_passage",
    "Add Javascript:": "add_javascript",
    "Add CSS:": "add_css",
    "Add Events:": "add_events",
    "Add Function [": "add_function",
    "Add Variable [": "add_variable",
    "Append Array [": "append_array",
    "Append Variable to Class [": "append_variable_to_class",
    "Append Function to Class [": "append_function_to_class",
    "Replace Function [": "replace_function",
    "Replace Function Signature [": "replace_function_signature",
    "Insert Before [": "insert_before",
    "Insert After [": "insert_after",
    "Insert Into Function [": "insert_into_function",
    "Delete Block [": "delete_block",
    "Rename Passage [": "rename_passage",
    "Hook [": "hook",
    "Insert Into Array [": "insert_into_array",
    "Insert Into Object [": "insert_into_object",
    "Replace In Passage [": "replace_in_passage",
    "Delete Span [": "delete_span",
    "Prepend To Passage [": "prepend_to_passage",
    "Append To Passage [": "append_to_passage",
    "Add Tag To Passage [": "add_tag_to_passage",
    "Remove Tag From Passage [": "remove_tag_from_passage",
    "Replace In Function [": "replace_in_function",
    "Delete In Passage [": "delete_in_passage",
    "Move Passage [": "move_passage",
    "Merge Into Object [": "merge_into_object",
    "Clone Passage [": "clone_passage",
    "Wrap Passage [": "wrap_passage",
    "Replace In All Passages [": "replace_in_all_passages",
    "Add StoryVar [": "add_storyvar",
}

# Keep in sync / assert completeness at import time.
assert set(_TOKEN_KIND.values()) == set(ALL_DIRECTIVES) - {"legacy_replace"}

_DIRECTIVE_TOKENS: tuple[str, ...] = tuple(
    sorted(_TOKEN_KIND.keys(), key=len, reverse=True)
)
_COLON_TOKENS = frozenset(
    {
        "Replace:",
        "Add Passage:",
        "Add Javascript:",
        "Add CSS:",
        "Add Events:",
    }
)

_GUARD_KIND_MAP: dict[str, str] = {
    "IfExists": "if_exists",
    "IfNotExists": "if_not_exists",
    "IfRegExists": "if_reg_exists",
    "IfRegNotExists": "if_reg_not_exists",
    "IfModLoaded": "if_mod_loaded",
    "IfModNotLoaded": "if_mod_not_loaded",
    "IfPassageExists": "if_passage_exists",
    "IfPassageNotExists": "if_passage_not_exists",
    "IfPassageContains": "if_passage_contains",
    "IfPassageHasTag": "if_passage_has_tag",
    "IfFunctionExists": "if_function_exists",
    "IfFunctionNotExists": "if_function_not_exists",
    "IfVersionAtLeast": "if_version_at_least",
}

_GUARD_RE = re.compile(
    r"^(?P<kind>IfExists|IfNotExists|IfRegExists|IfRegNotExists"
    r"|IfModLoaded|IfModNotLoaded|IfPassageExists|IfPassageNotExists"
    r"|IfFunctionExists|IfFunctionNotExists|IfPassageContains|IfPassageHasTag"
    r"|IfVersionAtLeast)\s*\[(?P<value>(?:\\.|[^\]])*)\]:\s*$"
)

_METADATA_KEYS = frozenset(
    {
        "name",
        "mod_name",
        "version",
        "author",
        "description",
        "priority",
        "requires",
        "modifies",
        "target",
    }
)


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------


def _unescape_guard_value(value: str) -> str:
    out: list[str] = []
    i = 0
    while i < len(value):
        if value[i] == "\\" and i + 1 < len(value) and value[i + 1] in ("]", "\\"):
            out.append(value[i + 1])
            i += 2
            continue
        out.append(value[i])
        i += 1
    return "".join(out)


def _parse_guard_line(line: str) -> GuardClause | None:
    m = _GUARD_RE.match(line.strip())
    if not m:
        return None
    raw_kind = m.group("kind")
    value = m.group("value")
    if raw_kind in ("IfPassageContains", "IfPassageHasTag"):
        value = _unescape_guard_value(value)
    return GuardClause(kind=_GUARD_KIND_MAP[raw_kind], value=value)


def _strip_guards(text: str) -> tuple[str, list[GuardClause]]:
    """Remove guard lines from a body and return (cleaned, guards)."""
    guards: list[GuardClause] = []
    kept: list[str] = []
    for line in text.split("\n"):
        guard = _parse_guard_line(line)
        if guard is not None:
            guards.append(guard)
            continue
        kept.append(line)
    return "\n".join(kept).strip(), guards


def _split_guards_from_prefix(text: str) -> tuple[str, list[GuardClause]]:
    return _strip_guards(text)


def _parse_attrs(attr_text: str) -> dict[str, str]:
    attrs: dict[str, str] = {}
    pattern = re.compile(
        r'([A-Za-z_:][-A-Za-z0-9_:.]*)\s*=\s*(?:"([^"]*)"|\'([^\']*)\')'
    )
    for m in pattern.finditer(attr_text):
        key = m.group(1)
        val = m.group(2) if m.group(2) is not None else m.group(3)
        attrs[key] = html.unescape(val or "")
    return attrs


def _token_for_line(line: str) -> str | None:
    for tok in _DIRECTIVE_TOKENS:
        if line.startswith(tok):
            return tok
    return None


def _find_body_end(lines: list[str], start: int) -> int:
    """First line index that starts a new directive or a legacy delimiter.

    A guard block that is immediately followed (after any further guard lines
    and blank lines) by a directive header terminates the current body so the
    main loop's pre-directive hoisting can attach those guards to the NEXT
    directive.  Guards inside a ``With:`` body that are not followed by a
    directive token remain part of the current directive.
    """
    n = len(lines)
    j = start
    while j < n:
        line = lines[j]
        if line.startswith("~~"):
            break
        if _token_for_line(line):
            break
        if _parse_guard_line(line) is not None:
            k = j
            while k < n and (
                lines[k].strip() == ""
                or _parse_guard_line(lines[k]) is not None
            ):
                k += 1
            if k < n and _token_for_line(lines[k]) is not None:
                break
        j += 1
    return j


def _split_with_lines(body_lines: list[str]) -> tuple[str, str, bool]:
    for idx, line in enumerate(body_lines):
        if line.strip() == "With:":
            return (
                "\n".join(body_lines[:idx]),
                "\n".join(body_lines[idx + 1 :]),
                True,
            )
    return "\n".join(body_lines), "", False


def _consume_bracket_header(
    lines: list[str], i: int, token: str
) -> tuple[str | None, int, str]:
    """Consume a ``Token [...]:`` header possibly spanning several lines.

    Returns (rest, end_line_index, tail_on_end_line).  ``rest`` starts right
    after the token's opening bracket and includes the closing ``]`` (needed
    for external modifier forms such as ``Insert Before [a] [ONCE]:``).
    """
    n = len(lines)
    buf = lines[i]
    start_search = len(token)
    j = i
    while True:
        idx = buf.find("]:", start_search)
        if idx != -1:
            rest = buf[len(token) : idx + 1]
            tail = buf[idx + 2 :].split("\n", 1)[0].strip()
            return rest, j, tail
        j += 1
        if j >= n:
            return None, j - 1, ""
        buf += "\n" + lines[j]


def _strip_unmatched_closing(text: str) -> str:
    text = text.strip()
    while text.endswith("]") and text.count("]") > text.count("["):
        text = text[:-1].rstrip()
    return text.strip()


_MODIFIER_RE = re.compile(r"\[(ONCE|soft|typeof:[^\]]+)\]")


def _clean_bracket(
    rest: str, *, parse_modifiers: bool = False
) -> tuple[str, list[str]]:
    text = rest.strip()
    mods: list[str] = []
    if parse_modifiers:
        mods = [m.group(1) for m in _MODIFIER_RE.finditer(text)]
        text = _MODIFIER_RE.sub(" ", text)
    text = _strip_unmatched_closing(text)
    return text, mods


_STRUCT_KINDS = frozenset(
    {
        "append_array",
        "insert_into_array",
        "insert_into_object",
        "merge_into_object",
        "append_variable_to_class",
        "append_function_to_class",
    }
)

_TIMING_HOOK_RE = re.compile(r"(?m)^(before|after|around):\s*$")
_TIMING_WRAP_RE = re.compile(r"(?m)^(before|after):\s*$")
_WITH_GROUP_RE = re.compile(r"(?m)^With\{(\d+)\}:\s*$")


# ---------------------------------------------------------------------------
# Metadata header
# ---------------------------------------------------------------------------


def _split_csv(value: str) -> list[str]:
    parts: list[str] = []
    for piece in value.split(","):
        piece = piece.strip()
        if not piece:
            continue
        toks = piece.split()
        if len(toks) > 1 and all("." in t for t in toks):
            parts.extend(toks)
        else:
            parts.append(piece)
    return parts


def _parse_header_lines(
    lines: list[str],
) -> tuple[dict[str, str], dict[str, str], int]:
    meta: dict[str, str] = {}
    raw_headers: dict[str, str] = {}
    i = 0
    n = len(lines)
    in_mod = False

    def handle_content(content: str) -> None:
        m = re.match(r"^([A-Za-z_][A-Za-z0-9_ -]*)\s*:\s*(.*)$", content)
        if not m:
            return
        key = m.group(1).strip().lower().replace(" ", "_").replace("-", "_")
        val = m.group(2).strip()
        raw_headers[key] = val
        if key == "mod_name":
            key = "name"
        meta[key] = val

    while i < n:
        s = lines[i].strip()
        if s == "":
            i += 1
            continue
        if s == "[Mod]":
            in_mod = True
            i += 1
            continue
        if s == "[/Mod]":
            in_mod = False
            i += 1
            continue
        if s.startswith("#") or s.startswith("//"):
            content = s
            if content.startswith("//"):
                content = re.sub(r"^//+\s*", "", content)
            else:
                content = re.sub(r"^#+\s*", "", content)
            handle_content(content)
            i += 1
            continue
        if in_mod:
            if re.match(r"^[A-Za-z_][A-Za-z0-9_ -]*\s*:", s):
                handle_content(s)
                i += 1
                continue
            break
        # Outside [Mod]: allow bare metadata key lines (DoggyPatcher style).
        m = re.match(r"^([A-Za-z_][A-Za-z0-9_ -]*)\s*:", s)
        if m and m.group(1).strip().lower().replace(" ", "_") in _METADATA_KEYS:
            handle_content(s)
            i += 1
            continue
        break
    return meta, raw_headers, i


# ---------------------------------------------------------------------------
# Directive parsing
# ---------------------------------------------------------------------------


_TW_PASSAGEDATA_BLOCK_RE = re.compile(
    r"<tw-passagedata\b((?:[^>\"']|\"[^\"]*\"|'[^']*')*)>(.*?)</tw-passagedata>",
    re.DOTALL,
)


def _expand_add_passage_directives(base: Directive, body_text: str) -> list[Directive]:
    """Split an Add Passage block containing one or more <tw-passagedata> tags."""
    text = body_text.strip("\n")
    ltxt = text.lstrip()
    if ltxt.startswith("<tw-passagedata"):
        matches = list(_TW_PASSAGEDATA_BLOCK_RE.finditer(ltxt))
        if len(matches) >= 1:
            out: list[Directive] = []
            lead_offset = len(text) - len(ltxt)
            for idx, m in enumerate(matches):
                attrs = _parse_attrs(m.group(1))
                raw_tag = f"<tw-passagedata{m.group(1)}>"
                inner = m.group(2)
                name = attrs.get("name", "")
                raw_body = inner.strip("\n")
                line_delta = text[: lead_offset + m.start()].count("\n")
                item = base if idx == 0 else Directive(
                    kind="add_passage",
                    mod_file=base.mod_file,
                    line_no=base.line_no + 1 + line_delta,
                    raw_header=base.raw_header,
                    guards=list(base.guards),
                )
                item.target = name
                item.passage_meta = {
                    "name": name,
                    "tags": attrs.get("tags", "").split(),
                    "pid": attrs.get("pid", ""),
                    "position": attrs.get("position", ""),
                    "size": attrs.get("size", ""),
                    "raw_tag": raw_tag,
                    "decoded_body": unescape_html_once(raw_body),
                }
                item.replace = raw_body
                out.append(item)
            return out

    _parse_add_passage(base, body_text)
    return [base]


def _parse_add_passage(d: Directive, body_text: str) -> None:
    text = body_text.strip("\n")
    ltxt = text.lstrip()
    if ltxt.startswith("<tw-passagedata"):
        open_m = re.match(
            r"<tw-passagedata\b((?:[^>\"']|\"[^\"]*\"|'[^']*')*)>",
            ltxt,
            re.DOTALL,
        )
        if open_m:
            attrs = _parse_attrs(open_m.group(1))
            raw_tag = open_m.group(0)
            inner = ltxt[open_m.end() :]
            close_idx = inner.rfind("</tw-passagedata>")
            if close_idx != -1:
                inner = inner[:close_idx]
            name = attrs.get("name", "")
            d.target = name
            raw_body = inner.strip("\n")
            d.passage_meta = {
                "name": name,
                "tags": attrs.get("tags", "").split(),
                "pid": attrs.get("pid", ""),
                "position": attrs.get("position", ""),
                "size": attrs.get("size", ""),
                "raw_tag": raw_tag,
                "decoded_body": unescape_html_once(raw_body),
            }
            # Keep the authored (raw) body; emitter applies entity decoding once.
            d.replace = raw_body
            return

    body_lines = text.split("\n")
    first_idx = 0
    while first_idx < len(body_lines) and not body_lines[first_idx].strip():
        first_idx += 1
    if first_idx >= len(body_lines):
        d.warnings.append("Add Passage block is empty")
        return
    first = body_lines[first_idx].strip()
    m = re.match(r"^([^\[\]]+?)\s*(?:\[([^\]]*)\])?\s*$", first)
    if m:
        name = m.group(1).strip()
        tags = (m.group(2) or "").split()
    else:
        name = first
        tags = []
    rest = "\n".join(body_lines[first_idx + 1 :]).strip("\n")
    d.target = name
    d.passage_meta = {
        "name": name,
        "tags": tags,
        "pid": "",
        "position": "",
        "size": "",
        "raw_tag": first,
        "decoded_body": unescape_html_once(rest),
    }
    d.replace = rest


def _parse_clone(
    lines: list[str], i: int, d: Directive
) -> tuple[Directive, int]:
    n = len(lines)
    token = "Clone Passage ["
    after = lines[i][len(token) :]

    # README form: Clone Passage [Src] As [Dst]:
    m = re.match(r"^([^\]]+)\]\s+As\s+\[([^\]]+)\]:\s*$", after, re.I)
    if m:
        src, dst = m.group(1).strip(), m.group(2).strip()
        header_end_line = i
        body_start = i + 1
    else:
        buf = after
        j = i
        pos = buf.find("]:")
        while pos == -1 and j + 1 < n:
            j += 1
            buf += "\n" + lines[j]
            pos = buf.find("]:")
        if pos == -1:
            d.warnings.append("Clone Passage header missing ']:'")
            return d, i + 1
        src = buf[:pos].strip()
        tail = buf[pos + 2 :].split("\n", 1)[0].strip()
        dst = ""
        if tail:
            am = re.match(r"^As\s+\[([^\]]+)\]\s*$", tail, re.I)
            if am:
                dst = am.group(1).strip()
            elif tail.lower().startswith("as "):
                dst = tail[3:].strip().strip("[]").strip()
            else:
                dst = tail.strip("[]").strip()
        header_end_line = j
        body_start = j + 1

    body_end = _find_body_end(lines, body_start)
    body_lines = lines[body_start:body_end]
    if not dst:
        for k, ln in enumerate(body_lines):
            if not ln.strip():
                continue
            s = ln.strip()
            am = re.match(r"^As\s+\[([^\]]+)\]\s*$", s, re.I)
            if am:
                dst = am.group(1).strip()
            elif s.lower().startswith("as "):
                dst = s[3:].strip().strip("[]").strip()
            else:
                dst = s
            body_lines = body_lines[k + 1 :]
            break

    _, guards = _strip_guards("\n".join(body_lines))
    d.target = src
    d.secondary_target = dst
    d.guards.extend(guards)
    return d, body_end


def _parse_to_bracket_directive(
    lines: list[str], i: int, d: Directive, token: str
) -> tuple[Directive, int]:
    n = len(lines)
    after = lines[i][len(token) :]
    buf = after
    j = i
    m = re.search(r"\]\s*To\s*\[", buf)
    while m is None and j + 1 < n:
        j += 1
        buf += "\n" + lines[j]
        m = re.search(r"\]\s*To\s*\[", buf)
    if m is None:
        # Fallback forms:
        #   Delete Span [start]:
        #   End: end          (or "With: end", "To [end]", or a plain line)
        #   Move Passage [old]:
        #   new
        rest, header_end_line, tail = _consume_bracket_header(lines, i, token)
        if rest is None:
            d.warnings.append(f"{d.kind} header missing '] To ['")
            return d, i + 1
        first, _ = _clean_bracket(rest)
        body_end = _find_body_end(lines, header_end_line + 1)
        second = ""
        if tail and _parse_guard_line(tail) is None:
            second = tail
        guards: list[GuardClause] = []
        for ln in lines[header_end_line + 1 : body_end]:
            s = ln.strip()
            if not s:
                continue
            guard = _parse_guard_line(ln)
            if guard is not None:
                guards.append(guard)
                continue
            if not second:
                marker = re.match(
                    r"^(?:To|End|With)\s*:?\s*\[?(.+?)\]?\s*$", s, re.I
                )
                second = marker.group(1).strip() if marker else s
        d.target = first
        d.secondary_target = second
        d.find = first
        d.guards.extend(guards)
        return d, body_end

    first = buf[: m.start()].strip()
    rest = buf[m.end() :]
    pos = rest.find("]:")
    while pos == -1 and j + 1 < n:
        j += 1
        rest += "\n" + lines[j]
        pos = rest.find("]:")
    if pos == -1:
        d.warnings.append(f"{d.kind} header missing trailing ']:'")
        return d, i + 1
    second = rest[:pos].strip()
    trailing = rest[pos + 2 :].split("\n", 1)[0].strip()

    d.target = first
    d.secondary_target = second
    if d.kind == "delete_span":
        d.find = first
    elif d.kind == "move_passage":
        d.find = first

    if trailing:
        guard = _parse_guard_line(trailing)
        if guard is not None:
            d.guards.append(guard)

    body_end = _find_body_end(lines, j + 1)
    _, guards = _strip_guards("\n".join(lines[j + 1 : body_end]))
    d.guards.extend(guards)
    return d, body_end


def _parse_timing_sub_sections(
    d: Directive, body_text: str, timing_re: re.Pattern[str], default_timing: str
) -> None:
    tokens = list(timing_re.finditer(body_text))
    guards: list[GuardClause] = []
    if not tokens:
        cleaned, gs = _strip_guards(body_text)
        guards.extend(gs)
        if cleaned:
            d.sub_sections[default_timing] = cleaned
        d.warnings.append(
            f"{d.kind} block has no timing header; defaulted to {default_timing}"
        )
        d.guards.extend(guards)
        return

    _, preamble_guards = _strip_guards(body_text[: tokens[0].start()])
    guards.extend(preamble_guards)
    for idx, tok in enumerate(tokens):
        start = tok.end()
        end = tokens[idx + 1].start() if idx + 1 < len(tokens) else len(body_text)
        cleaned, gs = _strip_guards(body_text[start:end])
        guards.extend(gs)
        d.sub_sections[tok.group(1)] = cleaned
    d.guards.extend(guards)


def _parse_directive(
    lines: list[str], i: int, token: str, file_path: str
) -> tuple[Directive, int]:
    kind = _TOKEN_KIND[token]
    d = Directive(
        kind=kind,
        mod_file=file_path,
        line_no=i + 1,
        raw_header=lines[i].strip(),
    )

    # ---- Colon-headed directives -------------------------------------
    if token in _COLON_TOKENS:
        body_start = i + 1
        body_end = _find_body_end(lines, body_start)
        body_text = "\n".join(lines[body_start:body_end])

        if kind == "replace":
            old, new, found = _split_with_lines(lines[body_start:body_end])
            if not found:
                d.warnings.append("Replace block is missing a 'With:' line")
                d.find = old.strip()
                d.replace = ""
            else:
                cleaned, guards = _strip_guards(new)
                d.find = old.strip()
                d.replace = cleaned
                d.guards.extend(guards)
        elif kind == "add_passage":
            cleaned, guards = _strip_guards(body_text)
            d.guards.extend(guards)
            expanded = _expand_add_passage_directives(d, cleaned)
            if len(expanded) > 1:
                d._extra_directives = expanded[1:]  # type: ignore[attr-defined]
            return expanded[0], body_end
        elif kind in ("add_javascript", "add_css"):
            cleaned, guards = _strip_guards(body_text)
            d.replace = cleaned
            d.guards.extend(guards)
        elif kind == "add_events":
            cleaned, guards = _strip_guards(body_text)
            d.target = "setup.Events.db"
            d.replace = cleaned
            d.guards.extend(guards)
        return d, body_end

    # ---- Special bracket headers -------------------------------------
    if kind == "clone_passage":
        return _parse_clone(lines, i, d)
    if kind in ("delete_span", "move_passage"):
        return _parse_to_bracket_directive(lines, i, d, token)

    # ---- Generic bracket header --------------------------------------
    rest, header_end_line, tail = _consume_bracket_header(lines, i, token)
    if rest is None:
        d.warnings.append(f"Unterminated directive header for {token!r}")
        return d, i + 1

    body_start = header_end_line + 1
    body_end = _find_body_end(lines, body_start)
    body_lines = lines[body_start:body_end]
    body_text = "\n".join(body_lines)

    # Insert Before / Insert After (with modifiers)
    if kind in ("insert_before", "insert_after"):
        anchor, mods = _clean_bracket(rest, parse_modifiers=True)
        d.target = anchor
        d.find = anchor
        d.modifiers = mods
        old, new, found = _split_with_lines(body_lines)
        if not found:
            d.warnings.append(
                f"{kind} block for {anchor!r} is missing a 'With:' line"
            )
            new = body_text
        cleaned, guards = _strip_guards(new)
        d.replace = cleaned
        d.guards.extend(guards)
        return d, body_end

    content, _ = _clean_bracket(rest, parse_modifiers=False)

    # ReplaceReg [pattern]: + With{N}:
    if kind == "replace_reg":
        d.target = content
        d.find = content
        guards: list[GuardClause] = []
        tokens = list(_WITH_GROUP_RE.finditer(body_text))
        if tokens:
            _, pg = _strip_guards(body_text[: tokens[0].start()])
            guards.extend(pg)
            for idx, tok in enumerate(tokens):
                start = tok.end()
                end = (
                    tokens[idx + 1].start()
                    if idx + 1 < len(tokens)
                    else len(body_text)
                )
                cleaned, gs = _strip_guards(body_text[start:end])
                guards.extend(gs)
                d.with_groups.append((int(tok.group(1)), cleaned))
        else:
            cleaned, gs = _strip_guards(body_text)
            guards.extend(gs)
            d.replace = cleaned
            d.warnings.append("ReplaceReg block has no With{N}: groups")
        d.guards.extend(guards)
        return d, body_end

    # Structural JS directives (optional "In Function [scope]")
    if kind in _STRUCT_KINDS:
        scope_m = re.match(r"^(.*?)\s+In Function\s*\[(.+?)\]\s*$", content)
        if scope_m:
            d.target = scope_m.group(1).strip()
            d.secondary_target = scope_m.group(2).strip()
        else:
            d.target = content
        cleaned, guards = _strip_guards(body_text)
        d.replace = cleaned
        d.guards.extend(guards)
        return d, body_end

    if kind in ("replace_function", "add_function"):
        d.target = content
        cleaned, guards = _strip_guards(body_text)
        d.replace = cleaned
        d.guards.extend(guards)
        return d, body_end

    if kind == "replace_function_signature":
        d.target = content
        guards: list[GuardClause] = []
        if tail:
            guard = _parse_guard_line(tail)
            if guard is not None:
                guards.append(guard)
        cleaned, gs = _strip_guards(body_text)
        guards.extend(gs)
        d.replace = cleaned.strip() if cleaned else tail
        d.guards.extend(guards)
        return d, body_end

    if kind in (
        "insert_into_function",
        "replace_in_function",
        "replace_in_all_passages",
        "replace_in_passage",
        "prepend_to_passage",
        "append_to_passage",
    ):
        d.target = content
        old, new, found = _split_with_lines(body_lines)
        guards: list[GuardClause] = []
        if kind in ("prepend_to_passage", "append_to_passage"):
            payload = new if found else body_text
            cleaned, gs = _strip_guards(payload)
            guards.extend(gs)
            d.replace = cleaned
            if not found:
                d.warnings.append(
                    f"{kind} block for {content!r} is missing a 'With:' line"
                )
        else:
            if found:
                anchor_clean, ag = _strip_guards(old)
                payload_clean, pg = _strip_guards(new)
                guards.extend(ag)
                guards.extend(pg)
                d.find = anchor_clean
                d.replace = payload_clean
            else:
                d.warnings.append(
                    f"{kind} block for {content!r} is missing a 'With:' line"
                )
                anchor_clean, ag = _strip_guards(body_text)
                guards.extend(ag)
                d.find = anchor_clean
        d.guards.extend(guards)
        return d, body_end

    if kind == "delete_in_passage":
        d.target = content
        cleaned, guards = _strip_guards(body_text)
        d.find = cleaned
        d.guards.extend(guards)
        return d, body_end

    if kind == "delete_block":
        d.target = content
        d.find = content
        guards: list[GuardClause] = []
        if tail:
            guard = _parse_guard_line(tail)
            if guard is not None:
                guards.append(guard)
        _, gs = _strip_guards(body_text)
        guards.extend(gs)
        d.guards.extend(guards)
        return d, body_end

    if kind == "rename_passage":
        d.target = content
        guards: list[GuardClause] = []
        if tail:
            guard = _parse_guard_line(tail)
            if guard is not None:
                guards.append(guard)
        cleaned, gs = _strip_guards(body_text)
        guards.extend(gs)
        new_name = ""
        if tail and _parse_guard_line(tail) is None:
            new_name = tail
        else:
            for ln in cleaned.split("\n"):
                if ln.strip():
                    new_name = ln.strip()
                    break
        d.secondary_target = new_name
        d.guards.extend(guards)
        return d, body_end

    if kind in ("add_variable", "add_storyvar"):
        d.target = content
        guards: list[GuardClause] = []
        if tail:
            guard = _parse_guard_line(tail)
            if guard is not None:
                guards.append(guard)
        cleaned, gs = _strip_guards(body_text)
        guards.extend(gs)
        value = tail if (tail and _parse_guard_line(tail) is None) else ""
        if not value:
            for ln in cleaned.split("\n"):
                if ln.strip():
                    value = ln.strip()
                    break
        d.replace = value
        d.guards.extend(guards)
        return d, body_end

    if kind in ("add_tag_to_passage", "remove_tag_from_passage"):
        d.target = content
        guards: list[GuardClause] = []
        if tail:
            guard = _parse_guard_line(tail)
            if guard is not None:
                guards.append(guard)
        cleaned, gs = _strip_guards(body_text)
        guards.extend(gs)
        tag_text = tail if (tail and _parse_guard_line(tail) is None) else ""
        if not tag_text:
            for ln in cleaned.split("\n"):
                if ln.strip():
                    tag_text = ln.strip()
                    break
        d.find = tag_text
        d.guards.extend(guards)
        return d, body_end

    if kind == "hook":
        d.target = content
        _parse_timing_sub_sections(d, body_text, _TIMING_HOOK_RE, "around")
        return d, body_end

    if kind == "wrap_passage":
        d.target = content
        _parse_timing_sub_sections(d, body_text, _TIMING_WRAP_RE, "after")
        return d, body_end

    # Fallback (should not be reachable for the 35 known tokens)
    d.target = content
    cleaned, guards = _strip_guards(body_text)
    d.replace = cleaned
    d.guards.extend(guards)
    return d, body_end


# ---------------------------------------------------------------------------
# Legacy ~~ / ~ parsing
# ---------------------------------------------------------------------------


def _split_legacy_pair(lines_slice: list[str]) -> tuple[str, str] | None:
    sep_idx: int | None = None
    for k, ln in enumerate(lines_slice):
        if ln.strip() == "~":
            sep_idx = k
            break
    if sep_idx is not None:
        old = "\n".join(lines_slice[:sep_idx]).strip()
        new = "\n".join(lines_slice[sep_idx + 1 :]).strip()
        return old, new

    # Fallback: split at the first raw '~', neutralising tildes inside
    # /* ... */ comments first (KittyPatcher v0.7.1 behaviour).
    text = "\n".join(lines_slice)
    placeholder = "\x00TILDE\x00"
    text = re.sub(
        r"/\*.*?\*/",
        lambda m: m.group(0).replace("~", placeholder),
        text,
        flags=re.DOTALL,
    )
    if "~" not in text:
        return None
    old, new = text.split("~", 1)
    old = old.replace(placeholder, "~").strip()
    new = new.replace(placeholder, "~").strip()
    return old, new


def _parse_legacy_block(
    lines_slice: list[str], start_line_no: int, file_path: str
) -> Directive | None:
    pair = _split_legacy_pair(lines_slice)
    if pair is None:
        return None
    old, new = pair
    if not old:
        return None
    return Directive(
        kind="legacy_replace",
        mod_file=file_path,
        line_no=start_line_no,
        target="",
        find=old,
        replace=new,
        raw_header="~~",
    )


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


def parse_mod_file(mod_path: str | Path) -> ParsedMod:
    path = Path(mod_path)
    raw_bytes = path.read_bytes()
    encrypted, reason = detect_kitty_encode(raw_bytes, str(path))
    if encrypted:
        raise KittyEncodeError(str(path), reason)

    text = raw_bytes.decode("utf-8-sig", errors="replace")
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    return parse_mod_text(text, str(path))


def parse_mod_text(text: str, file_path: str = "<memory>") -> ParsedMod:
    if text.startswith("\ufeff"):
        text = text[1:]
    text = text.replace("\r\n", "\n").replace("\r", "\n")

    encrypted, reason = detect_kitty_encode(text.encode("utf-8"), file_path)
    if encrypted:
        raise KittyEncodeError(file_path, reason)

    lines = text.split("\n")
    meta, raw_headers, header_end = _parse_header_lines(lines)

    path = Path(file_path)
    stem = path.stem if path.name else file_path
    file_name = path.name if path.name else file_path

    warnings: list[str] = []

    priority = 1000
    prio_raw = meta.get("priority")
    if prio_raw is not None:
        try:
            priority = int(prio_raw)
        except ValueError:
            warnings.append(
                f"Malformed Priority value {prio_raw!r}; defaulting to 1000"
            )

    hard_requires: list[str] = []
    optional_requires: list[str] = []
    for raw_dep in _split_csv(meta.get("requires", "")):
        dep = raw_dep.strip()
        if dep.startswith("?"):
            dep = dep[1:].strip()
            if dep:
                optional_requires.append(dep)
        elif dep:
            hard_requires.append(dep)

    modifies = _split_csv(meta.get("modifies", ""))

    metadata = ModMetadata(
        file_path=file_path,
        file_name=file_name,
        stem=stem,
        name=meta.get("name") or meta.get("mod_name") or stem,
        version=meta.get("version", "1.0.0"),
        author=meta.get("author", ""),
        description=meta.get("description", ""),
        priority=priority,
        requires=hard_requires,
        optional_requires=optional_requires,
        modifies=modifies,
        raw_headers=raw_headers,
    )

    parsed = ParsedMod(metadata=metadata, parse_warnings=warnings)

    n = len(lines)
    i = header_end
    while i < n:
        line = lines[i]
        if line.strip() == "":
            i += 1
            continue

        # Look ahead for pre-directive hoisted guards.
        hoisted: list[GuardClause] = []
        k = i
        while k < n:
            guard = _parse_guard_line(lines[k])
            if guard is not None:
                hoisted.append(guard)
                k += 1
                continue
            if lines[k].strip() == "" and hoisted:
                k += 1
                continue
            break
        if hoisted and k < n and _token_for_line(lines[k]):
            tok = _token_for_line(lines[k])
            d, next_i = _parse_directive(lines, k, tok, file_path)
            extras = getattr(d, "_extra_directives", None)
            if extras:
                delattr(d, "_extra_directives")
            all_ds = [d, *(extras or [])]
            for item in all_ds:
                item.guards = list(hoisted) + item.guards
                parsed.directives.append(item)
                parsed.parse_warnings.extend(
                    f"line {item.line_no}: {w}" for w in item.warnings
                )
            i = next_i
            continue

        tok = _token_for_line(line)
        if tok is not None:
            d, next_i = _parse_directive(lines, i, tok, file_path)
            extras = getattr(d, "_extra_directives", None)
            if extras:
                delattr(d, "_extra_directives")
            for item in [d, *(extras or [])]:
                parsed.directives.append(item)
                parsed.parse_warnings.extend(
                    f"line {item.line_no}: {w}" for w in item.warnings
                )
            i = next_i
            continue

        # ---- Legacy block: collect until next '~~' delimiter or directive
        j = i
        while j < n:
            s = lines[j]
            if s.startswith("~~"):
                break
            if j > i and _token_for_line(s) is not None:
                break
            j += 1
        legacy = _parse_legacy_block(lines[i:j], i + 1, file_path)
        if legacy is not None:
            parsed.directives.append(legacy)
        elif lines[i].strip() == "~":
            # Stray separator; skip silently.
            pass
        elif not any("~" in ln for ln in lines[i:j]):
            # Section-label chunk between two ~~ delimiters (e.g. "Core",
            # "Heat&Cold" in Bits_Fun); contains no replacement separator.
            pass
        else:
            # Unrecognised preamble content outside any directive.
            first_nonblank = next((ln for ln in lines[i:j] if ln.strip()), "")
            if first_nonblank and not first_nonblank.startswith("//"):
                parsed.parse_warnings.append(
                    f"line {i + 1}: skipped unrecognised content outside directives"
                )
        i = j
        while i < n and lines[i].startswith("~~"):
            i += 1

    return parsed
