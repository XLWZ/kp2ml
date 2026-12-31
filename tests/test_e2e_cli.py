# SPDX-License-Identifier: LicenseRef-MITNC-1.1
# Rights-Reserved: TDM reserved under EU 2019/790 Art. 4(3), subject to LICENSE
"""End-to-end CLI tests for kp2ml (analyze / convert / verify).

Covers:

* comprehensive synthetic full-feature ``.mod`` (all supported directive
  families) -> deterministic ``.mod.zip`` -> ``verify --tier 1`` / ``--tier 2``;
* multi-mod topological merge with a sidecar dependency and a same-anchor
  Replace conflict;
* ``analyze`` across every standalone ``.mod`` in ``kitty-mods/``;
* clean rejection of KittyEncode-encrypted inputs;
* Tier 1 redline detection on a deliberately broken package.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from kp2ml.canonical import load_canonical_index  # noqa: E402
from kp2ml.classifier import classify_directives  # noqa: E402
from kp2ml.deps import resolve_mod_order  # noqa: E402
from kp2ml.models import (  # noqa: E402
    COT_PACK_SCRIPT,
    DEFAULT_COT_HTML,
    KITTY_MODS_DIR,
    KittyEncodeError,
)
from kp2ml.parser import parse_mod_file, parse_mod_text  # noqa: E402


# ---------------------------------------------------------------------------
# Synthetic full-feature .mod fixture
# ---------------------------------------------------------------------------

FULL_FEATURE_MOD = r'''# Name: KP2ML Full Feature
# Version: 1.0.0
# Author: kp2ml test fixture
# Priority: 50
# Description: Synthetic .mod exercising every kp2ml directive family.

Add Passage:
<tw-passagedata pid="auto" name="KP2MLTestPassage" tags="kp2ml test" position="300,300" size="100,100">
<e>
KP2ML_STATIC_PASSAGE_BODY
</e>
</tw-passagedata>

Add Passage:
KP2ML:ColonPassage [kp2ml]
Body of the runtime-injected passage whose name contains a forbidden colon.

Add Javascript:
window.__kp2mlFullFeatureMarker = (window.__kp2mlFullFeatureMarker || 0) + 1;

Add CSS:
.kp2ml-full-feature-marker { color: #123456; background: #f0f0f0; }

Add Events:
{ passage: "KP2MLTestPassage", tags: ["kp2ml"], frequency: 9999 },

Add Variable [kp2mlVar]: "hello from kp2ml"

Add StoryVar [kp2mlStoryVar]: 42

Hook [setup.Pregnancy.can_get_pregnant]:
before:
window.__kp2mlHookBefore = (window.__kp2mlHookBefore || 0) + 1;

Hook [setup.Pregnancy.can_get_someone_pregnant]:
after:
window.__kp2mlHookAfter = (window.__kp2mlHookAfter || 0) + 1;

Hook [setup.Pregnancy.is_pregnant]:
around:
window.__kp2mlHookAround = (window.__kp2mlHookAround || 0) + 1;
try {
    return orig.apply(this, arguments);
} catch (e) {
    return false;
}

Replace:
<<include HousingShowerStall>>
With:
<<include HousingShowerStall>><<set $kp2mlReplaced to true>>

Merge Into Object [setup.Time]:
{
    kp2mlTestMerged: { marker: true },
}

Append Array [setup.Time.months]:
"KP2MLMonth",

Replace In All Passages [noevents]:
<<include HousingShowerStall>>
With:
<<include HousingShowerStall>><<set $kp2mlAllPassagesSeen to true>>

Clone Passage [EndHousingShower] As [KP2MLClonedPassage]:

Delete In Passage [EndGreekHouseShower]:
<<include GreekHouseShowerStall>>

Add Tag To Passage [PassageFooter]:
kp2mltag

IfVersionAtLeast [0.8.0]:
IfModLoaded [WhoIsHere-1.0.0.mod.zip]:
Add Tag To Passage [PassageFooter]:
kp2mlver kp2mlmod
'''


def write_full_feature_mod(path: Path) -> Path:
    """Write the synthetic full-feature fixture and return its path."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(FULL_FEATURE_MOD, encoding="utf-8")
    return path


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def run_cli(args: list[str], timeout: int = 300) -> subprocess.CompletedProcess[str]:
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


