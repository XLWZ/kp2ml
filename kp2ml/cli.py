# SPDX-License-Identifier: LicenseRef-MITNC-1.1
# Rights-Reserved: TDM reserved under EU 2019/790 Art. 4(3), subject to LICENSE
"""Command-line interface for kp2ml: analyze / convert / verify.

Three subcommands:

* ``analyze``  -- report T1/T2/T3/BLOCKED breakdown, Route D eligibility and
  blacklist hits, and version-drift unmatched anchors for .mod inputs.
* ``convert``  -- compile one or more .mod/.kdiff/.patch inputs (with Phase 0
  topological merging) into a deterministic CoT ModLoader ``.mod.zip``.
* ``verify``   -- run the three-tier verification gate (Tier 1 static lint,
  Tier 2 runtime suite, Tier 3 real-game Chromium smoke + coexistence).
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path
from typing import Any

from . import __version__
from .canonical import load_canonical_index
from .classifier import classify_directives, generate_migration_report
from .deps import resolve_mod_order
from .emitter import emit_mod_package
from .models import (
    COT_PACK_SCRIPT,
    COT_SMOKE_SCRIPT,
    DEFAULT_COT_HTML,
    DEFAULT_ECOSYSTEM_LINUX_ZIP,
    KittyEncodeError,
    RouteDResult,
    RouteStrategy,
    Tier,
)
from .packager import pack_mod_zip, write_mod_directory
from .parser import parse_mod_file
from .paths import ENV_COT_HTML, ENV_COT_PACK, ENV_GAME_DIR
from .route_d import is_route_d_available, run_route_d_diff

PACKAGE_ROOT = Path(__file__).resolve().parent.parent
TIER2_TEST_SCRIPT = PACKAGE_ROOT / "tests" / "test_tier2_runtime.mjs"

MOD_SUFFIXES = (".mod", ".kdiff", ".patch")

WHO_IS_HERE_ZIP = "WhoIsHere-1.0.0.mod.zip"
MOD_I18N_ZIP = "ModI18N-0.8.5e-chs-1.0.0.mod.zip"

FORBIDDEN_ADDONS = frozenset({"TweePrefixPostfixAddon", "ModuleCssReplacer"})

# Vanilla CoT v0.8.5e ModLoader module basenames (75 JS / 11 CSS). Used as a
# fallback when the base HTML is unavailable; otherwise `_vanilla_basenames`
# reads the live lists from `canonical.load_canonical_index(html_path)`.
VANILLA_JS_BASENAMES: frozenset[str] = frozenset(
    {
        "AmateurPornTown.js",
        "StripPoker.js",
        "ThriftShop.js",
        "bulletin_board.js",
        "cache.js",
        "clickbaittv.js",
        "clothes.js",
        "conjugate.js",
        "creatingArt.js",
        "creatingBooks.js",
        "database_archetypes.js",
        "database_books.js",
        "database_business.js",
        "database_clothes.js",
        "database_cosmetics.js",
        "database_dialogue.js",
        "database_dormstuff.js",
        "database_events.js",
        "database_food.js",
        "database_gardening.js",
        "database_housing.js",
        "database_inclinations.js",
        "database_maps.js",
        "database_miscitems.js",
        "database_names.js",
        "database_needs.js",
        "database_people.js",
        "database_relationships.js",
        "database_roomtypes.js",
        "database_school.js",
        "database_sex.js",
        "database_shop.js",
        "database_skill.js",
        "database_sponsors.js",
        "database_stats.js",
        "database_storyhints.js",
        "encounter.js",
        "entity.js",
        "events.js",
        "findr.js",
        "genfunc.js",
        "gifts.js",
        "greekhouses.js",
        "housing.js",
        "init.js",
        "locationinventory.js",
        "macros.js",
        "miscinventory.js",
        "namespace.js",
        "nav_override.js",
        "needs.js",
        "npc_simulation.js",
        "npc_simulation_db.js",
        "people.js",
        "peopleatlocation.js",
        "petitions.js",
        "phone.js",
        "pregnancy.js",
        "relationships.js",
        "revive_class.js",
        "riverrat_job.js",
        "saves.js",
        "school.js",
        "shop.js",
        "sponsors.js",
        "sports.js",
        "storyfunc.js",
        "streaming.js",
        "tcg.js",
        "tests.js",
        "time.js",
        "uibar-swipe.js",
        "update_vars.js",
        "weather.js",
        "worldgen.js",
    }
)
VANILLA_CSS_BASENAMES: frozenset[str] = frozenset(
    {
        "bulletin.css",
        "computer.css",
        "elkbook.css",
        "encounter.css",
        "input_range.css",
        "map.css",
        "mobile-exceptions.css",
        "odometer.css",
        "phone.css",
        "streaming.css",
        "style.css",
    }
)
_VANILLA_CACHE: dict[tuple[str, float], tuple[frozenset[str], frozenset[str]]] = {}

# Host-specific absolute paths that must never leak into a converted package.
# Windows drive paths require at least one path separator after the drive so
# ordinary JS regex escapes such as `passage:\\s` are not false positives.
HOST_PATH_RE = re.compile(
    r"(?:/home/|/Users/|/root/|/tmp/|/mnt/|/private/var/|/var/folders/"
    r"|(?<![\w])[A-Za-z]:[\\/]{1,2}[A-Za-z][^\"'\n\r]{0,80}?(?:[\\/])"
    r"|\\\\Users\\\\)"
)

UNMATCHED_RE = re.compile(
    r"unmatch|not found|no match|no anchor|anchor miss|missing anchor|not locate|0 match|zero match|drift",
    re.IGNORECASE,
)

# Tier-1 JsPreloader rule: earlyload/preload must start at byte 0 with an IIFE
# (`(() => {` or `(async () => {`) because ModLoader wraps the content inside
# ``(async () => {return ${content}\n})()``.
IIFE_START_RE = re.compile(r"^\(\s*(?:async\s+)?\(\s*\)\s*=>\s*\{")

BOOT_FILE_LIST_KEYS = (
    "styleFileList",
    "scriptFileList",
    "tweeFileList",
    "imgFileList",
    "additionFile",
    "scriptFileList_inject_early",
    "scriptFileList_earlyload",
    "scriptFileList_preload",
    "additionBinaryFile",
)


# ---------------------------------------------------------------------------
# Shared helpers
# ---------------------------------------------------------------------------


def _safe_name(name: str) -> str:
    cleaned = re.sub(r"[^0-9A-Za-z._-]+", "-", (name or "").strip()).strip("-")
    return cleaned or "kp-mod"


def _tier_counts(classified: list[Any]) -> dict[str, int]:
    counts = {tier.value: 0 for tier in Tier}
    for item in classified:
        tier = getattr(item, "tier", Tier.T1)
        value = getattr(tier, "value", str(tier))
        counts[value] = counts.get(value, 0) + 1
    return counts


def _blacklist_hits(classified: list[Any]) -> list[dict[str, Any]]:
    hits: list[dict[str, Any]] = []
    for item in classified:
        reasons = list(getattr(item, "blacklist_reasons", []) or [])
        if not reasons:
            continue
        directive = getattr(item, "directive", None)
        hits.append(
            {
                "kind": getattr(directive, "kind", "?"),
                "target": getattr(directive, "target", "")
                or getattr(directive, "secondary_target", ""),
                "mod_file": getattr(directive, "mod_file", ""),
                "line_no": getattr(directive, "line_no", 0),
                "reasons": [getattr(r, "value", str(r)) for r in reasons],
            }
        )
    return hits


def _unmatched_anchors(classified: list[Any]) -> list[dict[str, Any]]:
    """Heuristic list of version-drift anchors that could not be located."""
    out: list[dict[str, Any]] = []
    for item in classified:
        directive = getattr(item, "directive", None)
        if directive is None:
            continue
        diagnostics = list(getattr(item, "diagnostics", []) or []) + list(
            getattr(directive, "warnings", []) or []
        )
        text = " ".join(str(d) for d in diagnostics)
        tier = getattr(getattr(item, "tier", Tier.T1), "value", str(getattr(item, "tier", "")))
        strategy = getattr(
            getattr(item, "strategy", RouteStrategy.STATIC),
            "value",
            str(getattr(item, "strategy", "")),
        )
        looks_unmatched = bool(UNMATCHED_RE.search(text))
        t3_without_location = (not getattr(item, "locations", None)) and (
            tier == Tier.T3.value or strategy == RouteStrategy.MANUAL_T3.value
        )
        if looks_unmatched or t3_without_location:
            out.append(
                {
                    "kind": getattr(directive, "kind", "?"),
                    "target": getattr(directive, "target", "")
                    or getattr(directive, "secondary_target", ""),
                    "mod_file": getattr(directive, "mod_file", ""),
                    "line_no": getattr(directive, "line_no", 0),
                    "tier": tier,
                    "strategy": strategy,
                    "diagnostics": [str(d) for d in diagnostics],
                }
            )
    return out


def _collect_inputs(raw_inputs: list[str]) -> tuple[list[Path], list[str]]:
    """Expand files and directories into a deduplicated, ordered file list."""
    files: list[Path] = []
    errors: list[str] = []
    seen: set[Path] = set()
    for raw in raw_inputs:
        path = Path(raw)
        if path.is_dir():
            children = sorted(
                (
                    child
                    for child in path.iterdir()
                    if child.is_file() and child.suffix.lower() in MOD_SUFFIXES
                ),
                key=lambda p: p.name.lower(),
            )
            if not children:
                errors.append(f"no .mod/.kdiff/.patch files found in directory: {path}")
            for child in children:
                resolved = child.resolve()
                if resolved not in seen:
                    seen.add(resolved)
                    files.append(child)
        elif path.is_file():
            resolved = path.resolve()
            if resolved not in seen:
                seen.add(resolved)
                files.append(path)
        else:
            errors.append(f"input not found: {raw}")
    return files, errors


def _load_index(html_path: str) -> Any | None:
    try:
        return load_canonical_index(html_path)
    except Exception as exc:  # noqa: BLE001 - CLI boundary
        print(
            f"error: failed to load canonical index from {html_path}: "
            f"{type(exc).__name__}: {exc}",
            file=sys.stderr,
        )
        if not Path(html_path).is_file():
            print(
                f"hint: set {ENV_COT_HTML} or {ENV_GAME_DIR}, or pass --html PATH "
                "(see kp2ml.paths)",
                file=sys.stderr,
            )
        return None


def _detail_text(detail: Any, limit: int = 500) -> str:
    if isinstance(detail, (list, tuple)):
        text = "; ".join(str(x) for x in detail)
    elif isinstance(detail, dict):
        text = json.dumps(detail, ensure_ascii=False)
    else:
        text = str(detail)
    return text if len(text) <= limit else text[: limit - 3] + "..."


# ---------------------------------------------------------------------------
# analyze
# ---------------------------------------------------------------------------


def _print_analyze_summary(summary: dict[str, Any]) -> None:
    totals = summary["totals"]
    print(f"kp2ml analyze -- base: {summary['html_path']}")
    print(
        f"files={totals['files']} ok={totals['ok']} blocked={totals['blocked']} "
        f"errors={totals['errors']} directives={totals['directives']} "
        f"T1={totals['tier_counts']['T1']} T2={totals['tier_counts']['T2']} "
        f"T3={totals['tier_counts']['T3']} BLOCKED={totals['tier_counts']['BLOCKED']}"
    )
    print(
        f"routeD_eligible={totals['route_d_eligible']} "
        f"blacklist_hits={totals['blacklist_hits']} "
        f"unmatched_anchors={totals['unmatched_anchors']}"
    )
    for rec in summary["mods"]:
        file_name = Path(rec["file"]).name
        if rec["status"] == "BLOCKED":
            print(f"  [BLOCKED] {file_name}: {rec['error']}")
            continue
        if rec["status"] == "ERROR":
            print(f"  [ERROR] {file_name}: {rec['error']}")
            continue
        tc = rec["tier_counts"]
        print(
            f"  [{rec.get('name') or file_name}] v{rec.get('version') or '?'} "
            f"directives={rec['directive_count']} T1={tc['T1']} T2={tc['T2']} "
            f"T3={tc['T3']} BLOCKED={tc['BLOCKED']} "
            f"routeD_eligible={rec['route_d_eligible']} "
            f"blacklist_hits={len(rec['blacklist_hits'])} "
            f"unmatched_anchors={len(rec['unmatched_anchors'])}"
        )
        for hit in rec["blacklist_hits"]:
            print(
                f"      blacklist: {hit['kind']} [{hit['target']}] "
                f":: {'; '.join(hit['reasons'])}"
            )
        for anchor in rec["unmatched_anchors"]:
            diag = "; ".join(anchor["diagnostics"]) or "no base anchor located"
            print(
                f"      unmatched: {anchor['kind']} [{anchor['target']}] "
                f"L{anchor['line_no']} ({anchor['tier']}/{anchor['strategy']}) :: {diag}"
            )
        for warning in rec.get("warnings", []):
            print(f"      warning: {warning}")
    for msg in summary.get("input_errors", []):
        print(f"  input error: {msg}")
    combined = summary.get("combined")
    if isinstance(combined, dict):
        if combined.get("error"):
            print(f"combined load set: ERROR :: {combined['error']}")
        else:
            cross = combined.get("cross_mod_blacklist_hits", [])
            print(
                f"combined load set ({combined['files']} mods, order: "
                f"{' -> '.join(combined.get('order', []))}): "
                f"directives={combined['directives']} "
                f"T1={combined['tier_counts']['T1']} T2={combined['tier_counts']['T2']} "
                f"T3={combined['tier_counts']['T3']} "
                f"blacklist_hits={len(combined.get('blacklist_hits', []))} "
                f"cross_mod_BL3={len(cross)} "
                f"unmatched_anchors={len(combined.get('unmatched_anchors', []))}"
            )
            for hit in cross:
                print(
                    f"      cross-mod conflict: {hit['kind']} [{hit['target']}] "
                    f":: {'; '.join(hit['reasons'])}"
                )


def _render_analyze_markdown(summary: dict[str, Any]) -> str:
    totals = summary["totals"]
    md_lines: list[str] = [
        "# kp2ml analyze report",
        "",
        f"- Base HTML: `{summary['html_path']}`",
        (
            f"- Dependency config: `{summary['deps_path']}`"
            if summary.get("deps_path")
            else "- Dependency config: (none)"
        ),
        f"- Files: {totals['files']} (ok={totals['ok']}, blocked={totals['blocked']}, errors={totals['errors']})",
        f"- Directives: {totals['directives']}",
        (
            f"- Tiers: T1={totals['tier_counts']['T1']}, T2={totals['tier_counts']['T2']}, "
            f"T3={totals['tier_counts']['T3']}, BLOCKED={totals['tier_counts']['BLOCKED']}"
        ),
        f"- Route D eligible: {totals['route_d_eligible']}",
        f"- Route D blacklist hits: {totals['blacklist_hits']}",
        f"- Version-drift unmatched anchors: {totals['unmatched_anchors']}",
        "",
        "## Per-mod summary",
        "",
        "| Mod | File | Status | Directives | T1 | T2 | T3 | BLOCKED | Route D eligible | Blacklist hits | Unmatched anchors |",
        "| --- | --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for rec in summary["mods"]:
        name = (rec.get("name") or Path(rec["file"]).name).replace("|", "\\|")
        file_label = Path(rec["file"]).name.replace("|", "\\|")
        tc = rec["tier_counts"]
        md_lines.append(
            f"| {name} | {file_label} | {rec['status']} | {rec['directive_count']} | "
            f"{tc['T1']} | {tc['T2']} | {tc['T3']} | {tc['BLOCKED']} | "
            f"{rec['route_d_eligible']} | {len(rec['blacklist_hits'])} | "
            f"{len(rec['unmatched_anchors'])} |"
        )
    md_lines += ["", "## Details", ""]
    combined = summary.get("combined")
    if isinstance(combined, dict):
        md_lines.append("## Combined load-set analysis")
        md_lines.append("")
        if combined.get("error"):
            md_lines.append(f"- Error: {combined['error']}")
        else:
            md_lines.append(f"- Mods: {combined['files']}")
            md_lines.append(f"- Load order: {' -> '.join(combined.get('order', []))}")
            md_lines.append(
                f"- Directives: {combined['directives']} "
                f"(T1={combined['tier_counts']['T1']}, T2={combined['tier_counts']['T2']}, "
                f"T3={combined['tier_counts']['T3']}, BLOCKED={combined['tier_counts']['BLOCKED']})"
            )
            md_lines.append(
                f"- Route D eligible: {combined['route_d_eligible']}; "
                f"blacklist hits: {len(combined.get('blacklist_hits', []))}; "
                f"cross-mod BL3 hits: {len(combined.get('cross_mod_blacklist_hits', []))}; "
                f"unmatched anchors: {len(combined.get('unmatched_anchors', []))}"
            )
            for hit in combined.get("cross_mod_blacklist_hits", []):
                md_lines.append(
                    f"  - `{hit['kind']}` [{hit['target']}] L{hit['line_no']} "
                    f":: {'; '.join(hit['reasons'])}"
                )
            for warning in combined.get("warnings", []):
                md_lines.append(f"  - warning: {warning}")
        md_lines.append("")
    for rec in summary["mods"]:
        md_lines.append(f"### {rec.get('name') or Path(rec['file']).name}")
        md_lines.append("")
        if rec["status"] != "OK":
            md_lines.append(f"- Status: **{rec['status']}** -- {rec['error']}")
        else:
            md_lines.append(f"- File: `{rec['file']}`")
            if rec["blacklist_hits"]:
                md_lines.append("- Route D blacklist hits:")
                for hit in rec["blacklist_hits"]:
                    md_lines.append(
                        f"  - `{hit['kind']}` [{hit['target']}] L{hit['line_no']} "
                        f":: {'; '.join(hit['reasons'])}"
                    )
            if rec["unmatched_anchors"]:
                md_lines.append("- Version-drift unmatched anchors:")
                for anchor in rec["unmatched_anchors"]:
                    diag = "; ".join(anchor["diagnostics"]) or "no base anchor located"
                    md_lines.append(
                        f"  - `{anchor['kind']}` [{anchor['target']}] L{anchor['line_no']} "
                        f"({anchor['tier']}/{anchor['strategy']}) :: {diag}"
                    )
            for warning in rec.get("warnings", []):
                md_lines.append(f"- warning: {warning}")
        md_lines.append("")
    return "\n".join(md_lines).rstrip() + "\n"


def cmd_analyze(args: argparse.Namespace) -> int:
    index = _load_index(args.html)
    if index is None:
        return 2

    files, input_errors = _collect_inputs(args.inputs)
    for msg in input_errors:
        print(f"error: {msg}", file=sys.stderr)
    if not files:
        return 2

    records: list[dict[str, Any]] = []
    ok_parsed: list[Any] = []
    for path in files:
        rec: dict[str, Any] = {
            "file": str(path),
            "name": path.stem,
            "version": "",
            "status": "OK",
            "blocked": False,
            "encrypted": False,
            "error": "",
            "parsed_directives": 0,
            "directive_count": 0,
            "tier_counts": _tier_counts([]),
            "route_d_eligible": 0,
            "blacklist_hits": [],
            "unmatched_anchors": [],
            "warnings": [],
        }
        try:
            parsed = parse_mod_file(str(path))
        except KittyEncodeError as exc:
            rec.update(
                {
                    "status": "BLOCKED",
                    "blocked": True,
                    "encrypted": True,
                    "error": str(exc),
                    "tier_counts": {**rec["tier_counts"], "BLOCKED": 1},
                    "directive_count": 1,
                }
            )
            records.append(rec)
            continue
        except Exception as exc:  # noqa: BLE001 - keep scanning the batch
            rec.update({"status": "ERROR", "error": f"{type(exc).__name__}: {exc}"})
            records.append(rec)
            continue

        if getattr(parsed, "is_encrypted", False):
            reason = getattr(parsed, "encryption_reason", "") or "encrypted KittyEncode mod"
            rec.update(
                {
                    "status": "BLOCKED",
                    "blocked": True,
                    "encrypted": True,
                    "error": reason,
                    "tier_counts": {**rec["tier_counts"], "BLOCKED": 1},
                    "directive_count": 1,
                }
            )
            records.append(rec)
            continue

        rec["name"] = getattr(parsed.metadata, "name", "") or path.stem
        rec["version"] = getattr(parsed.metadata, "version", "") or ""
        rec["parsed_directives"] = len(getattr(parsed, "directives", []) or [])
        rec["warnings"] = list(getattr(parsed, "parse_warnings", []) or [])

        try:
            topo = resolve_mod_order(
                [parsed], cm_dependencies_path=args.deps, resolve_inner=True
            )
            mods_for_classify = getattr(topo, "ordered_mods", None) or [parsed]
            # Pure Route C classification for the tier breakdown; Route D
            # eligibility is computed independently by the classifier.
            classified = classify_directives(
                mods_for_classify, index, enable_route_d=False
            )
        except Exception as exc:  # noqa: BLE001 - keep scanning the batch
            rec.update({"status": "ERROR", "error": f"{type(exc).__name__}: {exc}"})
            records.append(rec)
            continue

        rec["directive_count"] = len(classified)
        rec["tier_counts"] = _tier_counts(classified)
        rec["route_d_eligible"] = sum(
            1 for item in classified if getattr(item, "route_d_eligible", False)
        )
        rec["blacklist_hits"] = _blacklist_hits(classified)
        rec["unmatched_anchors"] = _unmatched_anchors(classified)
        rec["warnings"] += list(getattr(topo, "cycle_warnings", []) or []) + list(
            getattr(topo, "missing_dependencies", []) or []
        )
        records.append(rec)
        ok_parsed.append(parsed)

    # Combined load-set view: surfaces cross-mod conflicts (BL3) that cannot
    # be seen when each input is classified on its own.
    combined: dict[str, Any] | None = None
    if len(ok_parsed) > 1:
        try:
            combined_topo = resolve_mod_order(
                ok_parsed, cm_dependencies_path=args.deps, resolve_inner=True
            )
            combined_classified = classify_directives(
                combined_topo.ordered_mods, index, enable_route_d=False
            )
            combined_hits = _blacklist_hits(combined_classified)
            combined = {
                "files": len(ok_parsed),
                "order": [
                    getattr(m.metadata, "name", "") or m.metadata.file_name
                    for m in getattr(combined_topo, "ordered_mods", []) or []
                ],
                "directives": len(combined_classified),
                "tier_counts": _tier_counts(combined_classified),
                "route_d_eligible": sum(
                    1 for item in combined_classified if getattr(item, "route_d_eligible", False)
                ),
                "blacklist_hits": combined_hits,
                "cross_mod_blacklist_hits": [
                    hit
                    for hit in combined_hits
                    if any("BL3" in reason for reason in hit.get("reasons", []))
                ],
                "unmatched_anchors": _unmatched_anchors(combined_classified),
                "warnings": list(getattr(combined_topo, "cycle_warnings", []) or [])
                + list(getattr(combined_topo, "missing_dependencies", []) or []),
            }
        except Exception as exc:  # noqa: BLE001 - keep the per-mod report usable
            combined = {"error": f"{type(exc).__name__}: {exc}"}

    totals = {
        "files": len(records),
        "ok": sum(1 for r in records if r["status"] == "OK"),
        "blocked": sum(1 for r in records if r["status"] == "BLOCKED"),
        "errors": sum(1 for r in records if r["status"] == "ERROR"),
        "directives": sum(r["directive_count"] for r in records),
        "tier_counts": {
            tier.value: sum(r["tier_counts"].get(tier.value, 0) for r in records)
            for tier in Tier
        },
        "route_d_eligible": sum(r["route_d_eligible"] for r in records),
        "blacklist_hits": sum(len(r["blacklist_hits"]) for r in records),
        "unmatched_anchors": sum(len(r["unmatched_anchors"]) for r in records),
    }
    summary = {
        "tool": "kp2ml",
        "version": __version__,
        "command": "analyze",
        "html_path": str(args.html),
        "deps_path": str(args.deps) if args.deps else None,
        "input_errors": input_errors,
        "totals": totals,
        "combined": combined,
        "mods": records,
    }

    out_path = Path(args.out) if args.out else None
    want_json = bool(args.json)
    if out_path is not None and out_path.is_dir():
        out_path = out_path / ("summary.json" if want_json else "migration-report.md")
    if out_path is not None and out_path.suffix.lower() == ".json":
        want_json = True

    if out_path is None and want_json:
        print(json.dumps(summary, ensure_ascii=False, indent=2))
    else:
        _print_analyze_summary(summary)
        if out_path is not None:
            out_path.parent.mkdir(parents=True, exist_ok=True)
            if want_json:
                out_path.write_text(
                    json.dumps(summary, ensure_ascii=False, indent=2) + "\n",
                    encoding="utf-8",
                )
            else:
                out_path.write_text(
                    _render_analyze_markdown(summary), encoding="utf-8"
                )
            print(f"report written: {out_path}")

    if args.strict and (totals["blocked"] or totals["errors"]):
        return 1
    if len(files) == 1 and totals["blocked"]:
        return 1
    return 0


# ---------------------------------------------------------------------------
# convert
# ---------------------------------------------------------------------------


def cmd_convert(args: argparse.Namespace) -> int:
    index = _load_index(args.html)
    if index is None:
        return 2

    files, input_errors = _collect_inputs(args.inputs)
    for msg in input_errors:
        print(f"error: {msg}", file=sys.stderr)
    if not files or input_errors:
        return 2

    parsed_mods = []
    blocked_inputs: list[str] = []
    for path in files:
        try:
            parsed = parse_mod_file(str(path))
        except KittyEncodeError as exc:
            print(f"BLOCKED: {exc}", file=sys.stderr)
            blocked_inputs.append(str(path))
            continue
        except Exception as exc:  # noqa: BLE001 - collect all failures
            print(
                f"error: failed to parse {path}: {type(exc).__name__}: {exc}",
                file=sys.stderr,
            )
            blocked_inputs.append(str(path))
            continue
        if getattr(parsed, "is_encrypted", False):
            reason = getattr(parsed, "encryption_reason", "") or "encrypted KittyEncode mod"
            print(f"BLOCKED: encrypted KittyEncode mod '{path}': {reason}", file=sys.stderr)
            blocked_inputs.append(str(path))
            continue
        parsed_mods.append(parsed)

    if blocked_inputs or not parsed_mods:
        print(
            "error: conversion aborted (encrypted or unparseable input).",
            file=sys.stderr,
        )
        return 1

    try:
        topo = resolve_mod_order(
            parsed_mods, cm_dependencies_path=args.deps, resolve_inner=True
        )
    except Exception as exc:  # noqa: BLE001 - CLI boundary
        print(
            f"error: dependency resolution failed: {type(exc).__name__}: {exc}",
            file=sys.stderr,
        )
        return 1

    for warning in list(getattr(topo, "cycle_warnings", []) or []) + list(
        getattr(topo, "missing_dependencies", []) or []
    ):
        print(f"warning: {warning}", file=sys.stderr)

    route_d_requested = bool(args.route_d)
    route_d_available = False
    if route_d_requested:
        try:
            route_d_available = bool(is_route_d_available(args.ecosystem_zip))
        except Exception as exc:  # noqa: BLE001 - availability probe must not crash
            print(
                f"warning: Route D availability probe failed: "
                f"{type(exc).__name__}: {exc}",
                file=sys.stderr,
            )
            route_d_available = False
        if not route_d_available:
            print(
                "warning: --route-d requested but the C# KittyEcosystem oracle is "
                f"unavailable (ecosystem zip: {args.ecosystem_zip}); falling back to "
                "pure Route C output.",
                file=sys.stderr,
            )

    classified = classify_directives(
        topo.ordered_mods,
        index,
        enable_route_d=bool(route_d_requested and route_d_available),
    )

    route_d_result: RouteDResult | None = None
    if route_d_requested and route_d_available:
        try:
            route_d_result = run_route_d_diff(
                classified,
                index,
                ecosystem_zip=args.ecosystem_zip,
                timeout_sec=60,
            )
        except Exception as exc:  # noqa: BLE001 - Route D is an auxiliary coprocessor
            print(
                f"warning: Route D diff failed: {type(exc).__name__}: {exc}",
                file=sys.stderr,
            )
            route_d_result = RouteDResult(
                success=False,
                skipped_reason=f"exception: {exc}",
                errors=[str(exc)],
            )

    try:
        pkg = emit_mod_package(
            topo.ordered_mods,
            classified,
            topo,
            index,
            mod_name=args.name,
            mod_version=args.version,
            route_d_result=route_d_result,
        )
    except Exception as exc:  # noqa: BLE001 - CLI boundary
        print(f"error: emit failed: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1

    out_dir = Path(args.out)
    try:
        out_dir.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        print(
            f"error: cannot create output directory {out_dir}: {exc}",
            file=sys.stderr,
        )
        return 2

    pkg_errors = list(getattr(pkg, "errors", []) or [])
    pkg_warnings = list(getattr(pkg, "warnings", []) or [])

    report_text = getattr(pkg, "migration_report_md", "") or ""
    if not report_text:
        try:
            report_text = generate_migration_report(
                pkg.mod_name,
                classified,
                topo,
                index,
                route_d_summary=getattr(pkg, "route_d_summary", None),
            )
        except Exception:  # noqa: BLE001 - report is best-effort
            report_text = ""

    tmp_ctx: tempfile.TemporaryDirectory[str] | None = None
    staging: Path | None = None
    zip_path: Path | None = None
    pack_notes: list[str] = []
    try:
        if args.keep_dir:
            staging = out_dir / f"{_safe_name(getattr(pkg, 'mod_slug', '') or pkg.mod_name)}-staging"
            if staging.exists():
                shutil.rmtree(staging)
            staging.mkdir(parents=True, exist_ok=True)
        else:
            tmp_ctx = tempfile.TemporaryDirectory(prefix="kp2ml-convert-")
            staging = Path(tmp_ctx.name)

        write_result = write_mod_directory(pkg, staging)
        if write_result is not None:
            staging = Path(write_result)

        # The emitter may already have written the report; make sure a stale or
        # missing copy never survives in the staging directory.
        if report_text:
            (staging / "migration-report.md").write_text(report_text, encoding="utf-8")

        zip_name = f"{_safe_name(pkg.mod_name)}-v{pkg.version}.mod.zip"
        zip_target = out_dir / zip_name
        returned, notes = pack_mod_zip(
            pkg,
            staging,
            zip_path=zip_target,
            run_cot_pack_strict=not args.no_strict,
        )
        pack_notes = [str(n) for n in (notes or [])]
        returned_path = Path(returned)
        if returned_path.resolve() != zip_target.resolve():
            if returned_path.is_file():
                shutil.copy2(returned_path, zip_target)
            else:
                raise FileNotFoundError(
                    f"packager returned unexpected path: {returned_path}"
                )
        zip_path = zip_target

        if report_text:
            (out_dir / "migration-report.md").write_text(report_text, encoding="utf-8")
    except Exception as exc:  # noqa: BLE001 - CLI boundary
        print(
            f"error: packaging failed: {type(exc).__name__}: {exc}",
            file=sys.stderr,
        )
        return 1
    finally:
        if tmp_ctx is not None:
            tmp_ctx.cleanup()

    if zip_path is None or not zip_path.is_file():
        print("error: packaging produced no .mod.zip", file=sys.stderr)
        return 1

    try:
        with zipfile.ZipFile(zip_path) as zf:
            zip_files = zf.namelist()
    except Exception as exc:  # noqa: BLE001 - validate the freshly built zip
        print(f"error: built zip is unreadable: {exc}", file=sys.stderr)
        return 1

    counts = _tier_counts(classified)
    print(f"kp2ml convert -- mod: {pkg.mod_name} v{pkg.version} (slug: {pkg.mod_slug})")
    print(f"  output zip : {zip_path}")
    print(f"  files      : {len(zip_files)}")
    print(
        f"  directives : {len(classified)}  T1={counts['T1']} T2={counts['T2']} "
        f"T3={counts['T3']} BLOCKED={counts['BLOCKED']}"
    )
    if staging is not None and args.keep_dir:
        print(f"  staging dir: {staging}")
    if route_d_requested:
        if route_d_result is None:
            print("  route D    : skipped (oracle unavailable)")
        else:
            print(
                "  route D    : "
                f"success={route_d_result.success} "
                f"skipped={route_d_result.skipped_reason or '-'} "
                f"js={len(route_d_result.js_patches)} "
                f"css={len(route_d_result.css_patches)} "
                f"twee={len(route_d_result.twee_patches)} "
                f"added_passages={len(route_d_result.added_passages)} "
                f"errors={len(route_d_result.errors)}"
            )
            for err in route_d_result.errors:
                print(f"  route D error: {err}")
    for warning in pkg_warnings + pack_notes:
        print(f"  warning: {warning}")
    for error in pkg_errors:
        print(f"  error: {error}")
    return 1 if pkg_errors else 0


# ---------------------------------------------------------------------------
# verify
# ---------------------------------------------------------------------------


class _CheckLog:
    """Collects pass/fail checks for one verification tier."""

    def __init__(self, tier: str) -> None:
        self.tier = tier
        self.checks: list[dict[str, Any]] = []

    def check(self, ok: bool, label: str, detail: Any = "") -> bool:
        ok = bool(ok)
        self.checks.append({"ok": ok, "label": label, "detail": detail})
        line = f"  [{'ok  ' if ok else 'FAIL'}] {label}"
        if not ok and detail not in ("", None):
            line += f" :: {_detail_text(detail)}"
        print(line)
        return ok

    @property
    def failed(self) -> list[dict[str, Any]]:
        return [c for c in self.checks if not c["ok"]]


def _run_cmd(
    cmd: list[str], *, timeout: int = 300, cwd: Path | None = None
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        timeout=timeout,
        cwd=str(cwd) if cwd is not None else None,
    )


def _safe_extract_zip(zip_path: Path, dest: Path) -> None:
    """Extract a zip while rejecting path traversal / absolute entries."""
    dest_root = dest.resolve()
    with zipfile.ZipFile(zip_path) as zf:
        for info in zf.infolist():
            name = info.filename
            if not name or name.endswith("/"):
                continue
            rel = name.replace("\\", "/")
            target = (dest_root / rel).resolve()
            try:
                target.relative_to(dest_root)
            except ValueError as exc:
                raise ValueError(f"zip entry escapes target directory: {name!r}") from exc
            target.parent.mkdir(parents=True, exist_ok=True)
            with zf.open(info) as src, open(target, "wb") as dst:
                shutil.copyfileobj(src, dst)


def _packaged_files(stage_dir: Path, boot: dict[str, Any]) -> list[Path]:
    """Return the set of files the ModLoader would actually read from the package."""
    files: list[Path] = []
    seen: set[Path] = set()
    stage_root = stage_dir.resolve()

    def add(rel: str) -> None:
        if not rel or "\\" in rel:
            return
        candidate = (stage_dir / rel).resolve()
        try:
            candidate.relative_to(stage_root)
        except ValueError:
            return
        if candidate.is_file() and candidate not in seen:
            seen.add(candidate)
            files.append(candidate)

    add("boot.json")
    if isinstance(boot, dict):
        for key in BOOT_FILE_LIST_KEYS:
            entries = boot.get(key)
            if isinstance(entries, list):
                for entry in entries:
                    if isinstance(entry, str):
                        add(entry)
        add_dirs = boot.get("additionDir")
        if isinstance(add_dirs, list):
            for entry in add_dirs:
                if not isinstance(entry, str):
                    continue
                directory = (stage_dir / entry).resolve()
                try:
                    directory.relative_to(stage_root)
                except ValueError:
                    continue
                if not directory.is_dir():
                    continue
                for child in sorted(directory.rglob("*")):
                    if child.is_file():
                        add(child.relative_to(stage_dir).as_posix())
    return files


def _strip_leading_comments_ws(text: str) -> str:
    """Strip leading whitespace and JS comments; return remaining source."""
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        if ch.isspace():
            i += 1
        elif text.startswith("//", i):
            nl = text.find("\n", i + 2)
            i = n if nl == -1 else nl + 1
        elif text.startswith("/*", i):
            end = text.find("*/", i + 2)
            if end == -1:
                return ""
            i = end + 2
        else:
            break
    return text[i:]


def _vanilla_basenames(
    html_path: Path | None = None,
) -> tuple[frozenset[str], frozenset[str]]:
    """Return (vanilla_js_basenames, vanilla_css_basenames) for the base game."""
    if html_path is not None:
        path = Path(html_path)
        try:
            if path.is_file():
                key = (str(path.resolve()), path.stat().st_mtime)
                cached = _VANILLA_CACHE.get(key)
                if cached is not None:
                    return cached
                index = load_canonical_index(str(path))
                js = frozenset(
                    Path(str(name)).name for name in (getattr(index, "js_order", []) or [])
                )
                css = frozenset(
                    Path(str(name)).name for name in (getattr(index, "css_order", []) or [])
                )
                if js and css:
                    _VANILLA_CACHE[key] = (js, css)
                    return js, css
        except Exception:  # noqa: BLE001 - fall back to the built-in vanilla set
            pass
    return VANILLA_JS_BASENAMES, VANILLA_CSS_BASENAMES


_REGEX_VALIDATE_SCRIPT = (
    "const fs=require('fs');"
    "const items=JSON.parse(fs.readFileSync(0,'utf8'));"
    "const bad=[];"
    "for(const it of items){"
    "try{new RegExp(it.pattern,it.flags||'')}"
    "catch(e){bad.push({label:it.label,pattern:it.pattern,flags:it.flags||'',"
    "error:String(e&&e.message||e)})}"
    "}"
    "process.stdout.write(JSON.stringify(bad));"
)


def _node_validate_regexes(
    node: str, rules: list[dict[str, str]]
) -> tuple[list[dict[str, Any]], str]:
    """Validate regex patterns with Node's RegExp engine in one batched call."""
    if not rules:
        return [], ""
    try:
        cp = subprocess.run(
            [node, "--input-type=commonjs", "-e", _REGEX_VALIDATE_SCRIPT],
            input=json.dumps(rules),
            capture_output=True,
            text=True,
            timeout=60,
        )
    except Exception as exc:  # noqa: BLE001 - reported as a check failure
        return [], f"node regex validation could not run: {type(exc).__name__}: {exc}"
    if cp.returncode != 0:
        return [], (
            f"node regex validation exited {cp.returncode}: "
            f"{(cp.stderr or cp.stdout).strip()[-400:]}"
        )
    try:
        data = json.loads(cp.stdout or "[]")
    except ValueError as exc:
        return [], f"node regex validation returned non-JSON: {exc}: {cp.stdout[:200]!r}"
    if not isinstance(data, list):
        return [], f"node regex validation returned unexpected payload: {type(data).__name__}"
    return [item for item in data if isinstance(item, dict)], ""


