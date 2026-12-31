#!/usr/bin/env python3
# SPDX-License-Identifier: LicenseRef-MITNC-1.1
# Rights-Reserved: TDM reserved under EU 2019/790 Art. 4(3), subject to LICENSE
"""Run the kp2ml test tiers.

* Tier 1 -- all Python unittest files under ``tests/`` (including the CLI E2E
  suite ``test_e2e_cli.py``).
* Tier 2 -- ``tests/test_tier2_runtime.mjs`` (Node 22+, zero install).
* Tier 3 (``--tier3``) -- real-game Chromium smoke checks with ``WhoIsHere`` +
  ``ModI18N`` coexistence for the synthetic full-feature mod and every
  standalone ``.mod`` file under ``kitty-mods/``.

Usage::

    python3 tests/run_all_tests.py           # Tier 1 + Tier 2
    python3 tests/run_all_tests.py --tier3   # + real-game coexistence smoke
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from kp2ml.models import (  # noqa: E402
    COT_SMOKE_SCRIPT,
    DEFAULT_COT_HTML,
    KITTY_MODS_DIR,
)

TESTS_DIR = ROOT / "tests"
TIER2_SCRIPT = TESTS_DIR / "test_tier2_runtime.mjs"

COEXISTENCE_ZIPS = (
    "WhoIsHere-1.0.0.mod.zip",
    "ModI18N-0.8.5e-chs-1.0.0.mod.zip",
)
COEXISTENCE_ASSERTS = (
    "Boolean(window.modI18N && typeof window.modI18N.readZipStream === 'function')",
    "Boolean(window.modSC2DataManager && window.modSC2DataManager.getLanguageManager "
    "&& window.modSC2DataManager.getLanguageManager().mainLanguage === 'zh')",
    "Boolean(window.modLoaderGui && window.modLoaderGui.modLoadSwitch "
    "&& typeof window.modLoaderGui.modLoadSwitch.isSafeModeOn === 'function' "
    "&& !window.modLoaderGui.modLoadSwitch.isSafeModeOn())",
)

MOD_SUFFIXES = (".mod", ".kdiff", ".patch")

# Strong runtime assertions for the synthetic full-feature fixture (Tier 3).
SYNTHETIC_FULL_FEATURE_ASSERTS = (
    "Boolean(window.__kp2mlFullFeatureMarker)",
    "typeof setup.Pregnancy.is_pregnant({}) === 'boolean' && window.__kp2mlHookAround >= 1",
    "Boolean(window.Story && window.Story.has('KP2MLClonedPassage'))",
    "Boolean(window.Story && window.Story.get('PassageFooter').tags.includes('kp2mltag')"
    " && window.Story.get('PassageFooter').tags.includes('kp2mlver')"
    " && window.Story.get('PassageFooter').tags.includes('kp2mlmod'))",
)


# ---------------------------------------------------------------------------
# Tier 1
# ---------------------------------------------------------------------------


def run_tier1() -> bool:
    print("=" * 72)
    print("Tier 1: Python unit tests (unittest discover under tests/)")
    print("=" * 72)
    suite = unittest.defaultTestLoader.discover(
        start_dir=str(TESTS_DIR),
        pattern="test_*.py",
        top_level_dir=str(ROOT),
    )
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    return result.wasSuccessful()


# ---------------------------------------------------------------------------
# Tier 2
# ---------------------------------------------------------------------------


def run_tier2() -> bool:
    print("\n" + "=" * 72)
    print("Tier 2: tests/test_tier2_runtime.mjs")
    print("=" * 72)
    node = shutil.which("node")
    if not node:
        print("FAIL: node not found in PATH (Node 22+ is required)")
        return False
    if not TIER2_SCRIPT.is_file():
        print(f"FAIL: missing {TIER2_SCRIPT}")
        return False
    cp = subprocess.run([node, str(TIER2_SCRIPT)], cwd=str(ROOT))
    return cp.returncode == 0


# ---------------------------------------------------------------------------
# Tier 3
# ---------------------------------------------------------------------------


def _run_cli(args: list[str], timeout: int = 240) -> subprocess.CompletedProcess[str]:
    env = os.environ.copy()
    existing = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = str(ROOT) + (os.pathsep + existing if existing else "")
    return subprocess.run(
        [sys.executable, "-m", "kp2ml", *args],
        cwd=str(ROOT),
        env=env,
        capture_output=True,
        text=True,
        timeout=timeout,
    )


def _zip_boot_name(zip_path: Path) -> str:
    with zipfile.ZipFile(zip_path) as zf:
        boot = json.loads(zf.read("boot.json").decode("utf-8-sig"))
    return str(boot.get("name", "")).strip()


def _run_smoke(
    zip_path: Path, expect_mod: str, extra_asserts: list[str] | None = None
) -> tuple[bool, str]:
    base = Path(DEFAULT_COT_HTML).resolve().parent
    who_zip = base / COEXISTENCE_ZIPS[0]
    i18n_zip = base / COEXISTENCE_ZIPS[1]
    node = shutil.which("node") or "node"
    cmd = [
        node,
        COT_SMOKE_SCRIPT,
        "--game",
        DEFAULT_COT_HTML,
        "--zip",
        str(who_zip),
        "--zip",
        str(i18n_zip),
        "--zip",
        str(zip_path),
        "--expect-mod",
        "WhoIsHere",
        "--expect-mod",
        "ModI18N",
        "--expect-mod",
        expect_mod,
        "--timeout",
        "45000",
    ]
    for expr in list(COEXISTENCE_ASSERTS) + list(extra_asserts or []):
        cmd += ["--assert", expr]
    try:
        cp = subprocess.run(cmd, capture_output=True, text=True, timeout=240)
    except subprocess.TimeoutExpired:
        return False, "timed out after 240s"
    print(cp.stdout.rstrip())
    if cp.stderr.strip():
        print(cp.stderr.rstrip(), file=sys.stderr)
    return cp.returncode == 0, (cp.stderr or cp.stdout).strip()[-600:]


def _safe_stem(name: str) -> str:
    return "".join(ch if ch.isalnum() or ch in "-_." else "_" for ch in name) or "mod"


DEFAULT_TIER3_REAL_MODS = (
    "m-mod-WhoisNearby-v0.7.mod",
    "Night&Garment V0.1.4.mod",
    "restore_noncon_v0.1.5.4f.mod",
)


def run_tier3(all_real: bool = False) -> bool:
    print("\n" + "=" * 72)
    print("Tier 3: real-game smoke checks (WhoIsHere + ModI18N coexistence)")
    print("=" * 72)
    game_html = Path(DEFAULT_COT_HTML)
    if not game_html.is_file():
        print(
            f"FAIL: base game HTML not found: {game_html} "
            "(set KP2ML_COT_HTML or KP2ML_GAME_DIR)"
        )
        return False
    if not Path(COT_SMOKE_SCRIPT).is_file():
        print(
            f"FAIL: cot_smoke_check.mjs not found: {COT_SMOKE_SCRIPT} "
            "(set KP2ML_COT_SMOKE or KP2ML_GAME_DIR)"
        )
        return False
    base = game_html.resolve().parent
    missing = [name for name in COEXISTENCE_ZIPS if not (base / name).is_file()]
    if missing:
        print(f"FAIL: missing coexistence zips in {base}: {', '.join(missing)}")
        return False

    results: list[tuple[str, bool, str]] = []
    work = Path(tempfile.mkdtemp(prefix="kp2ml-tier3-"))
    try:
        # ---- 1) synthetic full-feature mod --------------------------------
        print("\n" + "-" * 72)
        print("Synthetic full-feature mod")
        print("-" * 72)
        try:
            from tests.test_e2e_cli import write_full_feature_mod

            syn_mod = work / "kp2ml_full_feature.mod"
            write_full_feature_mod(syn_mod)
            out_dir = work / "synthetic-out"
            cp = _run_cli(
                [
                    "convert",
                    str(syn_mod),
                    "--out",
                    str(out_dir),
                    "--name",
                    "KP2ML Full Feature",
                    "--version",
                    "1.0.0",
                ]
            )
            zips = sorted(out_dir.glob("*.mod.zip"))
            if cp.returncode != 0 or not zips:
                print(cp.stdout.rstrip())
                if cp.stderr.strip():
                    print(cp.stderr.rstrip(), file=sys.stderr)
                results.append(
                    ("synthetic full-feature mod", False, "convert failed / no .mod.zip")
                )
            else:
                ok, detail = _run_smoke(
                    zips[0],
                    "KP2ML Full Feature",
                    list(SYNTHETIC_FULL_FEATURE_ASSERTS),
                )
                results.append(("synthetic full-feature mod", ok, detail))
        except Exception as exc:  # noqa: BLE001 - keep running other mods
            results.append(
                ("synthetic full-feature mod", False, f"{type(exc).__name__}: {exc}")
            )

        # ---- 2) real standalone kitty-mods --------------------------------
        mods_dir = Path(KITTY_MODS_DIR)
        if mods_dir.is_dir():
            if all_real:
                real_mods = sorted(
                    p
                    for p in mods_dir.iterdir()
                    if p.is_file() and p.suffix.lower() in MOD_SUFFIXES
                )
            else:
                real_mods = [
                    mods_dir / name
                    for name in DEFAULT_TIER3_REAL_MODS
                    if (mods_dir / name).is_file()
                ]
        else:
            real_mods = []
        if not real_mods:
            print(f"\nnote: no standalone .mod files under {mods_dir}; skipping")
        for mod_path in real_mods:
            label = f"real mod {mod_path.name}"
            print("\n" + "-" * 72)
            print(label)
            print("-" * 72)
            mod_out = work / ("real-" + _safe_stem(mod_path.stem))
            try:
                cp = _run_cli(["convert", str(mod_path), "--out", str(mod_out)])
            except subprocess.TimeoutExpired:
                results.append((label, False, "convert timed out"))
                continue
            zips = sorted(mod_out.glob("*.mod.zip"))
            if cp.returncode != 0 or not zips:
                print(cp.stdout.rstrip())
                if cp.stderr.strip():
                    print(cp.stderr.rstrip(), file=sys.stderr)
                results.append((label, False, "convert failed / no .mod.zip"))
                continue
            try:
                boot_name = _zip_boot_name(zips[0])
            except Exception as exc:  # noqa: BLE001
                results.append((label, False, f"boot.json unreadable: {exc}"))
                continue
            ok, detail = _run_smoke(zips[0], boot_name)
            results.append((label, ok, detail))
    finally:
        shutil.rmtree(work, ignore_errors=True)

    print("\n" + "=" * 72)
    print("Tier 3 summary")
    print("=" * 72)
    for label, ok, detail in results:
        suffix = "" if ok else f" :: {detail[:220]}"
        print(f"  [{'PASS' if ok else 'FAIL'}] {label}{suffix}")
    return bool(results) and all(ok for _, ok, _ in results)


# ---------------------------------------------------------------------------
# main
# ---------------------------------------------------------------------------


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run kp2ml test tiers")
    parser.add_argument(
        "--tier3",
        action="store_true",
        help="Also run real-game Chromium smoke checks with WhoIsHere + ModI18N coexistence",
    )
    parser.add_argument(
        "--all-real",
        action="store_true",
        help="With --tier3, test every standalone .mod under kitty-mods/ (including version-drifted legacy mods)",
    )
    args = parser.parse_args(argv)

    start = time.time()
    outcomes: list[tuple[str, bool]] = []
    outcomes.append(("Tier 1 (Python unit tests)", run_tier1()))
    outcomes.append(("Tier 2 (runtime suite)", run_tier2()))
    if args.tier3:
        outcomes.append(("Tier 3 (real-game coexistence smoke)", run_tier3(all_real=args.all_real)))

    print("\n" + "=" * 72)
    print("ALL TIERS SUMMARY")
    print("=" * 72)
    for label, ok in outcomes:
        print(f"  [{'PASS' if ok else 'FAIL'}] {label}")
    print(f"elapsed: {time.time() - start:.1f}s")
    return 0 if all(ok for _, ok in outcomes) else 1


if __name__ == "__main__":
    raise SystemExit(main())