def read_zip_texts(zip_path: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    with zipfile.ZipFile(zip_path) as zf:
        for name in zf.namelist():
            if name.endswith("/"):
                continue
            out[name] = zf.read(name).decode("utf-8", errors="replace")
    return out


def fail_lines(output: str) -> list[str]:
    return [line for line in output.splitlines() if "[FAIL]" in line]


def require_html(testcase: unittest.TestCase) -> None:
    if not Path(DEFAULT_COT_HTML).is_file():
        testcase.skipTest(
            f"base CoT HTML not found: {DEFAULT_COT_HTML} "
            "(set KP2ML_COT_HTML or KP2ML_GAME_DIR)"
        )


def require_cot_pack(testcase: unittest.TestCase) -> None:
    if not Path(COT_PACK_SCRIPT).is_file():
        testcase.skipTest(
            f"cot_pack.py not found: {COT_PACK_SCRIPT} "
            "(set KP2ML_COT_PACK or KP2ML_GAME_DIR)"
        )


# ---------------------------------------------------------------------------
# Full-feature synthetic mod
# ---------------------------------------------------------------------------


class FullFeatureE2ETest(unittest.TestCase):
    def test_parse_covers_all_fixture_features(self) -> None:
        parsed = parse_mod_text(FULL_FEATURE_MOD, "kp2ml_full_feature.mod")
        self.assertEqual(parsed.metadata.name, "KP2ML Full Feature")
        self.assertEqual(parsed.metadata.version, "1.0.0")
        self.assertEqual(parsed.parse_warnings, [])

        kinds = [d.kind for d in parsed.directives]
        for expected in (
            "add_passage",
            "add_javascript",
            "add_css",
            "add_events",
            "add_variable",
            "add_storyvar",
            "hook",
            "merge_into_object",
            "append_array",
            "replace_in_all_passages",
            "clone_passage",
            "add_tag_to_passage",
            "delete_in_passage",
            "replace",
        ):
            self.assertIn(expected, kinds)

        passages = [d for d in parsed.directives if d.kind == "add_passage"]
        self.assertEqual(len(passages), 2)
        self.assertEqual(
            {p.target for p in passages}, {"KP2MLTestPassage", "KP2ML:ColonPassage"}
        )

        hooks = {
            d.target: d.sub_sections for d in parsed.directives if d.kind == "hook"
        }
        self.assertIn("before", hooks["setup.Pregnancy.can_get_pregnant"])
        self.assertIn("after", hooks["setup.Pregnancy.can_get_someone_pregnant"])
        self.assertIn("around", hooks["setup.Pregnancy.is_pregnant"])

        guard_kinds = {g.kind for d in parsed.directives for g in d.guards}
        self.assertIn("if_version_at_least", guard_kinds)
        self.assertIn("if_mod_loaded", guard_kinds)

        # Hole 3 (parser guard hoisting): the two hoisted guards must attach to
        # the second Add Tag (kp2mlver kp2mlmod), while the first Add Tag
        # (kp2mltag) stays unguarded.
        tag_directives = [
            d for d in parsed.directives if d.kind == "add_tag_to_passage"
        ]
        self.assertEqual(len(tag_directives), 2)
        guard_map = {
            d.find: [(g.kind, g.value) for g in d.guards] for d in tag_directives
        }
        self.assertEqual(
            guard_map.get("kp2mltag"),
            [],
            "the first Add Tag (kp2mltag) must remain unguarded",
        )
        self.assertEqual(
            guard_map.get("kp2mlver kp2mlmod"),
            [
                ("if_version_at_least", "0.8.0"),
                ("if_mod_loaded", "WhoIsHere-1.0.0.mod.zip"),
            ],
            "IfVersionAtLeast/IfModLoaded must attach to the kp2mlver/kp2mlmod directive",
        )

    def test_analyze_json_reports_tiers_blacklists_and_route_d(self) -> None:
        require_html(self)
        with tempfile.TemporaryDirectory(prefix="kp2ml-e2e-") as tmp:
            mod = write_full_feature_mod(Path(tmp) / "kp2ml_full_feature.mod")
            cp = run_cli(["analyze", str(mod), "--json"])
            self.assertEqual(cp.returncode, 0, cp.stderr)
            data = json.loads(cp.stdout)
            self.assertEqual(data["totals"]["files"], 1)
            self.assertEqual(data["totals"]["errors"], 0)
            self.assertEqual(data["totals"]["blocked"], 0)
            self.assertGreaterEqual(data["totals"]["tier_counts"]["T1"], 8)
            self.assertGreaterEqual(data["totals"]["tier_counts"]["T2"], 3)
            self.assertEqual(data["totals"]["tier_counts"]["T3"], 0)
            self.assertEqual(data["totals"]["tier_counts"]["BLOCKED"], 0)
            self.assertGreater(data["totals"]["route_d_eligible"], 0)
            self.assertGreater(data["totals"]["blacklist_hits"], 0)

            reasons = {
                reason
                for rec in data["mods"]
                for hit in rec["blacklist_hits"]
                for reason in hit["reasons"]
            }
            for code in ("BL1", "BL2", "BL5", "BL6"):
                self.assertTrue(
                    any(code in reason for reason in reasons),
                    f"expected {code} blacklist hit, got {sorted(reasons)}",
                )

    def test_convert_deterministic_zip_then_verify_tier1_and_tier2(self) -> None:
        require_html(self)
        with tempfile.TemporaryDirectory(prefix="kp2ml-e2e-") as tmp:
            root = Path(tmp)
            mod = write_full_feature_mod(root / "kp2ml_full_feature.mod")
            out1 = root / "dist1"
            out2 = root / "dist2"
            args = [
                "convert",
                str(mod),
                "--out",
                str(out1),
                "--name",
                "KP2ML Full Feature",
                "--version",
                "1.0.0",
            ]
            cp1 = run_cli(args)
            self.assertEqual(cp1.returncode, 0, cp1.stdout + cp1.stderr)

            zips = sorted(out1.glob("*.mod.zip"))
            self.assertEqual(len(zips), 1, f"missing .mod.zip in {list(out1.iterdir())}")
            zip1 = zips[0]
            self.assertEqual(zip1.name, "KP2ML-Full-Feature-v1.0.0.mod.zip")
            report_path = out1 / "migration-report.md"
            self.assertTrue(report_path.is_file())
            report = report_path.read_text(encoding="utf-8")
            self.assertIn("Migration Report", report)

            # Deterministic output: same input/options -> byte-identical zip.
            cp2 = run_cli(
                [
                    "convert",
                    str(mod),
                    "--out",
                    str(out2),
                    "--name",
                    "KP2ML Full Feature",
                    "--version",
                    "1.0.0",
                ]
            )
            self.assertEqual(cp2.returncode, 0, cp2.stdout + cp2.stderr)
            zip2 = sorted(out2.glob("*.mod.zip"))[0]
            self.assertEqual(
                zip1.read_bytes(),
                zip2.read_bytes(),
                "two identical conversions produced different zip bytes",
            )
            self.assertEqual(
                report, (out2 / "migration-report.md").read_text(encoding="utf-8")
            )

            # Package structure and feature coverage.
            texts = read_zip_texts(zip1)
            self.assertIn("boot.json", texts)
            boot: dict[str, Any] = json.loads(texts["boot.json"])
            self.assertEqual(boot["name"], "KP2ML Full Feature")
            self.assertEqual(boot["version"], "1.0.0")
            self.assertIsInstance(boot.get("scriptFileList"), list)
            self.assertIsInstance(boot.get("styleFileList"), list)
            self.assertIsInstance(boot.get("tweeFileList"), list)
            self.assertIsInstance(boot.get("imgFileList"), list)
            self.assertIsInstance(boot.get("additionFile"), list)

            joined = "\n".join(texts.values())
            for marker in (
                "KP2MLTestPassage",
                "KP2ML:ColonPassage",
                "KP2ML_STATIC_PASSAGE_BODY",
                "__kp2mlFullFeatureMarker",
                ".kp2ml-full-feature-marker",
                "kp2mlVar",
                "kp2mlStoryVar",
                "can_get_pregnant",
                "can_get_someone_pregnant",
                "is_pregnant",
                "kp2mlReplaced",
                "kp2mlTestMerged",
                "KP2MLMonth",
                "kp2mlAllPassagesSeen",
                "KP2MLClonedPassage",
                "GreekHouseShowerStall",
                "kp2mltag",
                "kp2mlver",
                "kp2mlmod",
            ):
                self.assertIn(marker, joined, f"feature marker missing from package: {marker}")

            # Tier 1 static verification must pass on the produced zip.
            cp_v1 = run_cli(["verify", str(zip1), "--tier", "1"])
            self.assertEqual(cp_v1.returncode, 0, cp_v1.stdout + cp_v1.stderr)
            self.assertIn("Tier 1", cp_v1.stdout)
            self.assertIn("PASS", cp_v1.stdout)
            self.assertEqual(fail_lines(cp_v1.stdout), [])

            # Tier 2 runtime suite (with --mod-dir ASI/script stress on this zip).
            cp_v2 = run_cli(["verify", str(zip1), "--tier", "2"])
            self.assertEqual(cp_v2.returncode, 0, cp_v2.stdout + cp_v2.stderr)
            self.assertIn("Tier 2", cp_v2.stdout)
            self.assertIn("PASS", cp_v2.stdout)
            self.assertEqual(fail_lines(cp_v2.stdout), [])

    def test_keep_dir_keeps_staging_directory(self) -> None:
        require_html(self)
        with tempfile.TemporaryDirectory(prefix="kp2ml-e2e-") as tmp:
            root = Path(tmp)
            mod = write_full_feature_mod(root / "kp2ml_full_feature.mod")
            out = root / "dist-keep"
            cp = run_cli(
                [
                    "convert",
                    str(mod),
                    "--out",
                    str(out),
                    "--name",
                    "KP2ML Keep",
                    "--version",
                    "1.0.0",
                    "--keep-dir",
                ]
            )
            self.assertEqual(cp.returncode, 0, cp.stdout + cp.stderr)
            staging_dirs = [p for p in out.iterdir() if p.is_dir() and p.name.endswith("-staging")]
            self.assertEqual(len(staging_dirs), 1, list(out.iterdir()))
            self.assertTrue((staging_dirs[0] / "boot.json").is_file())
            self.assertTrue((staging_dirs[0] / "migration-report.md").is_file())


# ---------------------------------------------------------------------------
# Multi-mod topological merge
# ---------------------------------------------------------------------------

CONFLICT_ANCHOR = '<<if tags().includes("streaming")>><<streamchat>><</if>>'

MULTI_MOD_B = f'''# Name: KP2ML Beta
# Version: 1.0.0
# Priority: 50

Replace:
{CONFLICT_ANCHOR}
With:
{CONFLICT_ANCHOR}<span data-kp2ml="BETA"></span>
'''

MULTI_MOD_A = f'''# Name: KP2ML Alpha
# Version: 1.0.0
# Priority: 10
# Requires: mod_b.mod

Replace:
{CONFLICT_ANCHOR}
With:
{CONFLICT_ANCHOR}<span data-kp2ml="ALPHA"></span>
'''


class MultiModTopoMergeTest(unittest.TestCase):
    def _write_mods(self, base: Path) -> tuple[Path, Path]:
        mod_a = base / "mod_a.mod"
        mod_b = base / "mod_b.mod"
        mod_a.write_text(MULTI_MOD_A, encoding="utf-8")
        mod_b.write_text(MULTI_MOD_B, encoding="utf-8")
        # Sidecar dependency: mod_a depends on mod_b (mirrors KittyPatcher Phase 0).
        (base / "mod_a.json").write_text(
            json.dumps({"dependencies": ["mod_b.mod"]}), encoding="utf-8"
        )
        return mod_a, mod_b

    def test_dependency_orders_mods_and_cli_merges_both_patches(self) -> None:
        require_html(self)
        with tempfile.TemporaryDirectory(prefix="kp2ml-multi-") as tmp:
            root = Path(tmp)
            mod_a, mod_b = self._write_mods(root)

            parsed_a = parse_mod_file(mod_a)
            parsed_b = parse_mod_file(mod_b)
            topo = resolve_mod_order([parsed_a, parsed_b])
            self.assertEqual(
                [m.metadata.name for m in topo.ordered_mods],
                ["KP2ML Beta", "KP2ML Alpha"],
                "mod_a requires mod_b, so Beta must load before Alpha",
            )

            # Without inner-replacement absorption the two same-anchor Replace
            # directives are a multi-mod conflict and both must surface BL3.
            raw_topo = resolve_mod_order(
                [parse_mod_file(mod_a), parse_mod_file(mod_b)],
                resolve_inner=False,
            )
            self.assertEqual(
                [m.metadata.name for m in raw_topo.ordered_mods],
                ["KP2ML Beta", "KP2ML Alpha"],
            )
            index = load_canonical_index(DEFAULT_COT_HTML)
            raw_classified = classify_directives(
                raw_topo.ordered_mods, index, enable_route_d=False
            )
            bl3 = [
                cd
                for cd in raw_classified
                if any(
                    "BL3" in getattr(reason, "value", str(reason))
                    for reason in cd.blacklist_reasons
                )
            ]
            self.assertGreaterEqual(
                len(bl3),
                2,
                "both same-anchor Replace directives must be flagged BL3 before merge",
            )

            # Analyze's combined load-set view respects the sidecar dependency
            # and reports the resolved, merged directive set.
            cp_an = run_cli(["analyze", str(root), "--json"])
            self.assertEqual(cp_an.returncode, 0, cp_an.stderr)
            analyzed = json.loads(cp_an.stdout)
            self.assertEqual(analyzed["totals"]["files"], 2)
            combined = analyzed.get("combined") or {}
            self.assertEqual(
                combined.get("order"),
                ["KP2ML Beta", "KP2ML Alpha"],
                "combined load-set order must respect the sidecar dependency",
            )
            self.assertEqual(
                combined.get("directives"),
                1,
                "same-anchor chainable Replace should be merged into one patch",
            )

            # Conversion (inputs given out of dependency order) must succeed and
            # keep BOTH same-anchor patches in the merged replacement.
            out = root / "dist"
            cp = run_cli(["convert", str(mod_a), str(mod_b), "--out", str(out)])
            self.assertEqual(cp.returncode, 0, cp.stdout + cp.stderr)
            zips = sorted(out.glob("*.mod.zip"))
            self.assertEqual(len(zips), 1)
            texts = read_zip_texts(zips[0])
            boot = json.loads(texts["boot.json"])
            self.assertEqual(
                boot["name"],
                "KP2ML Beta",
                "package identity should come from the first mod in topo order",
            )
            joined = "\n".join(texts.values())
            self.assertIn("ALPHA", joined, "Alpha same-anchor replacement was lost")
            self.assertIn("BETA", joined, "Beta same-anchor replacement was lost")
            if "ALPHA" in joined and "BETA" in joined:
                # Sequential semantics: Beta is applied first, then Alpha's
                # anchor still matches inside Beta's retained anchor, producing
                # `anchor + ALPHA + BETA`.
                first_beta = joined.find("BETA")
                first_alpha = joined.find("ALPHA")
                self.assertLess(
                    first_alpha,
                    first_beta,
                    "merged replacement does not match sequential topo order",
                )

            cp_v1 = run_cli(["verify", str(zips[0]), "--tier", "1"])
            self.assertEqual(cp_v1.returncode, 0, cp_v1.stdout + cp_v1.stderr)


# ---------------------------------------------------------------------------
# Encrypted KittyEncode rejection
# ---------------------------------------------------------------------------

ENCRYPTED_MOD = """# KittyEncode protected
kitty_encode: embedded
-----BEGIN KITTY ENCRYPTED MOD-----
U0VDUkVUX1BBWUxPQURfTk9UX1JPVU5EX1RFWFQ=
-----END KITTY ENCRYPTED MOD-----
"""

NORMAL_MOD = """# Name: KP2ML Normal
# Version: 1.0.0

Add Passage:
KP2MLNormalPassage
A plain passthrough passage.
"""


class KittyEncodeRejectionTest(unittest.TestCase):
    def test_parse_raises_kitty_encode_error(self) -> None:
        with tempfile.TemporaryDirectory(prefix="kp2ml-enc-") as tmp:
            enc = Path(tmp) / "secret.mod"
            enc.write_text(ENCRYPTED_MOD, encoding="utf-8")
            with self.assertRaises(KittyEncodeError):
                parse_mod_file(enc)

            # Binary / NUL payloads are also detected as encrypted.
            binary = Path(tmp) / "binary.mod"
            binary.write_bytes(b"PK\x03\x04\x00\x00not-text")
            with self.assertRaises(KittyEncodeError):
                parse_mod_file(binary)

    def test_single_encrypted_analyze_is_blocked_nonzero(self) -> None:
        require_html(self)
        with tempfile.TemporaryDirectory(prefix="kp2ml-enc-") as tmp:
            enc = Path(tmp) / "secret.mod"
            enc.write_text(ENCRYPTED_MOD, encoding="utf-8")

            cp = run_cli(["analyze", str(enc), "--json"])
            self.assertNotEqual(cp.returncode, 0, cp.stdout + cp.stderr)
            data = json.loads(cp.stdout)
            self.assertEqual(data["totals"]["blocked"], 1)
            self.assertEqual(data["mods"][0]["status"], "BLOCKED")
            self.assertTrue(data["mods"][0]["encrypted"])

    def test_batch_analyze_continues_past_encrypted_file(self) -> None:
        require_html(self)
        with tempfile.TemporaryDirectory(prefix="kp2ml-enc-") as tmp:
            batch = Path(tmp) / "batch"
            batch.mkdir()
            (batch / "secret.mod").write_text(ENCRYPTED_MOD, encoding="utf-8")
            (batch / "normal.mod").write_text(NORMAL_MOD, encoding="utf-8")

            cp = run_cli(["analyze", str(batch), "--json"])
            self.assertEqual(cp.returncode, 0, cp.stderr)
            data = json.loads(cp.stdout)
            self.assertEqual(data["totals"]["files"], 2)
            self.assertEqual(data["totals"]["blocked"], 1)
            self.assertEqual(data["totals"]["ok"], 1)
            status = {Path(rec["file"]).name: rec["status"] for rec in data["mods"]}
            self.assertEqual(status, {"secret.mod": "BLOCKED", "normal.mod": "OK"})

            cp_strict = run_cli(["analyze", str(batch), "--json", "--strict"])
            self.assertNotEqual(cp_strict.returncode, 0, cp_strict.stdout + cp_strict.stderr)

    def test_convert_rejects_encrypted_input(self) -> None:
        require_html(self)
        with tempfile.TemporaryDirectory(prefix="kp2ml-enc-") as tmp:
            enc = Path(tmp) / "secret.mod"
            enc.write_text(ENCRYPTED_MOD, encoding="utf-8")
            out = Path(tmp) / "dist"

            cp = run_cli(["convert", str(enc), "--out", str(out)])
            self.assertNotEqual(cp.returncode, 0, cp.stdout + cp.stderr)
            combined = cp.stdout + cp.stderr
            self.assertIn("BLOCKED", combined)
            self.assertEqual(list(out.glob("*.mod.zip")) if out.exists() else [], [])

            # A batch containing an encrypted sibling aborts conversion too.
            (Path(tmp) / "normal.mod").write_text(NORMAL_MOD, encoding="utf-8")
            cp_batch = run_cli(
                ["convert", str(Path(tmp)), "--out", str(out)]
            )
            self.assertNotEqual(cp_batch.returncode, 0, cp_batch.stdout + cp_batch.stderr)
            self.assertEqual(list(out.glob("*.mod.zip")) if out.exists() else [], [])


# ---------------------------------------------------------------------------
# Tier 1 redline detection
# ---------------------------------------------------------------------------


class VerifyTier1RedlineTest(unittest.TestCase):
    def test_verify_tier1_flags_bom_leak_addons_and_falsy_replace(self) -> None:
        require_cot_pack(self)
        with tempfile.TemporaryDirectory(prefix="kp2ml-badpkg-") as tmp:
            pkg = Path(tmp) / "BadPackage"
            pkg.mkdir()
            boot = {
                "name": "BadPackage",
                "version": "1.0.0",
                "styleFileList": [],
                "scriptFileList": ["bad.js"],
                "tweeFileList": [],
                "imgFileList": [],
                "additionFile": [],
                "scriptFileList_earlyload": ["early.js"],
                "addonPlugin": [
                    {
                        "modName": "TweeReplacer",
                        "addonName": "TweeReplacerAddon",
                        "modVersion": "^1.6.0",
                        "params": [
                            {
                                "passage": "PassageFooter",
                                "findString": "a",
                                "replace": "",
                            }
                        ],
                    },
                    {
                        "modName": "TweePrefixPostfixAddon",
                        "addonName": "TweePrefixPostfixAddon",
                        "modVersion": "^1.0.0",
                        "params": [],
                    },
                ],
                "dependenceInfo": [
                    {"modName": "ModLoader", "version": "^2.16.3"}
                ],
            }
            (pkg / "boot.json").write_text(json.dumps(boot), encoding="utf-8")
            # UTF-8 BOM + host absolute path leak in the same script file.
            (pkg / "bad.js").write_text(
                "\ufeff;window.Bad = 1; // /home/user/Game/secret.js\n",
                encoding="utf-8",
            )
            # earlyload must start at byte 0 with an IIFE, not a leading ';'.
            (pkg / "early.js").write_text("; window.BadEarly = 1;\n", encoding="utf-8")

            cp = run_cli(["verify", str(pkg), "--tier", "1"])
            self.assertNotEqual(cp.returncode, 0, cp.stdout + cp.stderr)
            fails = fail_lines(cp.stdout)
            self.assertTrue(fails, cp.stdout)
            checks = "\n".join(fails)
            self.assertIn("Zero UTF-8 BOM", checks)
            self.assertIn("Zero host absolute path leaks", checks)
            self.assertIn("Zero forbidden addons", checks)
            self.assertIn('TweeReplacer has zero replace: "" falsy entries', checks)
            self.assertIn("byte-0 IIFE start", checks)
            self.assertIn("cot_pack.py --check-only --strict", checks)


# ---------------------------------------------------------------------------
# Tier 1 mandatory gates (SSOT 7.2): leading ';', vanilla filename collisions,
# TweeReplacer findRegex syntax
# ---------------------------------------------------------------------------


class VerifyTier1MandatoryGateTest(unittest.TestCase):
    @staticmethod
    def _write_package(
        pkg: Path,
        *,
        script_files: list[str] | None = None,
        style_files: list[str] | None = None,
        extra_boot: dict[str, Any] | None = None,
        files: dict[str, str] | None = None,
    ) -> Path:
        pkg.mkdir(parents=True, exist_ok=True)
        boot: dict[str, Any] = {
            "name": "GatePackage",
            "version": "1.0.0",
            "styleFileList": list(style_files or []),
            "scriptFileList": list(script_files or []),
            "tweeFileList": [],
            "imgFileList": [],
            "additionFile": [],
            "dependenceInfo": [{"modName": "ModLoader", "version": "^2.16.3"}],
        }
        if extra_boot:
            boot.update(extra_boot)
        (pkg / "boot.json").write_text(json.dumps(boot), encoding="utf-8")
        for rel, content in (files or {}).items():
            target = pkg / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content, encoding="utf-8")
        return pkg

    def test_rejects_scriptfilelist_without_leading_semicolon(self) -> None:
        """Even valid `var x = 1;` must fail: cot_pack only warns on ( [ `."""
        with tempfile.TemporaryDirectory(prefix="kp2ml-gate-") as tmp:
            pkg = self._write_package(
                Path(tmp) / "GateSemicolon",
                script_files=["no_semi.js"],
                files={
                    "no_semi.js": "var x = 1;\nwindow.__gateNoSemi = x;\n",
                },
            )
            cp = run_cli(["verify", str(pkg), "--tier", "1"])
            self.assertNotEqual(cp.returncode, 0, cp.stdout + cp.stderr)
            self.assertIn(
                "[ok  ] cot_pack.py --check-only --strict",
                cp.stdout,
                "cot_pack alone must not be what rejects `var x = 1;` (it only warns on ( [ `)",
            )
            fails = "\n".join(fail_lines(cp.stdout))
            self.assertIn("mandatory leading ';'", fails, cp.stdout)
            self.assertIn("no_semi.js", fails)

    def test_rejects_vanilla_js_and_css_basename_collisions(self) -> None:
        """Basenames matter: src/worldgen.js and theme/style.css must be rejected."""
        with tempfile.TemporaryDirectory(prefix="kp2ml-gate-") as tmp:
            pkg = self._write_package(
                Path(tmp) / "GateCollision",
                script_files=["src/worldgen.js"],
                style_files=["theme/style.css"],
                files={
                    "src/worldgen.js": ";window.__gateWorldgen = true;\n",
                    "theme/style.css": ".gate-style { color: red; }\n",
                },
            )
            cp = run_cli(["verify", str(pkg), "--tier", "1"])
            self.assertNotEqual(cp.returncode, 0, cp.stdout + cp.stderr)
            self.assertIn("[ok  ] cot_pack.py --check-only --strict", cp.stdout)
            fails = "\n".join(fail_lines(cp.stdout))
            self.assertIn("vanilla JS basename collisions", fails, cp.stdout)
            self.assertIn("vanilla CSS basename collisions", fails, cp.stdout)
            self.assertIn("worldgen.js", fails)
            self.assertIn("style.css", fails)

    def test_rejects_invalid_twee_replacer_find_regex(self) -> None:
        """findRegex '[' must fail via the batched Node RegExp validation."""
        with tempfile.TemporaryDirectory(prefix="kp2ml-gate-") as tmp:
            addons = [
                {
                    "modName": "TweeReplacer",
                    "addonName": "TweeReplacerAddon",
                    "modVersion": "^1.6.0",
                    "params": [
                        {"passage": "StoryInit", "findRegex": "[", "replace": "x"},
                        {"passage": "StoryInit", "findRegex": "^<<set", "replace": "y"},
                    ],
                }
            ]
            pkg = self._write_package(
                Path(tmp) / "GateRegex",
                extra_boot={
                    "addonPlugin": addons,
                    "dependenceInfo": [
                        {"modName": "TweeReplacer", "version": "^1.6.0"},
                        {"modName": "ModLoader", "version": "^2.16.3"},
                    ],
                },
            )
            cp = run_cli(["verify", str(pkg), "--tier", "1"])
            self.assertNotEqual(cp.returncode, 0, cp.stdout + cp.stderr)
            self.assertIn("[ok  ] cot_pack.py --check-only --strict", cp.stdout)
            fails = "\n".join(fail_lines(cp.stdout))
            self.assertIn("TweeReplacer findRegex syntax valid", fails, cp.stdout)
            self.assertIn("Unterminated character class", fails)
            self.assertIn("StoryInit", fails)