def _node_check_file(node: str, path: Path) -> tuple[bool, str]:
    try:
        cp = _run_cmd([node, "--check", str(path)], timeout=60)
        return cp.returncode == 0, (cp.stderr or cp.stdout).strip()
    except Exception as exc:  # noqa: BLE001 - report node failures as check failures
        return False, f"{type(exc).__name__}: {exc}"


def _verify_tier1(stage_dir: Path, html_path: Path | None = None) -> _CheckLog:
    log = _CheckLog("1")

    boot: dict[str, Any] = {}
    boot_path = stage_dir / "boot.json"
    if not boot_path.is_file():
        log.check(False, "boot.json exists in package root", "missing boot.json")
    else:
        try:
            loaded = json.loads(boot_path.read_text(encoding="utf-8-sig"))
            if isinstance(loaded, dict):
                boot = loaded
            else:
                log.check(False, "boot.json parses as a JSON object", type(loaded).__name__)
        except Exception as exc:  # noqa: BLE001 - reported as a check failure
            log.check(False, "boot.json parses as JSON", f"{type(exc).__name__}: {exc}")

    # 1) cot_pack.py --check-only --strict
    if not Path(COT_PACK_SCRIPT).is_file():
        print(
            f"  warning: cot_pack.py not found at {COT_PACK_SCRIPT}; "
            "skipping external strict validation "
            f"(set {ENV_COT_PACK} or {ENV_GAME_DIR})"
        )
        log.check(
            True,
            "cot_pack.py --check-only --strict",
            "skipped: external helper not found",
        )
    else:
        try:
            cp = _run_cmd(
                [
                    sys.executable,
                    COT_PACK_SCRIPT,
                    str(stage_dir),
                    "--check-only",
                    "--strict",
                ],
                timeout=120,
            )
            if cp.stdout.strip():
                print("    " + cp.stdout.strip().replace("\n", "\n    "))
            if cp.stderr.strip():
                print("    " + cp.stderr.strip().replace("\n", "\n    "))
            log.check(
                cp.returncode == 0,
                "cot_pack.py --check-only --strict",
                (cp.stderr or cp.stdout).strip()[-600:],
            )
        except Exception as exc:  # noqa: BLE001 - reported as a check failure
            log.check(False, "cot_pack.py --check-only --strict", f"{type(exc).__name__}: {exc}")

    packaged = _packaged_files(stage_dir, boot)
    if not packaged:
        log.check(False, "Package contains files", "no files referenced by boot.json")

    # 2) zero UTF-8 BOM
    bom_hits: list[str] = []
    for path in packaged:
        try:
            with open(path, "rb") as fh:
                head = fh.read(3)
            if head == b"\xef\xbb\xbf":
                bom_hits.append(path.relative_to(stage_dir).as_posix())
        except OSError as exc:
            bom_hits.append(f"{path.name}: {exc}")
    log.check(not bom_hits, "Zero UTF-8 BOM in package files", bom_hits)

    # 3) zero host absolute path leaks
    leak_hits: list[str] = []
    for path in packaged:
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        for match in HOST_PATH_RE.finditer(text):
            start = max(0, match.start() - 40)
            end = min(len(text), match.end() + 40)
            snippet = text[start:end].replace("\n", "\\n")
            leak_hits.append(f"{path.relative_to(stage_dir).as_posix()}: ...{snippet}...")
            if len(leak_hits) >= 10:
                break
        if len(leak_hits) >= 10:
            break
    log.check(not leak_hits, "Zero host absolute path leaks", leak_hits)

    node = shutil.which("node") or "node"

    # 4) node --check on every scriptFileList file (plus inject_early safety net)
    script_list = boot.get("scriptFileList", [])
    if not isinstance(script_list, list):
        script_list = []
    script_failures: list[str] = []
    for rel in script_list:
        path = stage_dir / str(rel)
        if not path.is_file():
            script_failures.append(f"{rel}: file missing")
            continue
        ok, msg = _node_check_file(node, path)
        if not ok:
            script_failures.append(f"{rel}: {msg[-400:]}")
    log.check(
        not script_failures,
        f"node --check all scriptFileList files ({len(script_list)})",
        script_failures,
    )

    # 4b) mandatory leading ';' on scriptFileList (ASI protection)
    semi_failures: list[str] = []
    for rel in script_list:
        path = stage_dir / str(rel)
        if not path.is_file():
            semi_failures.append(f"{rel}: file missing")
            continue
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError as exc:
            semi_failures.append(f"{rel}: {exc}")
            continue
        head = _strip_leading_comments_ws(text)
        if not head.startswith(";"):
            snippet = (head or text)[:30].replace("\n", "\\n")
            semi_failures.append(
                f"{rel}: first code token after whitespace/comments must be ';' "
                f"(got {snippet!r})"
            )
    log.check(
        not semi_failures,
        f"scriptFileList mandatory leading ';' (ASI protection, {len(script_list)} file(s))",
        semi_failures,
    )

    # 4c) vanilla 75 JS / 11 CSS basename collisions
    vanilla_js, vanilla_css = _vanilla_basenames(html_path)
    js_collisions: list[str] = []
    for rel in script_list:
        base_name = Path(str(rel)).name
        if base_name in vanilla_js:
            js_collisions.append(
                f"{rel}: basename '{base_name}' collides with a vanilla JS module"
            )
    log.check(
        not js_collisions,
        f"Zero vanilla JS basename collisions in scriptFileList ({len(vanilla_js)} vanilla JS names)",
        js_collisions,
    )
    style_list = boot.get("styleFileList", [])
    if not isinstance(style_list, list):
        style_list = []
    css_collisions: list[str] = []
    for rel in style_list:
        base_name = Path(str(rel)).name
        if base_name in vanilla_css:
            css_collisions.append(
                f"{rel}: basename '{base_name}' collides with a vanilla CSS module"
            )
    log.check(
        not css_collisions,
        f"Zero vanilla CSS basename collisions in styleFileList ({len(vanilla_css)} vanilla CSS names)",
        css_collisions,
    )

    inject_list = boot.get("scriptFileList_inject_early", [])
    if not isinstance(inject_list, list):
        inject_list = []
    inject_failures: list[str] = []
    for rel in inject_list:
        path = stage_dir / str(rel)
        if not path.is_file():
            inject_failures.append(f"{rel}: file missing")
            continue
        ok, msg = _node_check_file(node, path)
        if not ok:
            inject_failures.append(f"{rel}: {msg[-400:]}")
    log.check(
        not inject_failures,
        f"node --check all scriptFileList_inject_early files ({len(inject_list)})",
        inject_failures,
    )

    # 5) earlyload / preload: byte-0 IIFE start + wrapped node --check
    for key in ("scriptFileList_earlyload", "scriptFileList_preload"):
        rels = boot.get(key, [])
        if not isinstance(rels, list):
            rels = []
        failures: list[str] = []
        wrap_dir: Path | None = None
        try:
            for rel in rels:
                path = stage_dir / str(rel)
                if not path.is_file():
                    failures.append(f"{rel}: file missing")
                    continue
                try:
                    raw = path.read_bytes()
                except OSError as exc:
                    failures.append(f"{rel}: {exc}")
                    continue
                if raw.startswith(b"\xef\xbb\xbf"):
                    failures.append(
                        f"{rel}: starts with UTF-8 BOM (must start at byte 0 with "
                        "'(() => {' or '(async () => {')"
                    )
                    continue
                text = raw.decode("utf-8", errors="replace")
                if not IIFE_START_RE.match(text):
                    snippet = text[:40].replace("\n", "\\n")
                    failures.append(
                        f"{rel}: must start at byte 0 with '(() => {{' or "
                        f"'(async () => {{'; got {snippet!r}"
                    )
                    continue
                wrapped = f"(async () => {{return {text}\n}})()"
                if wrap_dir is None:
                    wrap_dir = Path(tempfile.mkdtemp(prefix="kp2ml-wrap-"))
                tmp_file = wrap_dir / (Path(str(rel)).name + ".wrapped.js")
                tmp_file.write_text(wrapped, encoding="utf-8")
                ok, msg = _node_check_file(node, tmp_file)
                if not ok:
                    failures.append(
                        f"{rel}: wrapped JsPreloader node --check failed: {msg[-400:]}"
                    )
        finally:
            if wrap_dir is not None:
                shutil.rmtree(wrap_dir, ignore_errors=True)
        log.check(
            not failures,
            f"{key}: byte-0 IIFE start + JsPreloader wrapped node --check ({len(rels)})",
            failures,
        )

    # 6) forbidden addons
    addons = boot.get("addonPlugin", [])
    if not isinstance(addons, list):
        addons = []
    forbidden_hits: list[str] = []
    for idx, addon in enumerate(addons):
        if not isinstance(addon, dict):
            continue
        for field in ("modName", "addonName"):
            value = addon.get(field)
            if isinstance(value, str) and value in FORBIDDEN_ADDONS:
                forbidden_hits.append(f"addonPlugin[{idx}].{field} = {value}")
    log.check(
        not forbidden_hits,
        "Zero forbidden addons (TweePrefixPostfixAddon / ModuleCssReplacer)",
        forbidden_hits,
    )

    # 7) TweeReplacer falsy replace entries
    falsy_hits: list[str] = []

    def _walk_falsy_replace(value: Any, path: str) -> None:
        if isinstance(value, dict):
            if "replace" in value and (value["replace"] == "" or value["replace"] is None):
                falsy_hits.append(
                    f"{path} (passage={value.get('passage', '?')!r}) has falsy "
                    f"replace={value['replace']!r}"
                )
            for key, child in value.items():
                _walk_falsy_replace(child, f"{path}.{key}")
        elif isinstance(value, list):
            for idx, child in enumerate(value):
                _walk_falsy_replace(child, f"{path}[{idx}]")

    for idx, addon in enumerate(addons):
        if isinstance(addon, dict) and addon.get("modName") == "TweeReplacer":
            _walk_falsy_replace(addon.get("params", []), f"addonPlugin[{idx}].params")
    log.check(
        not falsy_hits,
        'TweeReplacer has zero replace: "" falsy entries',
        falsy_hits,
    )

    # 8) TweeReplacer findRegex syntax validation (batched in Node)
    regex_rules: list[dict[str, str]] = []

    def _collect_regex_rules(value: Any, path: str) -> None:
        if isinstance(value, dict):
            if "findRegex" in value and isinstance(value.get("findRegex"), str):
                flags = value.get("regexFlag", "")
                regex_rules.append(
                    {
                        "pattern": value["findRegex"],
                        "flags": (
                            flags
                            if isinstance(flags, str)
                            else ("" if flags is None else str(flags))
                        ),
                        "label": f"{path} (passage={value.get('passage', '?')!r})",
                    }
                )
            for key, child in value.items():
                _collect_regex_rules(child, f"{path}.{key}")
        elif isinstance(value, list):
            for idx, child in enumerate(value):
                _collect_regex_rules(child, f"{path}[{idx}]")

    for idx, addon in enumerate(addons):
        if isinstance(addon, dict) and addon.get("modName") == "TweeReplacer":
            _collect_regex_rules(addon.get("params", []), f"addonPlugin[{idx}].params")

    if regex_rules:
        bad_regexes, regex_error = _node_validate_regexes(node, regex_rules)
        log.check(
            not bad_regexes and not regex_error,
            f"TweeReplacer findRegex syntax valid ({len(regex_rules)} regex rule(s) via node RegExp)",
            regex_error or bad_regexes,
        )
    else:
        log.check(True, "TweeReplacer findRegex syntax valid (0 regex rules)")

    return log


