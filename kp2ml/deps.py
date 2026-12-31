# SPDX-License-Identifier: LicenseRef-MITNC-1.1
# Rights-Reserved: TDM reserved under EU 2019/790 Art. 4(3), subject to LICENSE
"""Dependency ordering and inner-replacement resolution for parsed mods.

Load order precedence (highest first):
  1. Explicit ``load_order`` list
  2. Dependency graph (Kahn topological sort; sidecar ``<stem>.json`` next to
     the ``.mod`` overrides ``cm_dependencies_path``; ``?`` marks optional deps)
     tie-broken by ``(priority, stem.lower())``
  3. ``# Priority: N`` header (default 1000)
  4. Stem alphabetical (case-insensitive)
"""

from __future__ import annotations

import heapq
import json
from pathlib import Path
from typing import Any

from .models import ParsedMod, TopoOrderResult

_MOD_EXTS = (".mod", ".kdiff", ".patch", ".zip")


def _dep_stem(name: str) -> str:
    s = str(name).strip().replace("\\", "/").rsplit("/", 1)[-1].lower()
    for ext in _MOD_EXTS:
        if s.endswith(ext):
            s = s[: -len(ext)]
            break
    return s


def _load_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return None


def _normalize_dep_list(raw: Any) -> list[str]:
    if isinstance(raw, list):
        return [str(x) for x in raw if str(x).strip()]
    if isinstance(raw, str) and raw.strip():
        return [raw.strip()]
    return []


def _load_global_registry(
    cm_dependencies_path: str | Path | None,
    notes: list[str],
) -> dict[str, list[str]]:
    if cm_dependencies_path is None:
        return {}
    path = Path(cm_dependencies_path)
    if not path.exists():
        notes.append(f"cm_dependencies path not found: {path}")
        return {}
    data = _load_json(path)
    if not isinstance(data, dict):
        notes.append(f"cm_dependencies file is not a JSON object: {path}")
        return {}
    registry: dict[str, list[str]] = {}
    for key, value in data.items():
        if isinstance(value, (list, str)):
            registry[_dep_stem(key)] = _normalize_dep_list(value)
    return registry


def _load_sidecar(
    mod: ParsedMod,
    global_registry: dict[str, list[str]],
    notes: list[str],
) -> list[str]:
    file_path = mod.metadata.file_path
    stem = _dep_stem(mod.metadata.stem)
    try:
        path = Path(file_path)
        if path.exists():
            sidecar = path.with_suffix(".json")
            if sidecar.exists():
                data = _load_json(sidecar)
                if isinstance(data, dict):
                    return _normalize_dep_list(data.get("dependencies", []))
                if isinstance(data, list):
                    return _normalize_dep_list(data)
                notes.append(f"Invalid sidecar JSON for {path.name}: {sidecar}")
                # Mirror KittyPatcher: a present-but-broken sidecar does not
                # silently fall through to the global registry.
                return []
    except (OSError, ValueError):
        pass
    return list(global_registry.get(stem, []))


