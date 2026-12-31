# SPDX-License-Identifier: LicenseRef-MITNC-1.1
# Rights-Reserved: TDM reserved under EU 2019/790 Art. 4(3), subject to LICENSE
"""Shared IR models, constants, and contracts for kp2ml."""

from __future__ import annotations

import html
import re
from dataclasses import dataclass, field
from enum import Enum
from typing import Any


from .paths import (
    resolve_cot_html,
    resolve_cot_pack_script,
    resolve_cot_smoke_script,
    resolve_ecosystem_zip,
    resolve_kitty_mods_dir,
)

# Portable defaults: environment overrides + CoT-layout auto-discovery, with
# no machine-specific absolute paths (see kp2ml.paths for the resolution order).
DEFAULT_COT_HTML = str(resolve_cot_html())
DEFAULT_ECOSYSTEM_LINUX_ZIP = str(resolve_ecosystem_zip())
COT_PACK_SCRIPT = str(resolve_cot_pack_script())
COT_SMOKE_SCRIPT = str(resolve_cot_smoke_script())
KITTY_MODS_DIR = resolve_kitty_mods_dir()

# Forbidden characters in ModZipReader.ts Twee2Passage regex:
# /^(:: +((?:[^:"\\/\n\r\[\] ]+ *)+)...)/gm
TWEE2PASSAGE_FORBIDDEN_CHARS = frozenset(':"\\/[]')

# All 35 KittyPatcher/KittyEcosystem directives + legacy_replace (36 kinds total)
ALL_DIRECTIVES: tuple[str, ...] = (
    "replace",
    "legacy_replace",
    "replace_reg",
    "append_array",
    "append_variable_to_class",
    "append_function_to_class",
    "insert_into_array",
    "insert_into_object",
    "merge_into_object",
    "add_function",
    "insert_before",
    "insert_after",
    "delete_block",
    "delete_span",
    "replace_function_signature",
    "insert_into_function",
    "replace_function",
    "replace_in_function",
    "hook",
    "delete_in_passage",
    "replace_in_passage",
    "prepend_to_passage",
    "append_to_passage",
    "add_tag_to_passage",
    "remove_tag_from_passage",
    "rename_passage",
    "move_passage",
    "clone_passage",
    "wrap_passage",
    "replace_in_all_passages",
    "add_variable",
    "add_storyvar",
    "add_javascript",
    "add_css",
    "add_events",
    "add_passage",
)

# All 13 KittyPatcher condition guards
ALL_GUARD_KINDS: tuple[str, ...] = (
    "if_exists",
    "if_not_exists",
    "if_reg_exists",
    "if_reg_not_exists",
    "if_mod_loaded",
    "if_mod_not_loaded",
    "if_passage_exists",
    "if_passage_not_exists",
    "if_passage_contains",
    "if_passage_has_tag",
    "if_function_exists",
    "if_function_not_exists",
    "if_version_at_least",
)

DYNAMIC_GUARD_KINDS: frozenset[str] = frozenset(
    {
        "if_mod_loaded",
        "if_mod_not_loaded",
        "if_passage_exists",
        "if_passage_not_exists",
        "if_passage_contains",
        "if_passage_has_tag",
        "if_function_exists",
        "if_function_not_exists",
        "if_version_at_least",
    }
)

# Phase ordering aligned with KittyPatcher Phase 1..7 + _KIND_ORDER(0..3)
DIRECTIVE_PHASE_ORDER: dict[str, tuple[int, int]] = {
    "replace": (1, 0),
    "legacy_replace": (1, 0),
    "replace_reg": (2, 0),
    "append_array": (3, 0),
    "append_variable_to_class": (3, 0),
    "append_function_to_class": (3, 0),
    "insert_into_array": (3, 0),
    "insert_into_object": (3, 0),
    "merge_into_object": (3, 0),
    "add_function": (4, 0),
    "insert_before": (4, 0),
    "insert_after": (4, 0),
    "delete_block": (4, 0),
    "delete_span": (4, 0),
    "delete_in_passage": (4, 0),
    "replace_in_passage": (4, 0),
    "prepend_to_passage": (4, 0),
    "append_to_passage": (4, 0),
    "add_tag_to_passage": (4, 0),
    "remove_tag_from_passage": (4, 0),
    "rename_passage": (4, 0),
    "move_passage": (4, 0),
    "clone_passage": (4, 0),
    "add_variable": (4, 0),
    "replace_function_signature": (4, 0),
    "insert_into_function": (4, 1),
    "replace_function": (4, 2),
    "replace_in_function": (4, 2),
    "wrap_passage": (4, 3),
    "replace_in_all_passages": (4, 3),
    "add_storyvar": (4, 3),
    "hook": (5, 0),
    "add_javascript": (7, 0),
    "add_css": (7, 1),
    "add_events": (7, 2),
    "add_passage": (7, 3),
}