def _verify_tier2(stage_dir: Path) -> _CheckLog:
    log = _CheckLog("2")
    script = TIER2_TEST_SCRIPT
    if not script.is_file():
        log.check(False, "tests/test_tier2_runtime.mjs exists", str(script))
        return log
    node = shutil.which("node") or "node"
    try:
        cp = _run_cmd(
            [node, str(script), "--mod-dir", str(stage_dir)],
            timeout=300,
            cwd=PACKAGE_ROOT,
        )
        if cp.stdout:
            print(cp.stdout.rstrip())
        if cp.stderr:
            print(cp.stderr.rstrip())
        log.check(
            cp.returncode == 0,
            "Tier 2 runtime suite (tests/test_tier2_runtime.mjs --mod-dir ...)",
            (cp.stderr or cp.stdout).strip()[-800:],
        )
    except Exception as exc:  # noqa: BLE001 - reported as a check failure
        log.check(False, "Tier 2 runtime suite", f"{type(exc).__name__}: {exc}")
    return log


def _verify_tier3(
    stage_dir: Path,
    html_path: Path,
    zip_path: Path | None,
    args: argparse.Namespace,
) -> _CheckLog:
    log = _CheckLog("3")
    if not html_path.is_file():
        log.check(False, "Real CoT ModLoader HTML exists", str(html_path))
        return log

    node = shutil.which("node") or "node"
    zip_to_use = zip_path
    tmp_pack_dir: Path | None = None
    try:
        if zip_to_use is None:
            tmp_pack_dir = Path(tempfile.mkdtemp(prefix="kp2ml-tier3-"))
            zip_to_use = tmp_pack_dir / "target.mod.zip"
            cp = _run_cmd(
                [
                    sys.executable,
                    COT_PACK_SCRIPT,
                    str(stage_dir),
                    "-o",
                    str(zip_to_use),
                ],
                timeout=120,
            )
            if cp.returncode != 0 or not zip_to_use.is_file():
                log.check(
                    False,
                    "Build target zip for Tier 3",
                    (cp.stderr or cp.stdout).strip()[-600:],
                )
                return log

        boot_name = ""
        boot_path = stage_dir / "boot.json"
        if boot_path.is_file():
            try:
                loaded = json.loads(boot_path.read_text(encoding="utf-8-sig"))
                if isinstance(loaded, dict):
                    boot_name = str(loaded.get("name", "")).strip()
            except Exception:  # noqa: BLE001 - Tier 1 already validated boot.json
                boot_name = ""

        cmd = [
            node,
            COT_SMOKE_SCRIPT,
            "--game",
            str(html_path),
            "--zip",
            str(zip_to_use),
        ]
        expects: list[str] = []
        asserts: list[str] = []

        if args.with_coexistence:
            base = html_path.parent
            who_zip = base / WHO_IS_HERE_ZIP
            i18n_zip = base / MOD_I18N_ZIP
            missing = [str(p) for p in (who_zip, i18n_zip) if not p.is_file()]
            if missing:
                log.check(False, "Coexistence zips present (WhoIsHere + ModI18N)", missing)
                return log
            # Same order as the ecosystem coexistence recipe: WhoIsHere first
            # (ASI hazard), then ModI18N (Chinese localization), then target.
            cmd += ["--zip", str(who_zip), "--zip", str(i18n_zip)]
            expects = ["WhoIsHere", "ModI18N"]
            asserts = [
                "Boolean(window.modI18N && typeof window.modI18N.readZipStream === 'function')",
                "Boolean(window.modSC2DataManager && window.modSC2DataManager.getLanguageManager && window.modSC2DataManager.getLanguageManager().mainLanguage === 'zh')",
                "Boolean(window.modLoaderGui && window.modLoaderGui.modLoadSwitch && typeof window.modLoaderGui.modLoadSwitch.isSafeModeOn === 'function' && !window.modLoaderGui.modLoadSwitch.isSafeModeOn())",
            ]

        if boot_name and boot_name not in expects:
            expects.append(boot_name)
        for name in args.expect_mod or []:
            if name not in expects:
                expects.append(name)
        asserts.extend(args.asserts or [])

        for name in expects:
            cmd += ["--expect-mod", name]
        for expr in asserts:
            cmd += ["--assert", expr]

        print(
            f"  running cot_smoke_check.mjs ({len(expects)} expect-mod, "
            f"{len(asserts)} assert)"
            + (" with WhoIsHere + ModI18N coexistence" if args.with_coexistence else "")
        )
        try:
            cp = _run_cmd(cmd, timeout=args.smoke_timeout)
        except subprocess.TimeoutExpired:
            log.check(
                False,
                "cot_smoke_check.mjs",
                f"timed out after {args.smoke_timeout}s",
            )
            return log
        if cp.stdout:
            print(cp.stdout.rstrip())
        if cp.stderr:
            print(cp.stderr.rstrip())
        log.check(
            cp.returncode == 0,
            "cot_smoke_check.mjs"
            + (" (with WhoIsHere + ModI18N coexistence)" if args.with_coexistence else ""),
            (cp.stderr or cp.stdout).strip()[-800:],
        )
    except Exception as exc:  # noqa: BLE001 - reported as a check failure
        log.check(False, "Tier 3 smoke check", f"{type(exc).__name__}: {exc}")
    finally:
        if tmp_pack_dir is not None:
            shutil.rmtree(tmp_pack_dir, ignore_errors=True)
    return log


