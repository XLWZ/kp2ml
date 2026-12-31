# SPDX-License-Identifier: LicenseRef-MITNC-1.1
# Rights-Reserved: TDM reserved under EU 2019/790 Art. 4(3), subject to LICENSE
"""Packaging helpers for kp2ml: write a mod directory and deterministic zip."""

from __future__ import annotations

import json
import re
import subprocess
import sys
import zipfile
from pathlib import Path

from .models import COT_PACK_SCRIPT, EmittedPackage

FIXED_ZIP_TIME = (2020, 1, 1, 0, 0, 0)


def _normalize_content(text: str) -> str:
    if text is None:
        return ""
    if text.startswith("\ufeff"):
        text = text.lstrip("\ufeff")
    return text.replace("\r\n", "\n").replace("\r", "\n")


def _validate_rel_path(rel: str) -> str:
    if not isinstance(rel, str) or not rel.strip():
        raise ValueError(f"invalid package file path: {rel!r}")
    if "\\" in rel:
        raise ValueError(f"package path must use forward slashes: {rel!r}")
    if rel.startswith("/") or re.match(r"^[A-Za-z]:", rel):
        raise ValueError(f"package path must be relative: {rel!r}")
    parts = rel.split("/")
    if any(part in ("", ".", "..") for part in parts):
        raise ValueError(f"package path is not normalized: {rel!r}")
    return rel


def write_mod_directory(pkg: EmittedPackage, out_dir: str | Path) -> Path:
    """Write boot.json and every package file as UTF-8 (no BOM) with LF endings."""
    root = Path(out_dir)
    root.mkdir(parents=True, exist_ok=True)

    for rel, content in (pkg.files or {}).items():
        if rel == "boot.json":
            continue
        safe_rel = _validate_rel_path(rel)
        target = root / safe_rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(
            _normalize_content(content), encoding="utf-8", newline="\n"
        )

    boot_text = json.dumps(pkg.boot_json or {}, ensure_ascii=False, indent=2) + "\n"
    (root / "boot.json").write_text(
        _normalize_content(boot_text), encoding="utf-8", newline="\n"
    )
    return root


def _safe_stem(name: str) -> str:
    cleaned = re.sub(r"[^0-9A-Za-z._-]+", "-", (name or "").strip()).strip("-")
    return cleaned or "kp-mod"


def _run_cot_pack_strict(root: Path) -> list[str]:
    script = Path(COT_PACK_SCRIPT)
    if not script.is_file():
        return [
            "cot_pack.py not found at "
            f"{script}; skipped external --check-only --strict validation "
            "(set KP2ML_COT_PACK or KP2ML_GAME_DIR to enable it)"
        ]
    cmd = [
        sys.executable,
        str(script),
        str(root),
        "--check-only",
        "--strict",
    ]
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=180,
            check=False,
        )
    except Exception as exc:  # noqa: BLE001
        raise RuntimeError(
            f"cot_pack.py --check-only --strict could not be executed: "
            f"{type(exc).__name__}: {exc}"
        ) from exc
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or "").strip()
        raise RuntimeError(
            "cot_pack.py --check-only --strict failed "
            f"(exit {proc.returncode}):\n{detail}"
        )
    warnings = [
        line.strip()
        for line in (proc.stderr or "").splitlines()
        if line.strip()
    ]
    return warnings


def pack_mod_zip(
    pkg: EmittedPackage,
    out_dir: str | Path,
    *,
    zip_path: str | Path | None = None,
    run_cot_pack_strict: bool = True,
) -> tuple[Path, list[str]]:
    """Write the mod directory and build a deterministic Deflate ``.mod.zip``.

    Returns ``(zip_path, notes)`` where ``notes`` contains any cot_pack warnings
    (normally empty because ``--strict`` treats warnings as errors).
    """
    root = write_mod_directory(pkg, out_dir)

    notes: list[str] = []
    if run_cot_pack_strict:
        notes = _run_cot_pack_strict(root)

    if zip_path is None:
        target = root / "dist" / f"{_safe_stem(pkg.mod_name)}-v{pkg.version}.mod.zip"
    else:
        target = Path(zip_path)
    target.parent.mkdir(parents=True, exist_ok=True)

    # Deterministic member order: boot.json first, then sorted package files.
    members: list[str] = ["boot.json"]
    for rel in sorted((pkg.files or {}).keys()):
        if rel == "boot.json":
            continue
        members.append(_validate_rel_path(rel))

    with zipfile.ZipFile(target, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for rel in members:
            source = root / rel
            if not source.is_file():
                raise FileNotFoundError(
                    f"packaging error: expected member {rel!r} was not written to {root}"
                )
            info = zipfile.ZipInfo(rel, date_time=FIXED_ZIP_TIME)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o644 << 16
            data = source.read_bytes()
            if data.startswith(b"\xef\xbb\xbf"):
                data = data[3:]
            zf.writestr(info, data)

    with zipfile.ZipFile(target) as zf:
        bad = zf.testzip()
        if bad is not None:
            raise RuntimeError(f"packaging error: corrupt zip entry {bad!r}")
        names = zf.namelist()
        if "boot.json" not in names:
            raise RuntimeError("packaging error: boot.json missing from zip root")

    return target, notes
