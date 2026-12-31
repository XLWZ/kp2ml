# SPDX-License-Identifier: LicenseRef-MITNC-1.1
# Rights-Reserved: TDM reserved under EU 2019/790 Art. 4(3), subject to LICENSE
"""Route D: controlled KittyEcosystem v1 (C#) local-diff coprocessor.

Only a strict AST whitelist (single-mod, no dynamic guards, no blacklist hit)
may be handed to the native Linux ``KittyPatcher`` binary.  Every run is
wrapped in the five mandatory sanitization rules:

1. Clean baseline HTML in an isolated temp dir; fresh ``mods/`` folder.
2. ``stdin=subprocess.DEVNULL`` + ``timeout``.
3. Never trust exit code 0: check stdout ``Failed:`` count AND
   ``FailsPatchLog.txt``.
4. Strip 3-byte UTF-8 BOM, normalize CRLF -> LF, scrub host absolute paths.
5. Byte-range audit: prefix before ``<tw-storydata`` and suffix from
   ``<script id="script-sugarcube"`` to EOF must be 100% identical.

C# tail-appended ``Add Javascript`` / ``Add CSS`` blocks on
``worldgen.js`` / ``style.css`` are stripped into ``extracted_*_tails`` and
never emitted as static patches on vanilla modules.
"""

from __future__ import annotations

import html as _html
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import zipfile
from pathlib import Path
from typing import Any

from .models import (
    ALL_GUARD_KINDS,
    DEFAULT_COT_HTML,
    DEFAULT_ECOSYSTEM_LINUX_ZIP,
    DYNAMIC_GUARD_KINDS,
    CanonicalIndex,
    ClassifiedDirective,
    Directive,
    RouteDResult,
    RouteStrategy,
)

__all__ = [
    "is_route_d_available",
    "sanitize_text_privacy",
    "run_route_d_diff",
    "ROUTE_D_BINARY_MEMBER",
]

ROUTE_D_BINARY_MEMBER = "KittyEcosystem_Linux.v1/KittyPatcher"
ROUTE_D_LIB_MEMBERS = (
    "KittyEcosystem_Linux.v1/libHarfBuzzSharp.so",
    "KittyEcosystem_Linux.v1/libSkiaSharp.so",
)