def cmd_verify(args: argparse.Namespace) -> int:
    target = Path(args.target)
    if not target.exists():
        print(f"error: target not found: {target}", file=sys.stderr)
        return 2

    html_path = Path(args.html).resolve()
    selected = {"1", "2", "3"} if args.tier == "all" else {args.tier}

    tmp_ctx: tempfile.TemporaryDirectory[str] | None = None
    stage_dir: Path | None = None
    zip_for_tier3: Path | None = None
    try:
        if target.is_dir():
            stage_dir = target.resolve()
        elif target.is_file() and target.suffix.lower() == ".zip":
            tmp_ctx = tempfile.TemporaryDirectory(prefix="kp2ml-verify-")
            stage_dir = Path(tmp_ctx.name)
            try:
                _safe_extract_zip(target, stage_dir)
            except Exception as exc:  # noqa: BLE001 - CLI boundary
                print(f"error: cannot unpack {target}: {exc}", file=sys.stderr)
                return 2
            zip_for_tier3 = target.resolve()
        else:
            print(
                f"error: target must be a directory or .zip archive: {target}",
                file=sys.stderr,
            )
            return 2

        logs: list[_CheckLog] = []
        if "1" in selected:
            print("\n== Tier 1: static validation & packaging ==")
            logs.append(_verify_tier1(stage_dir, html_path))
        if "2" in selected:
            print("\n== Tier 2: runtime / jsdom-style unit tests ==")
            logs.append(_verify_tier2(stage_dir))
        if "3" in selected:
            print("\n== Tier 3: real-game smoke check ==")
            logs.append(_verify_tier3(stage_dir, html_path, zip_for_tier3, args))

        total = sum(len(log.checks) for log in logs)
        failed = sum(len(log.failed) for log in logs)
        print("\n== Summary ==")
        for log in logs:
            passed = len(log.checks) - len(log.failed)
            print(f"  Tier {log.tier}: {passed}/{len(log.checks)} checks passed")
        print(
            f"  TOTAL: {total - failed}/{total} checks passed -- "
            f"{'PASS' if failed == 0 else 'FAIL'}"
        )
        return 0 if failed == 0 else 1
    finally:
        if tmp_ctx is not None:
            tmp_ctx.cleanup()