class Tier(str, Enum):
    T1 = "T1"
    T2 = "T2"
    T3 = "T3"
    BLOCKED = "BLOCKED"


class RouteStrategy(str, Enum):
    STATIC = "static"
    RUNTIME_HOOK = "runtime_hook"
    RUNTIME_BRIDGE = "runtime_bridge"
    ROUTE_D = "route_d"
    MANUAL_T3 = "manual_t3"
    REJECTED = "rejected"


class BlacklistReason(str, Enum):
    BL1_REPLACE_IN_ALL_PASSAGES = "BL1: Replace In All Passages (unimplemented in C#, silent 0-change exit 0)"
    BL2_MERGE_INTO_OBJECT = "BL2: Merge Into Object (C# omits trailing comma & dedup -> SyntaxError)"
    BL3_MULTI_MOD_CONFLICT_OR_HOOK = "BL3: Multi-mod same-anchor conflict or multi-Hook (C# Failed:-2/-1 & return dead code)"
    BL4_HOOK_AROUND_OR_COMPLEX_PARAMS = "BL4: Hook around: or default/destructured/...rest params (IIFE swallows return & naive split)"
    BL5_DYNAMIC_OR_VERSION_GUARD = "BL5: Dynamic guard or IfVersionAtLeast (C# IfVersionAtLeast always-true, offline freezes guards)"
    BL6_STORYVAR_OR_JS_STRUCT = "BL6: Add StoryVar or JS structural injection (invalid saveStateFields / ModI18N static JS hazard)"
    BL7_ENGINE_CORE_OR_HEAD = "BL7: Touches <script id='script-sugarcube'> or <head> (T3 hard boundary)"
    BL8_KITTY_ENCODE_ENCRYPTED = "BL8: KittyEncode encrypted .mod (closed-source hard block)"


class KittyEncodeError(ValueError):
    """Raised cleanly when an encrypted KittyEncode .mod file is encountered."""

    def __init__(self, mod_path: str, reason: str) -> None:
        self.mod_path = mod_path
        self.reason = reason
        super().__init__(
            f"Refusing to convert encrypted KittyEncode mod '{mod_path}': {reason}. "
            "kp2ml never bypasses KittyEncode protection; obtain plaintext source from the mod author."
        )


def slugify_mod_id(name: str) -> str:
    """Convert an arbitrary mod name into a safe POSIX/JS identifier slug."""
    s = re.sub(r"[^0-9A-Za-z]+", "_", name.strip()).strip("_").lower()
    if not s:
        s = "kp_mod"
    if s[0].isdigit():
        s = f"m_{s}"
    return s


def has_forbidden_twee_name_chars(passage_name: str) -> bool:
    """Return True if passage_name contains characters forbidden by ModLoader Twee2Passage."""
    return any(ch in TWEE2PASSAGE_FORBIDDEN_CHARS for ch in passage_name)


def strip_e_tags(text: str) -> str:
    """Strip KittyPatcher <e> / </e> escape wrapper tags cleanly."""
    text = re.sub(r"<e>\s*\n?", "", text)
    text = re.sub(r"\n?\s*</e>", "", text)
    return text


def unescape_html_once(text: str) -> str:
    """Decode HTML entities exactly once (prevents double-unescaping or double-escaping)."""
    return html.unescape(text)


def normalize_cot_version_semver(version_str: str) -> str:
    """Normalize CoT version like 'v0.8.5e' to CheckGameVersionCot format '0.8.5-e'."""
    raw = version_str.strip().lstrip("vV")
    m = re.match(r"^(\d+(?:\.\d+){1,2})([A-Za-z][0-9A-Za-z.-]*)$", raw)
    if m:
        return f"{m.group(1)}-{m.group(2)}"
    return raw


@dataclass
class CanonicalModule:
    index: int
    name: str
    content: str
    start: int
    end: int
    kind: str  # "js" or "css"


@dataclass
class CanonicalPassage:
    pid: str
    name: str
    tags: list[str]
    position: str
    size: str
    raw_body: str
    decoded_body: str
    start: int
    end: int
    open_tag: str


@dataclass
class LocationMatch:
    region: str  # "passage" | "js" | "css" | "head" | "sugarcube" | "storydata_meta"
    target_name: str
    offset: int
    match_mode: str = "exact"  # "exact" | "decoded" | "whitespace_newline" | "quote_fallback" | "pid_auto" | "regex"