# Directives that may be emitted from a whitelisted ClassifiedDirective.
_ROUTE_D_SUPPORTED_KINDS = frozenset(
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

_STATIC_GUARD_NAMES = {
    "if_exists": "IfExists",
    "if_not_exists": "IfNotExists",
    "if_reg_exists": "IfRegExists",
    "if_reg_not_exists": "IfRegNotExists",
}

# ---------------------------------------------------------------------------
# Availability + privacy sanitization
# ---------------------------------------------------------------------------


def is_route_d_available(ecosystem_zip: str | Path = DEFAULT_ECOSYSTEM_LINUX_ZIP) -> bool:
    """Return True if the Linux KittyEcosystem zip with KittyPatcher + libs exists."""
    if not sys.platform.startswith("linux"):
        return False
    p = Path(ecosystem_zip)
    if not p.is_file():
        return False
    try:
        with zipfile.ZipFile(p) as zf:
            names = set(zf.namelist())
    except (OSError, zipfile.BadZipFile):
        return False
    return ROUTE_D_BINARY_MEMBER in names and all(m in names for m in ROUTE_D_LIB_MEMBERS)


# Unix/macOS absolute host paths (not URL path segments, not relative segments).
_UNIX_HOST_PATH_RE = re.compile(
    r"(?<![\w:.-])/(?:home|Users|tmp|private|var|opt|root|mnt|media|Volumes|srv|run|usr|etc|workspace|Applications|Library)/"
    r"[^\s\"'`<>|;(){}\[\],:]*"
)
_WIN_HOST_PATH_RE = re.compile(r"(?<![\w])[A-Za-z]:[\\/][^\s\"'<>|?*:;,(){}\[\]]*")
_BOM_CHAR = "\ufeff"


def sanitize_text_privacy(text: str, extra_paths: list[str] | None = None) -> tuple[str, int]:
    """Strip BOM/CRLF and scrub host absolute paths.

    Returns ``(cleaned, scrub_count)`` where ``scrub_count`` counts removed BOM
    characters plus path scrubs (both explicit ``extra_paths`` and generic
    Linux/macOS/Windows absolute-path patterns).  Paths are replaced with
    ``<PATH>``.
    """
    if text is None:
        return "", 0
    text = str(text)
    count = 0

    if _BOM_CHAR in text:
        count += text.count(_BOM_CHAR)
        text = text.replace(_BOM_CHAR, "")

    text = text.replace("\r\n", "\n").replace("\r", "\n")

    if extra_paths:
        variants: list[str] = []
        for raw in extra_paths:
            if raw is None:
                continue
            s = str(raw)
            if not s:
                continue
            for v in (s, os.path.normpath(s), os.path.realpath(s), s.replace("\\", "/")):
                if v and v not in variants:
                    variants.append(v)
        variants.sort(key=len, reverse=True)
        for v in variants:
            if v in text:
                count += text.count(v)
                text = text.replace(v, "<PATH>")

    text, n1 = _UNIX_HOST_PATH_RE.subn("<PATH>", text)
    text, n2 = _WIN_HOST_PATH_RE.subn("<PATH>", text)
    count += n1 + n2
    return text, count


# ---------------------------------------------------------------------------
# HTML parsing helpers (baseline + patched)
# ---------------------------------------------------------------------------

_JS_OPEN_RE = re.compile(r"<script\b[^>]*\bid=[\"']twine-user-script[\"'][^>]*>", re.I)
_JS_CLOSE = "</script>"
_CSS_OPEN_RE = re.compile(r"<style\b[^>]*\bid=[\"']twine-user-stylesheet[\"'][^>]*>", re.I)
_CSS_CLOSE = "</style>"
_JS_MARKER_RE = re.compile(r'/\* twine-user-script #(\d+): "([^"]+)" \*/')
_CSS_MARKER_RE = re.compile(r'/\* twine-user-stylesheet #(\d+): "([^"]+)" \*/')
_PASSAGE_RE = re.compile(
    r"""<tw-passagedata\b((?:[^>"']|"[^"]*"|'[^']*')*)>(.*?)</tw-passagedata>""", re.S
)
_ATTR_RE = re.compile(r"""([A-Za-z_][\w:.-]*)\s*=\s*(?:"([^"]*)"|'([^']*)')""")


def _parse_attrs(attr_text: str) -> dict[str, str]:
    attrs: dict[str, str] = {}
    for m in _ATTR_RE.finditer(attr_text or ""):
        val = m.group(2) if m.group(2) is not None else m.group(3)
        attrs[m.group(1)] = _html.unescape(val or "")
    return attrs


def _parse_modules(html_text: str, kind: str) -> tuple[dict[str, dict[str, Any]], list[str]]:
    """Parse JS or CSS modules from the user-script / user-stylesheet block."""
    if kind == "js":
        open_re, close_tag, marker_re = _JS_OPEN_RE, _JS_CLOSE, _JS_MARKER_RE
    else:
        open_re, close_tag, marker_re = _CSS_OPEN_RE, _CSS_CLOSE, _CSS_MARKER_RE
    m = open_re.search(html_text)
    if not m:
        return {}, []
    start = m.end()
    end = html_text.find(close_tag, start)
    if end < 0:
        return {}, []
    block = html_text[start:end]
    matches = list(marker_re.finditer(block))
    modules: dict[str, dict[str, Any]] = {}
    order: list[str] = []
    for i, mm in enumerate(matches):
        content_end = matches[i + 1].start() if i + 1 < len(matches) else len(block)
        name = mm.group(2)
        modules[name] = {"id": int(mm.group(1)), "content": block[mm.end() : content_end]}
        order.append(name)
    return modules, order


def _parse_passages(html_text: str) -> tuple[dict[str, dict[str, Any]], list[str]]:
    """Parse <tw-passagedata> elements, decoding content exactly once."""
    out: dict[str, dict[str, Any]] = {}
    order: list[str] = []
    for m in _PASSAGE_RE.finditer(html_text):
        attrs = _parse_attrs(m.group(1))
        name = attrs.get("name", "")
        if not name:
            continue
        raw = m.group(2)
        out[name] = {
            "name": name,
            "pid": attrs.get("pid", ""),
            "tags": attrs.get("tags", "").split(),
            "position": attrs.get("position", ""),
            "size": attrs.get("size", ""),
            "raw": raw,
            "content": _html.unescape(raw),
        }
        order.append(name)
    return out, order


def _minimal_unique_hunk(baseline: str, patched: str) -> dict[str, str] | None:
    """Compute a minimal unique exact ``{from, to}`` hunk with safe context.

    The ``from`` snippet is trimmed to the first/last difference, then grown
    until it is unique in *baseline*.  It is further expanded to at least 24
    characters whenever surrounding text exists (so Route D never emits fragile
    hunks like ``"l>>"``), and snapped to enclosing line bounds when that fits
    within 80 characters.
    """
    if baseline == patched:
        return None
    max_common = min(len(baseline), len(patched))
    p = 0
    while p < max_common and baseline[p] == patched[p]:
        p += 1
    s = 0
    rem = max_common - p
    while s < rem and baseline[len(baseline) - 1 - s] == patched[len(patched) - 1 - s]:
        s += 1
    left, right = p, s
    step = 1
    frm = ""
    while True:
        frm = baseline[left : len(baseline) - right] if right else baseline[left:]
        if frm and baseline.count(frm) == 1:
            break
        if left == 0 and right == 0:
            break
        if left > 0:
            left = max(0, left - step)
        if right > 0:
            right = max(0, right - step)
        step *= 2
    if not frm:
        return None

    # Grow to at least 24 chars of context whenever available.
    step = 1
    while (len(baseline) - left - right) < 24 and (left > 0 or right > 0):
        if left > 0:
            left = max(0, left - step)
        if right > 0:
            right = max(0, right - step)
        step *= 2

    # Snap to enclosing line bounds when the line fits inside the 80-char cap.
    line_start = baseline.rfind("\n", 0, left) + 1
    win_end = len(baseline) - right
    line_end = baseline.find("\n", win_end)
    if line_end < 0:
        line_end = len(baseline)
    line_len = line_end - line_start
    cur_len = len(baseline) - left - right
    if (
        line_len <= 80
        and (line_len >= 24 or cur_len < 24)
        and (line_start < left or line_end > win_end)
    ):
        left = line_start
        right = len(baseline) - line_end

    frm = baseline[left : len(baseline) - right] if right else baseline[left:]
    to = patched[left : len(patched) - right] if right else patched[left:]
    if not frm:
        return None
    return {"from": frm, "to": to}


# Backwards-compatible private alias used by earlier tests/tools.
_compute_unique_hunk = _minimal_unique_hunk

# ---------------------------------------------------------------------------
# Directive -> .mod block generation (C# syntax)
# ---------------------------------------------------------------------------


def _pick_str(d: Directive, *names: str) -> str:
    sub = getattr(d, "sub_sections", None) or {}
    for n in names:
        v = getattr(d, n, None)
        if v not in (None, ""):
            return str(v)
        if isinstance(sub, dict) and sub.get(n) not in (None, ""):
            return str(sub[n])
    return ""


def _escape_mod_guard_value(kind: str, value: str) -> str:
    """Adapt Python-style guard values (raw Twine) to C# literal HTML matching."""
    v = value or ""
    if kind not in ("if_exists", "if_not_exists"):
        # Regex guards are applied verbatim against the escaped HTML in both
        # implementations; dynamic guards never reach here.
        return v
    if "&lt;" in v or "&gt;" in v or "&amp;" in v or "&#" in v:
        return v
    if "&" in v or "<" in v or ">" in v:
        v = v.replace("&", "&amp;")
        v = v.replace("<<", "&lt;&lt;").replace(">>", "&gt;&gt;")
        v = v.replace("<", "&lt;").replace(">", "&gt;")
    return v


def _static_guard_lines(d: Directive) -> tuple[list[str], str | None]:
    lines: list[str] = []
    for g in getattr(d, "guards", None) or []:
        kind = str(getattr(g, "kind", "") or "")
        value = str(getattr(g, "value", "") or "")
        if kind in DYNAMIC_GUARD_KINDS or kind not in ALL_GUARD_KINDS:
            return [], f"dynamic/unsupported guard '{kind}' cannot be frozen offline"
        if kind in _STATIC_GUARD_NAMES:
            lines.append(f"{_STATIC_GUARD_NAMES[kind]} [{_escape_mod_guard_value(kind, value)}]:")
        else:
            # e.g. if_function_exists on a non-dynamic path still cannot be
            # verified against the clean baseline HTML reliably -> reject.
            return [], f"non-static guard '{kind}' cannot be delegated to Route D"
    return lines, None


def _attr_escape(value: str) -> str:
    return (
        value.replace("&", "&amp;")
        .replace('"', "&quot;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
    )


def _safe_mod_name(mod_file: object) -> str:
    raw = str(mod_file or "").strip()
    if not raw:
        return "?"
    return Path(raw.replace("\\", "/")).name or "?"


def _sanitize_nested(val: Any, extra_paths: list[str] | None = None) -> Any:
    if isinstance(val, str):
        cleaned, _ = sanitize_text_privacy(val, extra_paths=extra_paths)
        return cleaned
    if isinstance(val, list):
        return [_sanitize_nested(v, extra_paths) for v in val]
    if isinstance(val, dict):
        return {k: _sanitize_nested(v, extra_paths) for k, v in val.items()}
    return val


def _directive_to_mod_block(cd: ClassifiedDirective) -> tuple[str | None, str | None]:
    """Render one whitelisted ClassifiedDirective as a C#-compatible .mod block."""
    d = getattr(cd, "directive", None)
    if d is None:
        return None, "ClassifiedDirective has no directive"
    kind = str(getattr(d, "kind", "") or "")
    label = f"{_safe_mod_name(getattr(d, 'mod_file', '?'))}:{getattr(d, 'line_no', 0)} {kind}"

    if kind not in _ROUTE_D_SUPPORTED_KINDS:
        return None, f"{label}: unsupported Route D directive kind"

    guard_lines, gerr = _static_guard_lines(d)
    if gerr:
        return None, f"{label}: {gerr}"

    def with_guards(prefix: str, body: str) -> str:
        if not guard_lines:
            return prefix + body
        return prefix + "\n".join(guard_lines) + "\n" + body

    if kind in ("replace", "legacy_replace"):
        find = _pick_str(d, "find")
        repl = _pick_str(d, "replace")
        if not find:
            find = _pick_str(d, "target")
            if find and not repl and d.secondary_target:
                repl = str(d.secondary_target)
        if not find:
            return None, f"{label}: missing Replace anchor"
        if guard_lines:
            return "Replace:\n" + find + "\nWith:\n" + "\n".join(guard_lines) + "\n" + repl, None
        return "Replace:\n" + find + "\nWith:\n" + repl, None

    if kind == "replace_in_passage":
        passage = _pick_str(d, "target")
        find = _pick_str(d, "find")
        repl = _pick_str(d, "replace")
        if not passage or not find:
            return None, f"{label}: missing passage name or anchor"
        block = f"Replace In Passage [{passage}]:\n{find}\nWith:\n"
        if guard_lines:
            block += "\n".join(guard_lines) + "\n"
        block += repl
        return block, None

    if kind == "delete_in_passage":
        passage = _pick_str(d, "target")
        find = _pick_str(d, "find")
        if not passage or not find:
            return None, f"{label}: missing passage name or anchor"
        return with_guards(f"Delete In Passage [{passage}]:\n", find), None

    if kind in ("prepend_to_passage", "append_to_passage"):
        passage = _pick_str(d, "target")
        text = _pick_str(d, "replace", "find")
        if not passage:
            return None, f"{label}: missing passage name"
        header = ("Prepend To Passage" if kind == "prepend_to_passage" else "Append To Passage") + f" [{passage}]:\n"
        block = header + "With:\n"
        if guard_lines:
            block += "\n".join(guard_lines) + "\n"
        block += text
        return block, None

    if kind in ("insert_before", "insert_after"):
        mods = [str(m) for m in (getattr(d, "modifiers", None) or [])]
        if any(("ONCE" in m or "soft" in m or "typeof" in m) for m in mods):
            return None, f"{label}: cross-mod Insert modifiers cannot be delegated to Route D"
        target = _pick_str(d, "target")
        body = _pick_str(d, "replace", "find")
        if not target:
            return None, f"{label}: missing Insert target"
        header = ("Insert Before" if kind == "insert_before" else "Insert After") + f" [{target}]:\nWith:\n"
        if guard_lines:
            header += "\n".join(guard_lines) + "\n"
        return header + body, None

    if kind == "add_passage":
        pm = getattr(d, "passage_meta", None) or {}
        name = str(pm.get("name") or _pick_str(d, "target") or "")
        if not name:
            return None, f"{label}: missing Add Passage name"
        tags = pm.get("tags", "")
        if isinstance(tags, (list, tuple, set)):
            tags = " ".join(str(t) for t in tags)
        tags = str(tags or "")
        position = str(pm.get("position") or "100,100")
        size = str(pm.get("size") or "100,100")
        content = ""
        for key in ("content", "body", "raw_body", "raw", "text"):
            val = pm.get(key)
            if val not in (None, ""):
                content = str(val)
                break
        if not content:
            content = _pick_str(d, "replace", "find")
        # Normalize any outer <e>...</e> source wrapper and always emit one so
        # the C# patcher HTML-escapes canonical Twine source into the passage
        # container (probe-verified: <e> body gets &lt;/&gt;/&amp; escaped).
        body = content.strip()
        if body.startswith("<e>") and body.endswith("</e>"):
            body = body[3:-4].strip("\r\n")
        block = (
            "Add Passage:\n"
            + (("\n".join(guard_lines) + "\n") if guard_lines else "")
            + f'<tw-passagedata pid="auto" name="{_attr_escape(name)}" tags="{_attr_escape(tags)}" '
            + f'position="{_attr_escape(position)}" size="{_attr_escape(size)}">\n'
            + "<e>\n"
            + body
            + "\n</e>\n</tw-passagedata>"
        )
        return block, None

    if kind == "clone_passage":
        pm = getattr(d, "passage_meta", None) or {}
        src = str(pm.get("src") or pm.get("old_name") or _pick_str(d, "target", "find") or "")
        dst = str(pm.get("dst") or pm.get("new_name") or _pick_str(d, "secondary_target", "replace") or "")
        if not src or not dst:
            return None, f"{label}: missing Clone Passage src/dst"
        header = f"Clone Passage [{src}]: {dst}"
        if guard_lines:
            header += "\n" + "\n".join(guard_lines)
        return header, None

    return None, f"{label}: unsupported Route D directive kind"


# ---------------------------------------------------------------------------
# Main Route D entry point
# ---------------------------------------------------------------------------


def _locate_fails_logs(root: Path) -> list[Path]:
    candidates: list[Path] = []
    for p in (
        root / "mods" / "logs" / "FailsPatchLog.txt",
        root / "logs" / "FailsPatchLog.txt",
        root / "mods" / "FailsPatchLog.txt",
        root / "FailsPatchLog.txt",
    ):
        if p.is_file():
            candidates.append(p)
    if not candidates:
        try:
            candidates = [p for p in root.rglob("FailsPatchLog.txt") if p.is_file()]
        except OSError:
            candidates = []
    return candidates


def _extract_tail_suffix(before_content: str, after_content: str) -> str | None:
    """Return appended tail suffix if *after* is *before* + suffix."""
    if after_content == before_content:
        return None
    if after_content.startswith(before_content):
        return after_content[len(before_content) :]
    return None


def run_route_d_diff(
    classified: list[ClassifiedDirective],
    index: CanonicalIndex,
    *,
    ecosystem_zip: str | Path = DEFAULT_ECOSYSTEM_LINUX_ZIP,
    timeout_sec: int = 60,
) -> RouteDResult:
    """Run the controlled C# local-diff coprocessor for whitelisted directives."""
    t0 = time.monotonic()
    audit: dict[str, Any] = {
        "pre_storydata_unchanged": False,
        "post_sugarcube_unchanged": False,
        "bom_stripped": False,
        "paths_scrubbed": 0,
        "fails_log_clean": False,
        "fails_log_found": False,
        "elapsed_sec": 0.0,
        "whitelisted_count": 0,
        "rejected_blacklist_count": 0,
        "rejected_blacklist": [],
        "rejected_dynamic_or_unsupported_count": 0,
        "rejected_dynamic_or_unsupported": [],
        "exit_code": None,
        "stdout_tail": "",
        "stderr_tail": "",
    }

    extra_privacy_paths = [
        str(ecosystem_zip),
        str(getattr(index, "html_path", "") or ""),
        str(DEFAULT_COT_HTML),
    ]

    def finish(result: RouteDResult) -> RouteDResult:
        audit["elapsed_sec"] = round(time.monotonic() - t0, 3)
        result.audit = _sanitize_nested(audit, extra_privacy_paths)
        result.errors = _sanitize_nested(result.errors, extra_privacy_paths)
        if result.skipped_reason:
            result.skipped_reason, _ = sanitize_text_privacy(
                result.skipped_reason, extra_paths=extra_privacy_paths
            )
        return result

    # --- Strict single-mod enforcement (SSOT 5.4) ------------------------
    distinct_mods: set[str] = set()
    for cd in classified or []:
        d = getattr(cd, "directive", None)
        mf = str(getattr(d, "mod_file", "") or "")
        if mf:
            distinct_mods.add(mf)
    audit["distinct_mod_files"] = sorted({_safe_mod_name(mf) for mf in distinct_mods})
    if len(distinct_mods) > 1:
        return finish(
            RouteDResult(
                success=False,
                skipped_reason="Route D strictly allows single-mod inputs only (SSOT 5.4)",
            )
        )

    # --- Strict AST whitelist + 8-blacklist gate -------------------------
    # 1-to-1 delegation with emitter.py: ONLY execute directives whose
    # strategy is explicitly ROUTE_D (never STATIC/RUNTIME_BRIDGE items that
    # the emitter will also emit through Route C).
    whitelisted: list[ClassifiedDirective] = []
    for cd in classified or []:
        d = getattr(cd, "directive", None)
        label = f"{_safe_mod_name(getattr(d, 'mod_file', '?'))}:{getattr(d, 'line_no', 0)} {getattr(d, 'kind', '?')}"
        reasons = list(getattr(cd, "blacklist_reasons", None) or [])
        if reasons:
            audit["rejected_blacklist_count"] += 1
            audit["rejected_blacklist"].append(
                label + " [" + "; ".join(str(getattr(r, "value", r)) for r in reasons) + "]"
            )
            continue
        if getattr(cd, "strategy", None) != RouteStrategy.ROUTE_D:
            continue
        if not getattr(cd, "route_d_eligible", False):
            continue
        whitelisted.append(cd)

    audit["whitelisted_count"] = len(whitelisted)
    if not whitelisted:
        return finish(RouteDResult(success=False, skipped_reason="No Route D whitelisted directives"))

    blocks: list[str] = []
    for cd in whitelisted:
        block, err = _directive_to_mod_block(cd)
        if err:
            audit["rejected_dynamic_or_unsupported_count"] += 1
            audit["rejected_dynamic_or_unsupported"].append(err)
            continue
        if block:
            blocks.append(block)
    if not blocks:
        return finish(
            RouteDResult(
                success=False,
                skipped_reason="No Route D whitelisted directives",
                errors=list(audit["rejected_dynamic_or_unsupported"]),
            )
        )

    if not is_route_d_available(ecosystem_zip):
        return finish(
            RouteDResult(
                success=False,
                skipped_reason="Route D unavailable: Linux KittyEcosystem zip / KittyPatcher not found",
                errors=[f"KittyPatcher binary not available in {ecosystem_zip}"],
            )
        )

    mod_text = (
        "# kp2ml Route D generated single-mod input\n"
        "Name: kp2ml_route_d\n"
        "Version: 1.0.0\n\n" + "\n\n".join(blocks) + "\n"
    )

    # --- Rule 1: clean baseline + isolated temp dir ----------------------
    tmp_dir = tempfile.TemporaryDirectory(prefix="kp2ml_route_d_")
    root = Path(tmp_dir.name)
    try:
        with zipfile.ZipFile(Path(ecosystem_zip)) as zf:
            for member in (ROUTE_D_BINARY_MEMBER, *ROUTE_D_LIB_MEMBERS):
                target = root / Path(member).name
                with zf.open(member) as src, open(target, "wb") as dst:
                    shutil.copyfileobj(src, dst)
                target.chmod(0o755)
        patcher = root / "KittyPatcher"

        baseline_path = Path(index.html_path) if getattr(index, "html_path", "") else Path(DEFAULT_COT_HTML)
        if not baseline_path.is_file():
            fallback = Path(DEFAULT_COT_HTML)
            if fallback.is_file():
                baseline_path = fallback
            else:
                return finish(
                    RouteDResult(
                        success=False,
                        errors=[f"Baseline HTML not found: {baseline_path}"],
                    )
                )
        baseline_raw = baseline_path.read_bytes()
        baseline_text = baseline_raw.decode("utf-8", errors="replace").lstrip(_BOM_CHAR)
        baseline_lf = baseline_text.replace("\r\n", "\n").replace("\r", "\n")

        html_path = root / "CourseOfTemptation.html"
        html_path.write_bytes(baseline_lf.encode("utf-8"))
        mods_dir = root / "mods"
        mods_dir.mkdir()
        (mods_dir / "kp2ml_route_d.v1.mod").write_text(mod_text, encoding="utf-8")

        # --- Rule 2: closed stdin + timeout ------------------------------
        env = dict(os.environ)
        env.setdefault("DOTNET_CLI_TELEMETRY_OPTOUT", "1")
        env.setdefault("DOTNET_NOLOGO", "1")
        try:
            proc = subprocess.run(
                [str(patcher), str(html_path)],
                cwd=str(root),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                timeout=max(1, int(timeout_sec)),
                text=True,
                errors="replace",
                env=env,
            )
        except subprocess.TimeoutExpired as exc:
            audit["exit_code"] = None
            return finish(
                RouteDResult(
                    success=False,
                    errors=[f"KittyPatcher timed out after {timeout_sec}s", sanitize_text_privacy(str(exc))[0]],
                )
            )
        except OSError as exc:
            return finish(RouteDResult(success=False, errors=[f"Failed to launch KittyPatcher: {exc}"]))

        stdout = proc.stdout or ""
        stderr = proc.stderr or ""
        audit["exit_code"] = proc.returncode
        sanitized_stdout, n_scrub = sanitize_text_privacy(stdout, [str(root), str(baseline_path), str(ecosystem_zip)])
        audit["paths_scrubbed"] += n_scrub
        audit["stdout_tail"] = sanitized_stdout[-2000:]
        audit["stderr_tail"] = sanitize_text_privacy(stderr, [str(root), str(baseline_path), str(ecosystem_zip)])[0][-2000:]

        # --- Rule 3: never trust exit code 0 -----------------------------
        failures: list[str] = []
        fail_counts = [int(x) for x in re.findall(r"Failed:\s*(-?\d+)", stdout)]
        audit["stdout_failed"] = fail_counts
        if any(c != 0 for c in fail_counts):
            failures.append(f"stdout reported non-zero Failed count(s): {fail_counts}")
        if "directive(s) failed" in stdout:
            failures.append("stdout reports failed directives")
        if "Failed: -" in stdout:
            failures.append("stdout reported negative Failed bug")

        fail_paths = _locate_fails_logs(root)
        audit["fails_log_found"] = bool(fail_paths)
        fails_content = ""
        for fp in fail_paths:
            try:
                raw = fp.read_bytes().decode("utf-8", errors="replace")
            except OSError:
                continue
            cleaned = raw.replace("\r\n", "\n").replace("\r", "\n").lstrip(_BOM_CHAR).replace(_BOM_CHAR, "")
            if cleaned.strip():
                fails_content += cleaned.strip() + "\n"
        if fails_content.strip():
            cleaned, n_scrub = sanitize_text_privacy(
                fails_content, [str(root), str(baseline_path), str(ecosystem_zip)]
            )
            audit["paths_scrubbed"] += n_scrub
            failures.append("FailsPatchLog.txt is non-empty: " + cleaned.strip()[:1000])
        audit["fails_log_clean"] = (not fails_content.strip()) and not any(c != 0 for c in fail_counts)

        patched_path = root / "CourseOfTemptation.patched.html"
        if not patched_path.is_file():
            failures.append("KittyPatcher did not produce CourseOfTemptation.patched.html")

        if failures:
            return finish(RouteDResult(success=False, errors=failures))

        # --- Rule 4: BOM strip + CRLF normalize --------------------------
        patched_raw = patched_path.read_bytes()
        bom_stripped = patched_raw.startswith(b"\xef\xbb\xbf")
        if bom_stripped:
            patched_raw = patched_raw[3:]
        patched_text = patched_raw.decode("utf-8", errors="replace")
        if _BOM_CHAR in patched_text:
            patched_text = patched_text.replace(_BOM_CHAR, "")
            bom_stripped = True
        patched_lf = patched_text.replace("\r\n", "\n").replace("\r", "\n")
        audit["bom_stripped"] = bom_stripped

        # --- Rule 5: byte-range audit ------------------------------------
        story_marker = "<tw-storydata"
        story_start = int(getattr(index, "story_start", -1) or -1)
        if story_start < 0 or baseline_lf[story_start : story_start + len(story_marker)] != story_marker:
            found_start = baseline_lf.find(story_marker)
            story_start = found_start
        pre_ok = (
            story_start >= 0
            and len(patched_lf) >= story_start
            and baseline_lf[:story_start] == patched_lf[:story_start]
        )
        sc_marker = '<script id="script-sugarcube"'
        b_sc = baseline_lf.find(sc_marker)
        p_sc = patched_lf.find(sc_marker)
        post_ok = b_sc >= 0 and p_sc >= 0 and baseline_lf[b_sc:] == patched_lf[p_sc:]
        audit["pre_storydata_unchanged"] = bool(pre_ok)
        audit["post_sugarcube_unchanged"] = bool(post_ok)
        if not pre_ok or not post_ok:
            detail = []
            if not pre_ok:
                detail.append("pre-<tw-storydata> prefix changed or missing")
            if not post_ok:
                detail.append("post-<script id=\"script-sugarcube\"> suffix changed or missing")
            return finish(
                RouteDResult(
                    success=False,
                    errors=["Byte-range audit failed: " + "; ".join(detail)],
                )
            )

        # --- Local diff & tail extraction --------------------------------
        extra_paths = [str(root), str(baseline_path), str(ecosystem_zip)]
        js_patches: list[dict[str, str]] = []
        css_patches: list[dict[str, str]] = []
        twee_patches: list[dict[str, str]] = []
        extracted_js_tails: list[str] = []
        extracted_css_tails: list[str] = []
        added_passages: list[dict[str, Any]] = []
        diff_errors: list[str] = []

        def scrub_str(s: str) -> str:
            cleaned, n = sanitize_text_privacy(s, extra_paths)
            audit["paths_scrubbed"] += n
            return cleaned

        # JS / CSS modules
        for kind, patches, tails, tail_name in (
            ("js", js_patches, extracted_js_tails, "worldgen.js"),
            ("css", css_patches, extracted_css_tails, "style.css"),
        ):
            before_mods, before_order = _parse_modules(baseline_lf, kind)
            after_mods, after_order = _parse_modules(patched_lf, kind)
            handled_as_tail: set[str] = set()

            candidates: list[str] = []
            if tail_name in before_mods:
                candidates.append(tail_name)
            elif before_order:
                candidates.append(before_order[-1])
            for n in candidates:
                if n not in after_mods:
                    continue
                suffix = _extract_tail_suffix(before_mods[n]["content"], after_mods[n]["content"])
                if suffix is not None:
                    handled_as_tail.add(n)
                    if suffix.strip():
                        tails.append(scrub_str(suffix.strip()))

            for name in before_order:
                if name in handled_as_tail:
                    continue
                a = before_mods[name]["content"]
                if name not in after_mods:
                    continue
                b = after_mods[name]["content"]
                hunk = _minimal_unique_hunk(a, b)
                if not hunk:
                    continue
                frm = scrub_str(hunk["from"])
                to = scrub_str(hunk["to"])
                if not frm or a.count(frm) != 1:
                    diff_errors.append(f"{kind} patch for '{name}' is not uniquely anchored after sanitization")
                    continue
                patches.append({"name": name, "fileName": name, "from": frm, "to": to})

            # Any new module entries added by C# are treated as tail payloads.
            for name in after_order:
                if name in before_mods:
                    continue
                content = after_mods[name]["content"]
                if content.strip():
                    tails.append(scrub_str(content.strip()))

        # Passages
        base_passages, _ = _parse_passages(baseline_lf)
        patched_passages, patched_order = _parse_passages(patched_lf)
        index_passages = getattr(index, "passages", None) or {}

        for name in patched_order:
            pp = patched_passages[name]
            b = pp["content"]
            if name not in base_passages and name not in index_passages:
                added_passages.append(
                    {
                        "name": name,
                        "tags": list(pp["tags"]),
                        "content": scrub_str(b),
                    }
                )
                continue
            if name in base_passages:
                a = base_passages[name]["content"]
            else:
                cp = index_passages.get(name)
                a = str(getattr(cp, "decoded_body", None) or getattr(cp, "raw_body", "") or "")
            if a == b:
                continue
            hunk = _minimal_unique_hunk(a, b)
            if not hunk:
                continue
            frm = scrub_str(hunk["from"])
            to = scrub_str(hunk["to"])
            if not frm or a.count(frm) != 1:
                diff_errors.append(f"twee patch for '{name}' is not uniquely anchored after sanitization")
                continue
            twee_patches.append({"name": name, "passageName": name, "from": frm, "to": to})

        if diff_errors:
            return finish(RouteDResult(success=False, errors=diff_errors))

        return finish(
            RouteDResult(
                success=True,
                js_patches=js_patches,
                css_patches=css_patches,
                twee_patches=twee_patches,
                extracted_js_tails=extracted_js_tails,
                extracted_css_tails=extracted_css_tails,
                added_passages=added_passages,
                errors=[],
            )
        )
    except Exception as exc:  # pragma: no cover - defensive isolation
        return finish(
            RouteDResult(
                success=False,
                errors=[sanitize_text_privacy(f"Route D internal error: {type(exc).__name__}: {exc}")[0]],
            )
        )
    finally:
        try:
            tmp_dir.cleanup()
        except Exception:
            pass