def resolve_mod_order(
    parsed_mods: list[ParsedMod],
    *,
    cm_dependencies_path: str | Path | None = None,
    load_order: list[str] | None = None,
    resolve_inner: bool = True,
) -> TopoOrderResult:
    """Order mods and resolve inner replacements.

    The input list is not reordered; ``ordered_mods`` in the result carries the
    derived order.  Inner replacement resolution mutates the earlier host
    directive's ``replace`` payload and removes absorbed ``replace`` directives.
    """
    notes: list[str] = []
    cycle_warnings: list[str] = []
    missing_dependencies: list[str] = []

    # ---- Node index (lower-case stem -> ParsedMod) ----
    by_key: dict[str, ParsedMod] = {}
    for mod in parsed_mods:
        key = _dep_stem(mod.metadata.stem)
        if key in by_key:
            notes.append(
                f"Duplicate mod stem {key!r}; keeping first occurrence "
                f"({by_key[key].metadata.file_name}) and ignoring "
                f"{mod.metadata.file_name}"
            )
            continue
        by_key[key] = mod

    keys = list(by_key.keys())
    priorities = {k: int(by_key[k].metadata.priority) for k in keys}

    # ---- Dependency graph ----
    global_registry = _load_global_registry(cm_dependencies_path, notes)
    predecessors: dict[str, set[str]] = {k: set() for k in keys}
    successors: dict[str, list[str]] = {k: [] for k in keys}

    for key in keys:
        mod = by_key[key]
        raw_deps = _load_sidecar(mod, global_registry, notes)
        for raw in raw_deps:
            raw = str(raw).strip()
            if not raw:
                continue
            optional = raw.startswith("?")
            dep = _dep_stem(raw.lstrip("?"))
            if not dep:
                continue
            if dep not in by_key:
                if not optional:
                    missing_dependencies.append(
                        f"{mod.metadata.file_name}: missing dependency {dep!r}"
                    )
                continue
            if dep in predecessors[key]:
                continue
            predecessors[key].add(dep)
            successors[dep].append(key)

    # ---- Kahn topological sort with (priority, stem.lower()) tie-break ----
    indegree = {k: len(predecessors[k]) for k in keys}
    ready: list[tuple[int, str]] = [
        (priorities[k], k.lower()) for k in keys if indegree[k] == 0
    ]
    heapq.heapify(ready)
    graph_order: list[str] = []

    while ready:
        _, key = heapq.heappop(ready)
        graph_order.append(key)
        for succ in sorted(successors[key]):
            indegree[succ] -= 1
            if indegree[succ] == 0:
                heapq.heappush(ready, (priorities[succ], succ.lower()))

    ordered_set = set(graph_order)
    remaining = [k for k in keys if k not in ordered_set]
    if remaining:
        remaining.sort(key=lambda k: (priorities[k], k.lower()))
        cycle_warnings.append(
            "Circular dependencies detected among: "
            + ", ".join(by_key[k].metadata.file_name for k in remaining)
            + " -- appended deterministically in (priority, name) order"
        )
        graph_order.extend(remaining)

    # ---- Explicit load_order merge (relative order of listed mods wins) ----
    order = list(graph_order)
    if load_order:
        pinned: list[str] = []
        name_to_key = {
            mod.metadata.name.strip().lower(): key
            for key, mod in by_key.items()
            if mod.metadata.name.strip()
        }
        for entry in load_order:
            key = _dep_stem(entry)
            if key not in by_key:
                key = name_to_key.get(str(entry).strip().lower(), key)
            if key in by_key and key not in pinned:
                pinned.append(key)
            else:
                notes.append(f"load_order entry not found (or duplicate): {entry!r}")

        if pinned:
            pinned_set = set(pinned)
            free = [k for k in graph_order if k not in pinned_set]
            graph_pos = {k: i for i, k in enumerate(graph_order)}
            config_rank = {k: i for i, k in enumerate(pinned)}

            # Warn when explicit order contradicts a declared dependency.
            for child in pinned:
                for pred in predecessors[child]:
                    if pred in config_rank and config_rank[pred] > config_rank[child]:
                        notes.append(
                            f"load_order places {by_key[child].metadata.file_name} "
                            f"before its dependency {by_key[pred].metadata.file_name} "
                            "(explicit override honoured)"
                        )

            merged: list[str] = []
            pi = fi = 0
            while pi < len(pinned) or fi < len(free):
                if pi >= len(pinned):
                    merged.append(free[fi])
                    fi += 1
                elif fi >= len(free):
                    merged.append(pinned[pi])
                    pi += 1
                elif graph_pos[pinned[pi]] <= graph_pos[free[fi]]:
                    merged.append(pinned[pi])
                    pi += 1
                else:
                    merged.append(free[fi])
                    fi += 1
            order = merged

    ordered_mods = [by_key[k] for k in order]

    # ---- Inner replacement resolution (intra-mod and cross-mod) ----
    inner_applied = 0
    if resolve_inner:
        for _round in range(20):
            flat: list[tuple[ParsedMod, object]] = []
            for mod in ordered_mods:
                for directive in mod.directives:
                    flat.append((mod, directive))

            active_ids = {id(d) for _, d in flat}
            applied_this_round = 0

            for idx, (mod, directive) in enumerate(flat):
                if id(directive) not in active_ids:
                    continue
                if directive.kind not in ("replace", "legacy_replace"):
                    continue
                find_text = directive.find
                if not find_text:
                    continue
                # Search earlier payloads, most recent first.
                for host_idx in range(idx - 1, -1, -1):
                    host_mod, host = flat[host_idx]
                    if id(host) not in active_ids:
                        continue
                    host_payload = getattr(host, "replace", "")
                    if not host_payload or find_text not in host_payload:
                        continue
                    host.replace = host_payload.replace(
                        find_text, directive.replace, 1
                    )
                    inner_applied += 1
                    applied_this_round += 1
                    notes.append(
                        f"Inner replacement applied: "
                        f"{mod.metadata.file_name}:{directive.line_no} "
                        f"({directive.kind}) -> "
                        f"{host_mod.metadata.file_name}:{host.line_no} "
                        f"({host.kind})"
                    )
                    # Absorb the matcher: remove it from its mod's list.
                    for pos, candidate in enumerate(mod.directives):
                        if candidate is directive:
                            del mod.directives[pos]
                            break
                    active_ids.discard(id(directive))
                    break

            if applied_this_round == 0:
                break

    return TopoOrderResult(
        ordered_mods=ordered_mods,
        cycle_warnings=cycle_warnings,
        missing_dependencies=missing_dependencies,
        inner_replacements_applied=inner_applied,
        resolution_notes=notes,
    )