# ---------------------------------------------------------------------------
# Argument parser
# ---------------------------------------------------------------------------


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="kp2ml",
        description=(
            "Convert KittyPatcher / KittyEcosystem v1 .mod files into CoT "
            "ModLoader .mod.zip packages."
        ),
    )
    parser.add_argument(
        "--version", action="version", version=f"kp2ml {__version__}"
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_analyze = sub.add_parser(
        "analyze",
        help="Report tiers, Route D eligibility/blacklists and unmatched anchors",
    )
    p_analyze.add_argument(
        "inputs", nargs="+", help=".mod/.kdiff/.patch files or directories"
    )
    p_analyze.add_argument(
        "--html", default=DEFAULT_COT_HTML, help="Base CoT ModLoader HTML"
    )
    p_analyze.add_argument(
        "--deps", default=None, help="cm_dependencies.json or load-order config"
    )
    p_analyze.add_argument(
        "--out",
        default=None,
        help="Write a markdown report (or JSON with --json) to this path",
    )
    p_analyze.add_argument(
        "--json", action="store_true", help="Print/write a JSON summary"
    )
    p_analyze.add_argument(
        "--strict",
        action="store_true",
        help="Exit non-zero if any input is BLOCKED or fails to parse",
    )
    p_analyze.set_defaults(func=cmd_analyze)

    p_convert = sub.add_parser(
        "convert", help="Compile one or more .mod files into a .mod.zip"
    )
    p_convert.add_argument(
        "inputs", nargs="+", help=".mod/.kdiff/.patch files or directories"
    )
    p_convert.add_argument("--out", required=True, help="Output directory")
    p_convert.add_argument("--html", default=DEFAULT_COT_HTML)
    p_convert.add_argument("--deps", default=None)
    p_convert.add_argument("--name", default=None, help="Override boot.json mod name")
    p_convert.add_argument(
        "--version", default=None, help="Override boot.json mod version"
    )
    p_convert.add_argument(
        "--route-d",
        action="store_true",
        help="Enable gated Route D (C# oracle diff) for whitelisted anchors",
    )
    p_convert.add_argument(
        "--ecosystem-zip", default=DEFAULT_ECOSYSTEM_LINUX_ZIP
    )
    p_convert.add_argument(
        "--no-strict",
        action="store_true",
        help="Do not pass --strict / warning-as-error to packaging validation",
    )
    p_convert.add_argument(
        "--keep-dir",
        action="store_true",
        help="Keep the staging directory under --out",
    )
    p_convert.set_defaults(func=cmd_convert)

    p_verify = sub.add_parser(
        "verify", help="Run Tier 1/2/3 verification on a package dir or .mod.zip"
    )
    p_verify.add_argument("target", help="Unpacked mod directory or .mod.zip")
    p_verify.add_argument("--html", default=DEFAULT_COT_HTML)
    p_verify.add_argument(
        "--tier", choices=("1", "2", "3", "all"), default="all"
    )
    p_verify.add_argument(
        "--with-coexistence",
        action="store_true",
        help="Tier 3: also inject WhoIsHere + ModI18N and assert coexistence",
    )
    p_verify.add_argument(
        "--expect-mod", action="append", default=[], metavar="NAME"
    )
    p_verify.add_argument(
        "--assert", dest="asserts", action="append", default=[], metavar="EXPR"
    )
    p_verify.add_argument(
        "--smoke-timeout",
        type=int,
        default=180,
        help="Tier 3 smoke check timeout in seconds (default: 180)",
    )
    p_verify.set_defaults(func=cmd_verify)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.func(args))
    except KeyboardInterrupt:
        print("interrupted", file=sys.stderr)
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