# ---------------------------------------------------------------------------
# Real kitty-mods analyze sweep
# ---------------------------------------------------------------------------


class AnalyzeKittyModsTest(unittest.TestCase):
    def test_analyze_all_standalone_kitty_mods(self) -> None:
        require_html(self)
        if not KITTY_MODS_DIR.is_dir():
            self.skipTest(f"kitty-mods directory not found: {KITTY_MODS_DIR}")
        standalone = sorted(
            p
            for p in KITTY_MODS_DIR.iterdir()
            if p.is_file() and p.suffix.lower() in (".mod", ".kdiff", ".patch")
        )
        if not standalone:
            self.skipTest("no standalone .mod files in kitty-mods/")

        with tempfile.TemporaryDirectory(prefix="kp2ml-kitty-") as tmp:
            summary_path = Path(tmp) / "summary.json"
            cp = run_cli(
                ["analyze", str(KITTY_MODS_DIR), "--json", "--out", str(summary_path)],
                timeout=600,
            )
            self.assertEqual(cp.returncode, 0, cp.stdout + cp.stderr)
            self.assertTrue(summary_path.is_file())
            data = json.loads(summary_path.read_text(encoding="utf-8"))

            self.assertEqual(data["totals"]["files"], len(standalone))
            self.assertEqual(data["totals"]["errors"], 0, data["mods"])
            self.assertEqual(data["totals"]["blocked"], 0, data["mods"])
            self.assertEqual(len(data["mods"]), len(standalone))

            seen_files = set()
            for rec in data["mods"]:
                self.assertEqual(
                    rec["status"], "OK", f"{rec['file']}: {rec.get('error')}"
                )
                seen_files.add(Path(rec["file"]).name)
                tc = rec["tier_counts"]
                self.assertEqual(
                    tc["T1"] + tc["T2"] + tc["T3"] + tc["BLOCKED"],
                    rec["directive_count"],
                    f"tier sum mismatch for {rec['file']}",
                )
                self.assertIsInstance(rec["blacklist_hits"], list)
                self.assertIsInstance(rec["unmatched_anchors"], list)
                self.assertIsInstance(rec["route_d_eligible"], int)
            self.assertEqual(seen_files, {p.name for p in standalone})

            # Markdown summary is also valid and lists every input file.
            report_path = Path(tmp) / "report.md"
            cp_md = run_cli(
                ["analyze", str(KITTY_MODS_DIR), "--out", str(report_path)],
                timeout=600,
            )
            self.assertEqual(cp_md.returncode, 0, cp_md.stdout + cp_md.stderr)
            md = report_path.read_text(encoding="utf-8")
            self.assertIn("# kp2ml analyze report", md)
            for mod in standalone:
                self.assertIn(mod.name, md)

            # Single-file JSON on stdout stays machine-readable.
            cp_one = run_cli(
                ["analyze", str(standalone[0]), "--json"], timeout=600
            )
            self.assertEqual(cp_one.returncode, 0, cp_one.stderr)
            one = json.loads(cp_one.stdout)
            self.assertEqual(one["totals"]["files"], 1)
            self.assertEqual(len(one["mods"]), 1)

    def test_convert_route_d_real_mod_passes_tier1_zero_path_leaks(self) -> None:
        require_html(self)
        ng_mod = KITTY_MODS_DIR / "Night&Garment V0.1.4.mod"
        if not ng_mod.is_file():
            self.skipTest(f"Missing {ng_mod}")
        with tempfile.TemporaryDirectory(prefix="kp2ml-routed-t1-") as tmp:
            out_dir = Path(tmp) / "out"
            cp = run_cli(
                ["convert", str(ng_mod), "--route-d", "--out", str(out_dir)],
                timeout=180,
            )
            self.assertEqual(cp.returncode, 0, cp.stdout + cp.stderr)
            zips = sorted(out_dir.glob("*.mod.zip"))
            self.assertEqual(len(zips), 1, cp.stdout)
            cp_v = run_cli(["verify", str(zips[0]), "--tier", "1"], timeout=120)
            self.assertEqual(cp_v.returncode, 0, cp_v.stdout + cp_v.stderr)


if __name__ == "__main__":
    unittest.main()