@dataclass
class CanonicalIndex:
    html_path: str
    html_size: int
    story_start: int
    story_end: int
    sugarcube_start: int
    sugarcube_end: int
    user_script_start: int
    user_script_end: int
    user_style_start: int
    user_style_end: int
    story_attrs: dict[str, str]
    game_version: str
    game_version_semver: str
    js_modules: dict[str, CanonicalModule]
    js_order: list[str]
    css_modules: dict[str, CanonicalModule]
    css_order: list[str]
    passages: dict[str, CanonicalPassage]
    passage_order: list[str]
    raw_html_lf: str = field(default="", repr=False)

    def is_in_script_block(self, offset: int) -> bool:
        """v0.7.5-aligned exact script block check (inside twine-user-script only)."""
        return self.user_script_start <= offset < self.user_script_end

    def is_in_style_block(self, offset: int) -> bool:
        return self.user_style_start <= offset < self.user_style_end

    def is_in_engine_or_head(self, offset: int) -> bool:
        """True if offset falls before <tw-storydata> or inside/after <script id='script-sugarcube'>."""
        return offset < self.story_start or offset >= self.sugarcube_start


@dataclass
class GuardClause:
    kind: str  # One of ALL_GUARD_KINDS
    value: str


@dataclass
class Directive:
    kind: str  # One of ALL_DIRECTIVES
    mod_file: str
    line_no: int
    target: str = ""
    secondary_target: str = ""
    find: str = ""
    replace: str = ""
    sub_sections: dict[str, str] = field(default_factory=dict)
    with_groups: list[tuple[int, str]] = field(default_factory=list)
    guards: list[GuardClause] = field(default_factory=list)
    modifiers: list[str] = field(default_factory=list)
    passage_meta: dict[str, Any] = field(default_factory=dict)
    raw_header: str = ""
    warnings: list[str] = field(default_factory=list)


@dataclass
class ModMetadata:
    file_path: str
    file_name: str
    stem: str
    name: str
    version: str = "1.0.0"
    author: str = ""
    description: str = ""
    priority: int = 1000
    requires: list[str] = field(default_factory=list)
    optional_requires: list[str] = field(default_factory=list)
    modifies: list[str] = field(default_factory=list)
    raw_headers: dict[str, str] = field(default_factory=dict)


@dataclass
class ParsedMod:
    metadata: ModMetadata
    directives: list[Directive] = field(default_factory=list)
    parse_warnings: list[str] = field(default_factory=list)
    is_encrypted: bool = False
    encryption_reason: str = ""


@dataclass
class TopoOrderResult:
    ordered_mods: list[ParsedMod]
    cycle_warnings: list[str] = field(default_factory=list)
    missing_dependencies: list[str] = field(default_factory=list)
    inner_replacements_applied: int = 0
    resolution_notes: list[str] = field(default_factory=list)


@dataclass
class ClassifiedDirective:
    directive: Directive
    tier: Tier
    strategy: RouteStrategy
    locations: list[LocationMatch] = field(default_factory=list)
    route_d_eligible: bool = False
    blacklist_reasons: list[BlacklistReason] = field(default_factory=list)
    semantic_fixes: list[str] = field(default_factory=list)
    diagnostics: list[str] = field(default_factory=list)


@dataclass
class RuntimeOperation:
    stage: str  # "preload" or "script"
    op_type: str
    payload: dict[str, Any] = field(default_factory=dict)
    guards: list[GuardClause] = field(default_factory=list)
    source_mod: str = ""
    line_no: int = 0


@dataclass
class RouteDResult:
    success: bool
    skipped_reason: str = ""
    js_patches: list[dict[str, str]] = field(default_factory=list)
    css_patches: list[dict[str, str]] = field(default_factory=list)
    twee_patches: list[dict[str, str]] = field(default_factory=list)
    extracted_js_tails: list[str] = field(default_factory=list)
    extracted_css_tails: list[str] = field(default_factory=list)
    added_passages: list[dict[str, Any]] = field(default_factory=list)
    audit: dict[str, Any] = field(default_factory=dict)
    errors: list[str] = field(default_factory=list)


@dataclass
class EmittedPackage:
    mod_name: str
    mod_slug: str
    version: str
    boot_json: dict[str, Any]
    files: dict[str, str]
    migration_report_md: str
    classified: list[ClassifiedDirective] = field(default_factory=list)
    route_d_summary: dict[str, Any] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
