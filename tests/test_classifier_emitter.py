# SPDX-License-Identifier: LicenseRef-MITNC-1.1
# Rights-Reserved: TDM reserved under EU 2019/790 Art. 4(3), subject to LICENSE
"""Unit tests for kp2ml classifier, emitter, and packager.

Run:
    python3 -m unittest discover -s tests -p "test_classifier_emitter.py" -v
"""

from __future__ import annotations

import hashlib
import json
import re
import shutil
import tempfile
import unittest
import zipfile
from pathlib import Path
from typing import Any
from unittest import mock

from kp2ml.canonical import load_canonical_index
from kp2ml.classifier import classify_directives, generate_migration_report
from kp2ml.emitter import emit_mod_package
from kp2ml.models import (
    COT_PACK_SCRIPT,
    BlacklistReason,
    CanonicalIndex,
    ClassifiedDirective,
    Directive,
    GuardClause,
    ModMetadata,
    ParsedMod,
    RouteDResult,
    RouteStrategy,
    Tier,
    TopoOrderResult,
)
from kp2ml.packager import pack_mod_zip, write_mod_directory

ROOT = Path(__file__).resolve().parent.parent


def require_cot_pack(testcase: unittest.TestCase) -> None:
    if not Path(COT_PACK_SCRIPT).is_file():
        testcase.skipTest(
            f"cot_pack.py not found: {COT_PACK_SCRIPT} "
            "(set KP2ML_COT_PACK or KP2ML_GAME_DIR)"
        )


FIXTURE_HTML = r"""<!doctype html>
<html><head><title>Fixture CoT</title>
<meta name="kp-head" content="HEAD_ANCHOR">
</head>
<body>
<tw-storydata name="CoT" startnode="1" format="SugarCube" format-version="2.36.1">
<tw-passagedata pid="1" name="Version" tags="" position="100,100" size="100,100">&lt;&lt;set Config.saves.version to "v0.8.5e"&gt;&gt;</tw-passagedata>
<tw-passagedata pid="2" name="StoryInit" tags="" position="100,100" size="100,100">&lt;&lt;set $foo to 1&gt;&gt;</tw-passagedata>
<tw-passagedata pid="3" name="PassageFooter" tags="footer" position="100,100" size="100,100">&lt;&lt;if tags().includes("streaming")&gt;&gt;&lt;&lt;streamchat&gt;&gt;&lt;&lt;/if&gt;&gt;</tw-passagedata>
<tw-passagedata pid="4" name="EventPassage" tags="event" position="100,100" size="100,100">Event content OLD</tw-passagedata>
<tw-passagedata pid="5" name="EventPassage2" tags="event" position="100,100" size="100,100">Second OLD</tw-passagedata>
<tw-passagedata pid="6" name="EventsOnly" tags="eventual" position="100,100" size="100,100">Not matching OLD</tw-passagedata>
<tw-passagedata pid="7" name="GamePassage" tags="" position="100,100" size="100,100">Hello &lt;&lt;set $x to 1&gt;&gt; WORLD</tw-passagedata>
<tw-passagedata pid="218" name="Assault" tags="noevents preencounter" position="975,2725" size="100,100">&lt;&lt;include Makeout&gt;&gt;</tw-passagedata>
<tw-passagedata pid="2891" name="EventNewGuyInTownInside" tags="event nobr" position="100,36225" size="100,100">Guy in town text</tw-passagedata>
<tw-passagedata pid="654" name="EventGymSwimGainCrush" tags="event nobr" position="475,8225" size="100,100">Gym swim text</tw-passagedata>
<tw-passagedata pid="8" name="MultiLinePassage" tags="flex" position="100,100" size="100,100">Alpha
  Beta
Gamma</tw-passagedata>
<script role="script" id="twine-user-script" type="text/twine-javascript">
/* twine-user-script #1: "pregnancy.js" */
function PregnancyBase(a, b) { return a + b; }
function complexFn(alpha, beta = 2) { return alpha + beta; }
function destructuredFn({a, b}) { return a; }
function restFn(a, ...rest) { return rest; }
setup.build_encounter = function (x = 1, y) { return x + y; };
setup.hookTarget = function (a, b) { return a + b; };
var quoteAnchor = "QUOTE_ANCHOR";
function flexJs() {
  if (true)
  {
    return "FLEX_JS";
  }
}
function scopedStructFn() {
  var localArr = [1, 2];
  var localObj = { a: 1 };
  return localArr.length + localObj.a;
}
function bindFn(alpha, beta = 2, { x, y } = {}, ...rest) {
  return alpha + beta;
}
/* twine-user-script #2: "worldgen.js" */
setup.people = { rules: [], value: 1 };
var myArray = [1, 2];
var worldAnchor = "WORLD_ANCHOR";
class PersonClass { constructor() { this.x = 1; } }
/* twine-user-script #3: "ui.js" */
var uiAnchor = "UI_ANCHOR";
</script>
<style role="stylesheet" id="twine-user-stylesheet" type="text/twine-css">
/* twine-user-stylesheet #1: "style.css" */
.test { color: red; }
.anchorCss { display: block; }
</style>
<script id="script-sugarcube" role="script" type="text/twine-javascript">var engineOnly = "ENGINE_ANCHOR";</script>
</tw-storydata>
</body></html>
"""


def make_directive(kind: str, **kwargs: Any) -> Directive:
    defaults: dict[str, Any] = {
        "mod_file": "/home/virtual/TestMod.mod",
        "line_no": 1,
    }
    defaults.update(kwargs)
    return Directive(kind=kind, **defaults)


def make_mod(
    directives: list[Directive],
    *,
    name: str = "TestMod",
    version: str = "1.0.0",
    file_path: str = "/home/virtual/TestMod.mod",
    encrypted: bool = False,
) -> ParsedMod:
    meta = ModMetadata(
        file_path=file_path,
        file_name=Path(file_path).name,
        stem=Path(file_path).stem,
        name=name,
        version=version,
    )
    return ParsedMod(
        metadata=meta,
        directives=list(directives),
        is_encrypted=encrypted,
        encryption_reason="test encryption" if encrypted else "",
    )


def walk_falsy_replace(value: Any, path: str = "root") -> list[str]:
    hits: list[str] = []
    if isinstance(value, dict):
        if "replace" in value and value["replace"] in ("", None):
            hits.append(f"{path}.replace={value['replace']!r}")
        for key, child in value.items():
            hits.extend(walk_falsy_replace(child, f"{path}.{key}"))
    elif isinstance(value, list):
        for idx, child in enumerate(value):
            hits.extend(walk_falsy_replace(child, f"{path}[{idx}]"))
    return hits


def all_boot_text(pkg: Any) -> str:
    chunks = [json.dumps(pkg.boot_json, ensure_ascii=False)]
    chunks.extend(pkg.files.values())
    return "\n".join(chunks)


class BaseKp2mlTest(unittest.TestCase):
    index: CanonicalIndex

    @classmethod
    def setUpClass(cls) -> None:
        cls._fixture_dir = tempfile.TemporaryDirectory(prefix="kp2ml-fixture-")
        fixture_path = Path(cls._fixture_dir.name) / "fixture.html"
        fixture_path.write_text(FIXTURE_HTML, encoding="utf-8")
        cls.index = load_canonical_index(fixture_path)
        cls.fixture_path = fixture_path

    @classmethod
    def tearDownClass(cls) -> None:
        cls._fixture_dir.cleanup()

    def emit(
        self,
        directives: list[Directive],
        *,
        name: str = "TestMod",
        version: str = "1.0.0",
        enable_route_d: bool = False,
        route_d_result: RouteDResult | None = None,
        mod_name: str | None = None,
        mod_version: str | None = None,
        mod: ParsedMod | None = None,
    ) -> tuple[Any, list[ClassifiedDirective]]:
        parsed = mod or make_mod(directives, name=name, version=version)
        mods = [parsed]
        topo = TopoOrderResult(ordered_mods=mods)
        classified = classify_directives(
            mods, self.index, enable_route_d=enable_route_d
        )
        pkg = emit_mod_package(
            mods,
            classified,
            topo,
            self.index,
            mod_name=mod_name,
            mod_version=mod_version,
            route_d_result=route_d_result,
        )
        return pkg, classified

    def twee_rules(self, pkg: Any) -> list[dict[str, Any]]:
        addons = pkg.boot_json.get("addonPlugin", [])
        rules: list[dict[str, Any]] = []
        for addon in addons:
            if addon.get("modName") == "TweeReplacer":
                rules.extend(addon.get("params", []))
        return rules

    def patch_json(self, pkg: Any) -> dict[str, Any]:
        paths = pkg.boot_json.get("replacePatchList", [])
        if not paths:
            return {"js": [], "css": [], "twee": []}
        return json.loads(pkg.files[paths[0]])

    def dump_pkg_debug(self, pkg: Any) -> str:
        parts = [json.dumps(pkg.boot_json, ensure_ascii=False, indent=2)]
        for path, content in pkg.files.items():
            parts.append(f"===== {path} =====\n{content}")
        return "\n".join(parts)


class ClassificationBlacklistTests(BaseKp2mlTest):
    def classify(
        self, directives: list[Directive], *, enable_route_d: bool = False
    ) -> list[ClassifiedDirective]:
        return classify_directives(
            [make_mod(directives)], self.index, enable_route_d=enable_route_d
        )

    def test_bl1_replace_in_all_passages(self) -> None:
        cd = self.classify(
            [
                make_directive(
                    "replace_in_all_passages",
                    target="event",
                    find="OLD",
                    replace="NEW",
                )
            ]
        )[0]
        self.assertIn(BlacklistReason.BL1_REPLACE_IN_ALL_PASSAGES, cd.blacklist_reasons)
        self.assertFalse(cd.route_d_eligible)
        self.assertEqual(cd.tier, Tier.T2)
        self.assertEqual(cd.strategy, RouteStrategy.STATIC)

    def test_bl2_merge_into_object(self) -> None:
        cd = self.classify(
            [make_directive("merge_into_object", target="setup.people", replace="ruled: 1")]
        )[0]
        self.assertIn(BlacklistReason.BL2_MERGE_INTO_OBJECT, cd.blacklist_reasons)
        self.assertFalse(cd.route_d_eligible)
        self.assertEqual(cd.tier, Tier.T1)
        self.assertEqual(cd.strategy, RouteStrategy.RUNTIME_BRIDGE)
        self.assertTrue(any("comma" in s.lower() or "trailing" in s.lower() for s in cd.semantic_fixes))

    def test_bl3_multi_mod_same_anchor_replace(self) -> None:
        mod_a = make_mod(
            [make_directive("replace", find="Event content OLD", replace="A", mod_file="/home/virtual/A.mod")],
            name="ModA",
            file_path="/home/virtual/A.mod",
        )
        mod_b = make_mod(
            [make_directive("replace", find="Event content OLD", replace="B", mod_file="/home/virtual/B.mod")],
            name="ModB",
            file_path="/home/virtual/B.mod",
        )
        classified = classify_directives([mod_a, mod_b], self.index)
        self.assertEqual(len(classified), 2)
        for cd in classified:
            self.assertIn(BlacklistReason.BL3_MULTI_MOD_CONFLICT_OR_HOOK, cd.blacklist_reasons)
            self.assertFalse(cd.route_d_eligible)
        # Same-mod repeated anchor is NOT BL3.
        single_mod = make_mod(
            [
                make_directive("replace", find="Event content OLD", replace="A"),
                make_directive("replace", find="Event content OLD", replace="B"),
            ]
        )
        single = classify_directives([single_mod], self.index)
        for cd in single:
            self.assertNotIn(BlacklistReason.BL3_MULTI_MOD_CONFLICT_OR_HOOK, cd.blacklist_reasons)

    def test_bl3_multi_mod_same_function_hook(self) -> None:
        mod_a = make_mod(
            [make_directive("hook", target="setup.hookTarget", sub_sections={"after": "x();"}, mod_file="/home/virtual/A.mod")],
            name="ModA",
            file_path="/home/virtual/A.mod",
        )
        mod_b = make_mod(
            [make_directive("hook", target="setup.hookTarget", sub_sections={"before": "y();"}, mod_file="/home/virtual/B.mod")],
            name="ModB",
            file_path="/home/virtual/B.mod",
        )
        classified = classify_directives([mod_a, mod_b], self.index)
        self.assertEqual(len(classified), 2)
        for cd in classified:
            self.assertIn(BlacklistReason.BL3_MULTI_MOD_CONFLICT_OR_HOOK, cd.blacklist_reasons)
            self.assertEqual(cd.strategy, RouteStrategy.RUNTIME_HOOK)
            self.assertFalse(cd.route_d_eligible)

    def test_bl4_hook_around_and_complex_params(self) -> None:
        around = self.classify(
            [make_directive("hook", target="setup.hookTarget", sub_sections={"around": "return _orig();"})]
        )[0]
        self.assertIn(BlacklistReason.BL4_HOOK_AROUND_OR_COMPLEX_PARAMS, around.blacklist_reasons)
        self.assertEqual(around.strategy, RouteStrategy.RUNTIME_HOOK)
        self.assertFalse(around.route_d_eligible)

        for target in ("complexFn", "destructuredFn", "restFn", "setup.build_encounter"):
            cd = self.classify(
                [make_directive("hook", target=target, sub_sections={"after": "return;"})]
            )[0]
            self.assertIn(
                BlacklistReason.BL4_HOOK_AROUND_OR_COMPLEX_PARAMS,
                cd.blacklist_reasons,
                f"{target} should be flagged BL4",
            )
            self.assertEqual(cd.strategy, RouteStrategy.RUNTIME_HOOK)

        simple = self.classify(
            [make_directive("hook", target="setup.hookTarget", sub_sections={"after": "return;"})]
        )[0]
        self.assertNotIn(BlacklistReason.BL4_HOOK_AROUND_OR_COMPLEX_PARAMS, simple.blacklist_reasons)
        self.assertEqual(simple.tier, Tier.T1)
        self.assertEqual(simple.strategy, RouteStrategy.RUNTIME_HOOK)
        self.assertFalse(simple.route_d_eligible)

    def test_bl5_dynamic_guards(self) -> None:
        cases = [
            make_directive(
                "replace",
                find="Event content OLD",
                replace="NEW",
                guards=[GuardClause("if_mod_loaded", "Other.mod")],
            ),
            make_directive(
                "hook",
                target="setup.hookTarget",
                sub_sections={"after": "return;"},
                guards=[GuardClause("if_passage_has_tag", "EventPassage|event")],
            ),
            make_directive(
                "add_variable",
                target="guardedVar",
                replace="1",
                guards=[GuardClause("if_version_at_least", "v0.8.5e")],
            ),
        ]
        for directive in cases:
            cd = self.classify([directive])[0]
            self.assertIn(
                BlacklistReason.BL5_DYNAMIC_OR_VERSION_GUARD,
                cd.blacklist_reasons,
                f"{directive.kind} guard should be BL5",
            )
            self.assertFalse(cd.route_d_eligible)

    def test_bl6_structural_and_storyvar(self) -> None:
        kinds = [
            "add_storyvar",
            "append_array",
            "insert_into_array",
            "insert_into_object",
            "add_events",
            "append_function_to_class",
            "append_variable_to_class",
        ]
        for kind in kinds:
            cd = self.classify(
                [make_directive(kind, target="setup.people", replace="x")]
            )[0]
            self.assertIn(
                BlacklistReason.BL6_STORYVAR_OR_JS_STRUCT,
                cd.blacklist_reasons,
                f"{kind} should be BL6",
            )
            self.assertFalse(cd.route_d_eligible)

    def test_bl7_head_and_sugarcube_are_t3(self) -> None:
        head_cd = self.classify(
            [make_directive("replace", find="HEAD_ANCHOR", replace="X")]
        )[0]
        self.assertIn(BlacklistReason.BL7_ENGINE_CORE_OR_HEAD, head_cd.blacklist_reasons)
        self.assertEqual(head_cd.tier, Tier.T3)
        self.assertEqual(head_cd.strategy, RouteStrategy.MANUAL_T3)
        self.assertFalse(head_cd.route_d_eligible)
        self.assertTrue(any(loc.region == "head" for loc in head_cd.locations))

        engine_cd = self.classify(
            [make_directive("replace", find="ENGINE_ANCHOR", replace="X")]
        )[0]
        self.assertIn(BlacklistReason.BL7_ENGINE_CORE_OR_HEAD, engine_cd.blacklist_reasons)
        self.assertEqual(engine_cd.tier, Tier.T3)
        self.assertEqual(engine_cd.strategy, RouteStrategy.MANUAL_T3)
        self.assertTrue(any(loc.region == "sugarcube" for loc in engine_cd.locations))

    def test_bl8_encrypted_is_blocked(self) -> None:
        encrypted_mod = make_mod(
            [make_directive("replace", find="Event content OLD", replace="X")],
            encrypted=True,
        )
        cd = classify_directives([encrypted_mod], self.index)[0]
        self.assertIn(BlacklistReason.BL8_KITTY_ENCODE_ENCRYPTED, cd.blacklist_reasons)
        self.assertEqual(cd.tier, Tier.BLOCKED)
        self.assertEqual(cd.strategy, RouteStrategy.REJECTED)
        self.assertFalse(cd.route_d_eligible)

    def test_route_d_whitelist(self) -> None:
        whitelist_directives = [
            make_directive("replace", find="Event content OLD", replace="NEW"),
            make_directive("legacy_replace", find="Event content OLD", replace="NEW"),
            make_directive("replace_in_passage", target="GamePassage", find="Hello", replace="Hi"),
            make_directive("delete_in_passage", target="EventPassage2", find="Second OLD"),
            make_directive("prepend_to_passage", target="PassageFooter", replace="PRE"),
            make_directive("append_to_passage", target="PassageFooter", replace="POST"),
            make_directive("insert_before", target="Event content OLD", find="Event content OLD", replace="BEFORE"),
            make_directive("insert_after", target="Event content OLD", find="Event content OLD", replace="AFTER"),
            make_directive("add_passage", target="BrandNewPassage", replace="Body", passage_meta={"name": "BrandNewPassage", "tags": []}),
            make_directive("clone_passage", target="EventPassage", secondary_target="EventClone"),
        ]
        for directive in whitelist_directives:
            cd = self.classify([directive])[0]
            self.assertTrue(
                cd.route_d_eligible,
                f"{directive.kind} should be route_d_eligible; blacklists={cd.blacklist_reasons}",
            )
            self.assertEqual(cd.blacklist_reasons, [])

        blocked = [
            make_directive("insert_before", target="Event content OLD", find="Event content OLD", replace="X", modifiers=["ONCE"]),
            make_directive("insert_after", target="Event content OLD", find="Event content OLD", replace="X", modifiers=["typeof:setup.hookTarget"]),
            make_directive("clone_passage", target="MissingSource", secondary_target="Clone"),
            make_directive("hook", target="setup.hookTarget", sub_sections={"after": "return;"}),
            make_directive("wrap_passage", target="PassageFooter", sub_sections={"before": "A", "after": "B"}),
        ]
        for directive in blocked:
            cd = self.classify([directive])[0]
            self.assertFalse(
                cd.route_d_eligible,
                f"{directive.kind} ({directive.modifiers}) should NOT be route_d_eligible",
            )

    def test_route_d_strategy_selection(self) -> None:
        complex_kinds = [
            make_directive("replace", find="Event content OLD", replace="NEW"),
            make_directive("legacy_replace", find="Event content OLD", replace="NEW"),
            make_directive("replace_in_passage", target="GamePassage", find="Hello", replace="Hi"),
            make_directive("insert_before", target="Event content OLD", find="Event content OLD", replace="B"),
            make_directive("insert_after", target="Event content OLD", find="Event content OLD", replace="A"),
        ]
        for directive in complex_kinds:
            without = self.classify([directive], enable_route_d=False)[0]
            with_d = self.classify([directive], enable_route_d=True)[0]
            self.assertNotEqual(without.strategy, RouteStrategy.ROUTE_D)
            self.assertEqual(with_d.strategy, RouteStrategy.ROUTE_D)
            self.assertEqual(with_d.tier, Tier.T2)

        non_complex = [
            make_directive("add_passage", target="NewP", replace="Body", passage_meta={"name": "NewP", "tags": []}),
            make_directive("clone_passage", target="EventPassage", secondary_target="EventClone"),
            make_directive("delete_in_passage", target="EventPassage2", find="Second OLD"),
            make_directive("prepend_to_passage", target="PassageFooter", replace="PRE"),
            make_directive("append_to_passage", target="PassageFooter", replace="POST"),
        ]
        for directive in non_complex:
            cd = self.classify([directive], enable_route_d=True)[0]
            self.assertTrue(cd.route_d_eligible)
            self.assertNotEqual(cd.strategy, RouteStrategy.ROUTE_D)

        # Missing/drifted anchor: never Route D eligible nor selected.
        missing = self.classify(
            [make_directive("replace", find="NO_SUCH_ANCHOR_XYZ", replace="NEW")],
            enable_route_d=True,
        )[0]
        self.assertFalse(missing.route_d_eligible)
        self.assertNotEqual(missing.strategy, RouteStrategy.ROUTE_D)
        self.assertTrue(any("drift" in d.lower() for d in missing.diagnostics))

    def test_tier_and_strategy_matrix(self) -> None:
        expectations = {
            "hook": (Tier.T1, RouteStrategy.RUNTIME_HOOK),
            "add_javascript": (Tier.T1, RouteStrategy.STATIC),
            "add_css": (Tier.T1, RouteStrategy.STATIC),
            "add_function": (Tier.T1, RouteStrategy.STATIC),
            "add_events": (Tier.T1, RouteStrategy.RUNTIME_BRIDGE),
            "append_array": (Tier.T1, RouteStrategy.RUNTIME_BRIDGE),
            "insert_into_array": (Tier.T1, RouteStrategy.RUNTIME_BRIDGE),
            "insert_into_object": (Tier.T1, RouteStrategy.RUNTIME_BRIDGE),
            "merge_into_object": (Tier.T1, RouteStrategy.RUNTIME_BRIDGE),
            "append_function_to_class": (Tier.T1, RouteStrategy.RUNTIME_BRIDGE),
            "append_variable_to_class": (Tier.T1, RouteStrategy.RUNTIME_BRIDGE),
            "add_variable": (Tier.T1, RouteStrategy.STATIC),
            "add_storyvar": (Tier.T1, RouteStrategy.STATIC),
            "add_passage": (Tier.T1, RouteStrategy.STATIC),
            "add_tag_to_passage": (Tier.T2, RouteStrategy.RUNTIME_BRIDGE),
            "remove_tag_from_passage": (Tier.T2, RouteStrategy.RUNTIME_BRIDGE),
            "rename_passage": (Tier.T2, RouteStrategy.RUNTIME_BRIDGE),
            "move_passage": (Tier.T2, RouteStrategy.RUNTIME_BRIDGE),
            "replace_in_all_passages": (Tier.T2, RouteStrategy.STATIC),
            "replace_function": (Tier.T2, RouteStrategy.STATIC),
            "replace_function_signature": (Tier.T2, RouteStrategy.STATIC),
            "insert_into_function": (Tier.T2, RouteStrategy.STATIC),
            "replace_in_function": (Tier.T2, RouteStrategy.STATIC),
            "delete_in_passage": (Tier.T1, RouteStrategy.STATIC),
            "replace_in_passage": (Tier.T1, RouteStrategy.STATIC),
            "prepend_to_passage": (Tier.T1, RouteStrategy.STATIC),
            "append_to_passage": (Tier.T1, RouteStrategy.STATIC),
            "wrap_passage": (Tier.T1, RouteStrategy.STATIC),
            "delete_span": (Tier.T1, RouteStrategy.STATIC),
            "replace": (Tier.T1, RouteStrategy.STATIC),
            "legacy_replace": (Tier.T1, RouteStrategy.STATIC),
        }
        args_by_kind: dict[str, dict[str, Any]] = {
            "hook": {"target": "setup.hookTarget", "sub_sections": {"after": "return;"}},
            "add_javascript": {"replace": "setup.testJs = 1;"},
            "add_css": {"replace": ".x { color: red; }"},
            "add_function": {"target": "setup.newFn", "replace": "setup.newFn = function () { return 1; };"},
            "add_events": {"replace": "{ id: 'e', trigger: function () { return true; } }"},
            "append_array": {"target": "myArray", "replace": "3"},
            "insert_into_array": {"target": "myArray", "replace": "3"},
            "insert_into_object": {"target": "setup.people", "replace": "extra: 1"},
            "merge_into_object": {"target": "setup.people", "replace": "extra: 1"},
            "append_function_to_class": {"target": "PersonClass", "replace": "greet() { return 'hi'; }"},
            "append_variable_to_class": {"target": "PersonClass", "replace": "label = 'p';"},
            "add_variable": {"target": "testVar", "replace": "1"},
            "add_storyvar": {"target": "testStoryVar", "replace": "[]"},
            "add_passage": {"target": "TierPassage", "replace": "Body", "passage_meta": {"name": "TierPassage", "tags": []}},
            "add_tag_to_passage": {"target": "EventPassage", "find": "newtag"},
            "remove_tag_from_passage": {"target": "EventPassage", "find": "event"},
            "rename_passage": {"target": "EventsOnly", "secondary_target": "EventsRenamed"},
            "move_passage": {"target": "EventsOnly", "secondary_target": "EventsMoved"},
            "replace_in_all_passages": {"target": "event", "find": "OLD", "replace": "NEW"},
            "replace_function": {"target": "setup.hookTarget", "replace": "return a * b;"},
            "replace_function_signature": {"target": "setup.hookTarget", "replace": "a, b, c"},
            "insert_into_function": {"target": "setup.hookTarget", "find": "return a + b;", "replace": "const extra = 1;"},
            "replace_in_function": {"target": "setup.hookTarget", "find": "return a + b;", "replace": "return a * b;"},
            "delete_in_passage": {"target": "EventPassage2", "find": "Second OLD"},
            "replace_in_passage": {"target": "GamePassage", "find": "Hello", "replace": "Hi"},
            "prepend_to_passage": {"target": "PassageFooter", "replace": "PRE"},
            "append_to_passage": {"target": "PassageFooter", "replace": "POST"},
            "wrap_passage": {"target": "PassageFooter", "sub_sections": {"before": "A", "after": "B"}},
            "delete_span": {"target": "Second", "find": "Second", "secondary_target": "OLD"},
            "replace": {"find": "Event content OLD", "replace": "NEW"},
            "legacy_replace": {"find": "Event content OLD", "replace": "NEW"},
        }
        for kind, (tier, strategy) in expectations.items():
            cd = self.classify([make_directive(kind, **args_by_kind[kind])])[0]
            self.assertEqual(cd.tier, tier, f"{kind} tier")
            self.assertEqual(cd.strategy, strategy, f"{kind} strategy")

        forbidden = self.classify(
            [make_directive("add_passage", target="Bad:Name", replace="Body", passage_meta={"name": "Bad:Name", "tags": []})]
        )[0]
        self.assertEqual(forbidden.tier, Tier.T2)
        self.assertEqual(forbidden.strategy, RouteStrategy.RUNTIME_BRIDGE)

    def test_version_drift_and_package_declared_anchors(self) -> None:
        drift = self.classify(
            [make_directive("replace", find="NO_SUCH_ANCHOR_XYZ", replace="NEW")]
        )[0]
        text = " ".join(drift.diagnostics)
        self.assertRegex(text, r"(?i)version drift")
        self.assertRegex(text, r"(?i)not found")

        hook_drift = self.classify(
            [make_directive("hook", target="noSuchBaselineFn", sub_sections={"after": "return;"})]
        )[0]
        self.assertTrue(any("not found" in d for d in hook_drift.diagnostics))

        tag_drift = self.classify(
            [make_directive("add_tag_to_passage", target="NoSuchPassage", find="tag")]
        )[0]
        self.assertTrue(any("not found" in d for d in tag_drift.diagnostics))

        # Add Function then Hook on the same newly-added function: no drift noise.
        declared = self.classify(
            [
                make_directive("add_function", target="setup.brandNewFn", replace="setup.brandNewFn = function () { return 1; };"),
                make_directive("hook", target="setup.brandNewFn", sub_sections={"after": "return;"}),
            ]
        )
        self.assertFalse(any("not found" in d for d in declared[0].diagnostics))
        self.assertFalse(any("not found" in d for d in declared[1].diagnostics))

        # Clone destination + Add Tag on it: no drift noise.
        cloned = self.classify(
            [
                make_directive("clone_passage", target="EventPassage", secondary_target="EventClone"),
                make_directive("add_tag_to_passage", target="EventClone", find="tag"),
            ]
        )
        self.assertFalse(any("not found" in d for d in cloned[1].diagnostics))

    def test_version_guard_semantic_fix(self) -> None:
        cd = self.classify(
            [
                make_directive(
                    "add_variable",
                    target="v",
                    replace="1",
                    guards=[GuardClause("if_version_at_least", "v0.8.5e")],
                )
            ]
        )[0]
        self.assertTrue(any("GameVersion" in s for s in cd.semantic_fixes))
        self.assertTrue(any("GameVersion" in s for s in cd.semantic_fixes))

    def test_semantic_fixes_populated(self) -> None:
        cases = {
            "replace_in_all_passages": (
                {"target": "event", "find": "OLD", "replace": "NEW"},
                "C#",
            ),
            "hook": ({"target": "setup.hookTarget", "sub_sections": {"after": "return;"}}, "ai"),
            "add_storyvar": ({"target": "sv", "replace": "1"}, "Save.onLoad.add"),
            "merge_into_object": ({"target": "setup.people", "replace": "x: 1"}, "comma"),
            "add_passage": ({"target": "P", "replace": "b", "passage_meta": {"name": "P", "tags": []}}, "unescape"),
        }
        for kind, (kwargs, needle) in cases.items():
            cd = self.classify([make_directive(kind, **kwargs)])[0]
            joined = " ".join(cd.semantic_fixes).lower()
            self.assertIn(needle.lower(), joined, f"{kind} semantic_fixes missing {needle!r}")


class EmitterPassageTests(BaseKp2mlTest):
    def test_add_passage_exact_once_unescape_and_e_tags(self) -> None:
        directive = make_directive(
            "add_passage",
            target="SmokePassage",
            replace="<e>\nHello &amp;lt;b&amp;gt; &lt;&lt;set $x to 1&gt;&gt;\n</e>",
            passage_meta={"name": "SmokePassage", "tags": ["event", "nobr"]},
        )
        pkg, _ = self.emit([directive])
        twee_path = f"twee/kp_{pkg.mod_slug}_passages.twee"
        self.assertIn(twee_path, pkg.boot_json["tweeFileList"])
        content = pkg.files[twee_path]
        self.assertTrue(content.startswith(":: SmokePassage [event nobr]\n"))
        self.assertIn("Hello &lt;b&gt; <<set $x to 1>>", content)
        self.assertNotIn("<b>", content)  # must NOT double-unescape
        self.assertNotIn("<e>", content)
        self.assertNotIn("</e>", content)

    def test_add_passage_forbidden_chars_downgrade(self) -> None:
        names = ["Bad:Name", 'Bad"Name', "Bad/Name", "Bad[Name]", "Bad]Name", r"Bad\Name"]
        directives = [
            make_directive(
                "add_passage",
                target=name,
                replace=f"Body for {name}",
                passage_meta={"name": name, "tags": ["t"]},
            )
            for name in names
        ]
        pkg, classified = self.emit(directives)
        for cd in classified:
            self.assertEqual(cd.strategy, RouteStrategy.RUNTIME_BRIDGE)
            self.assertEqual(cd.tier, Tier.T2)
        self.assertEqual(pkg.boot_json["tweeFileList"], [])
        preload = pkg.boot_json.get("scriptFileList_preload", [])
        self.assertEqual(len(preload), 1)
        preload_text = pkg.files[preload[0]]
        self.assertIn("updatePassageDataMany", preload_text)
        self.assertEqual(preload_text.count("{ const _x = { name:"), len(names))
        for name in names:
            self.assertIn(json.dumps(name, ensure_ascii=False)[1:-1], preload_text)

    def test_add_javascript_and_css_namespaced(self) -> None:
        directives = [
            make_directive("add_javascript", replace="setup.myMod = { ok: true };"),
            make_directive("add_css", replace=".kp-test { color: blue; }"),
        ]
        pkg, _ = self.emit(directives)
        slug = pkg.mod_slug
        user_js_path = f"src/kp_{slug}_user.js"
        css_path = f"style/kp_{slug}.css"
        self.assertIn(user_js_path, pkg.boot_json["scriptFileList"])
        self.assertIn(css_path, pkg.boot_json["styleFileList"])
        user_js = pkg.files[user_js_path]
        self.assertTrue(user_js.startswith(";(function () {"))
        self.assertIn("'use strict';", user_js)
        self.assertIn("setup.myMod = { ok: true };", user_js)
        self.assertIn(".kp-test { color: blue; }", pkg.files[css_path])
        # Never collides with vanilla module names.
        for rel in pkg.boot_json["scriptFileList"]:
            self.assertIn(f"kp_{slug}", rel)
        for rel in pkg.boot_json["styleFileList"]:
            self.assertIn(f"kp_{slug}", rel)

    def test_add_function_same_mod_edits_and_hooks(self) -> None:
        directives = [
            make_directive(
                "add_function",
                target="setup.newHelper",
                replace="setup.newHelper = function (a, b) {\n  return a + b;\n};",
            ),
            make_directive(
                "insert_into_function",
                target="setup.newHelper",
                find="return a + b;",
                replace="const extra = 1;\n  return a + b + extra;",
            ),
            make_directive(
                "hook",
                target="setup.newHelper",
                sub_sections={"after": "window.__newHelperHooked = true;"},
            ),
        ]
        pkg, classified = self.emit(directives)
        self.assertFalse(any("not found" in d for d in classified[1].diagnostics))
        self.assertFalse(any("not found" in d for d in classified[2].diagnostics))
        user_js = pkg.files[f"src/kp_{pkg.mod_slug}_user.js"]
        self.assertIn("setup.newHelper", user_js)
        self.assertIn("const extra = 1;", user_js)
        self.assertIn("return a + b + extra;", user_js)
        self.assertIn("window.__newHelperHooked = true;", user_js)
        # after-hook folded into the function body; no separate runtime hook op.
        for path, content in pkg.files.items():
            if path.endswith("_runtime.js"):
                self.assertNotIn("kpHook(\"setup.newHelper\"", content)

    def test_add_storyvar_and_variable_no_savestatefields(self) -> None:
        directives = [
            make_directive("add_storyvar", target="myStoryVar", replace="[]"),
            make_directive("add_variable", target="myVar", replace="42"),
        ]
        pkg, _ = self.emit(directives)
        blob = all_boot_text(pkg)
        self.assertNotIn("saveStateFields", blob)
        rules = self.twee_rules(pkg)
        self.assertTrue(any(r.get("passage") == "StoryInit" for r in rules))
        story_rules = [r for r in rules if r.get("passage") == "StoryInit"]
        self.assertEqual(len(story_rules), 2)
        for rule in story_rules:
            self.assertEqual(rule.get("findRegex"), "^")
            self.assertIn("<<set $$", rule["replace"])
            self.assertTrue(rule["replace"].endswith("\n"))
        self.assertTrue(
            any("<<set $$myStoryVar to []>>" in r["replace"] for r in story_rules)
        )
        self.assertTrue(
            any("<<set $$myVar to 42>>" in r["replace"] for r in story_rules)
        )
        deps = {d["modName"]: d["version"] for d in pkg.boot_json.get("dependenceInfo", [])}
        self.assertEqual(deps.get("TweeReplacer"), "^1.6.0")
        runtime = pkg.files[f"src/kp_{pkg.mod_slug}_runtime.js"]
        self.assertIn("kpEnsureStoryVar", runtime)
        self.assertIn("onLoad", runtime)
        self.assertIn("myStoryVar", runtime)
        self.assertIn("myVar", runtime)

    def test_replace_in_all_passages_exact_tag(self) -> None:
        directive = make_directive(
            "replace_in_all_passages",
            target="event",
            find="OLD",
            replace="NEW",
        )
        pkg, _ = self.emit([directive])
        rules = self.twee_rules(pkg)
        passages = [r["passage"] for r in rules]
        self.assertEqual(sorted(passages), ["EventPassage", "EventPassage2"])
        self.assertNotIn("EventsOnly", passages)  # tag "eventual" must not prefix-match
        for rule in rules:
            self.assertEqual(rule.get("findString"), "OLD")
            self.assertEqual(rule.get("replace"), "NEW")
            self.assertTrue(rule.get("all"))
        deps = {d["modName"] for d in pkg.boot_json.get("dependenceInfo", [])}
        self.assertIn("TweeReplacer", deps)

    def test_replace_in_all_passages_empty_replace_bypass(self) -> None:
        directive = make_directive(
            "replace_in_all_passages", target="event", find="OLD", replace=""
        )
        pkg, _ = self.emit([directive])
        rules = self.twee_rules(pkg)
        self.assertEqual(len(rules), 2)
        for rule in rules:
            self.assertEqual(rule.get("replace"), "$1")
            self.assertEqual(rule.get("findRegex"), "(?:OLD)()")
            self.assertTrue(rule.get("all"))
        self.assertEqual(walk_falsy_replace(pkg.boot_json), [])

    def test_replace_in_all_passages_guarded_is_runtime_preload(self) -> None:
        directive = make_directive(
            "replace_in_all_passages",
            target="event",
            find="OLD",
            replace="NEW",
            guards=[GuardClause("if_mod_loaded", "Other.mod")],
        )
        pkg, _ = self.emit([directive])
        self.assertEqual(self.twee_rules(pkg), [])
        preload = pkg.files[f"src/kp_{pkg.mod_slug}_preload.js"]
        self.assertIn("if_mod_loaded", preload)
        self.assertIn("Other.mod", preload)
        self.assertIn('includes("event")', preload)
        self.assertIn('"OLD"', preload)
        self.assertIn('"NEW"', preload)

    def test_prepend_append_wrap_passage_use_twee_replacer(self) -> None:
        directives = [
            make_directive("prepend_to_passage", target="PassageFooter", replace="PRE $&"),
            make_directive("append_to_passage", target="PassageFooter", replace="POST"),
            make_directive(
                "wrap_passage",
                target="GamePassage",
                sub_sections={"before": "BEFORE", "after": "AFTER"},
            ),
        ]
        pkg, _ = self.emit(directives)
        rules = self.twee_rules(pkg)
        by_passage: dict[str, list[dict[str, Any]]] = {}
        for rule in rules:
            by_passage.setdefault(rule["passage"], []).append(rule)

        prepend = [r for r in by_passage.get("PassageFooter", []) if r.get("findRegex") == "^"]
        append = [r for r in by_passage.get("PassageFooter", []) if r.get("findRegex") == "$"]
        wrap = [r for r in by_passage.get("GamePassage", []) if r.get("findRegex") == "^([\\s\\S]*)$"]
        self.assertTrue(prepend, "prepend rule missing")
        self.assertTrue(append, "append rule missing")
        self.assertTrue(wrap, "wrap rule missing")
        # Literal payloads escape $ as $$ (TweeReplacer replacement-string semantics).
        self.assertEqual(prepend[0]["replace"], "PRE $$&")
        self.assertEqual(wrap[0]["replace"], "BEFORE$1AFTER")
        boot_text = json.dumps(pkg.boot_json)
        self.assertNotIn("TweePrefixPostfixAddon", boot_text)
        self.assertNotIn("TweePrefixPostfixAddon", all_boot_text(pkg))

    def test_guarded_prepend_append_wrap_is_preload_runtime(self) -> None:
        directives = [
            make_directive(
                "prepend_to_passage",
                target="PassageFooter",
                replace="PRE",
                guards=[GuardClause("if_passage_exists", "PassageFooter")],
            ),
            make_directive(
                "append_to_passage",
                target="PassageFooter",
                replace="POST",
                guards=[GuardClause("if_passage_exists", "PassageFooter")],
            ),
            make_directive(
                "wrap_passage",
                target="GamePassage",
                sub_sections={"before": "B", "after": "A"},
                guards=[GuardClause("if_passage_exists", "GamePassage")],
            ),
        ]
        pkg, _ = self.emit(directives)
        self.assertEqual(self.twee_rules(pkg), [])
        preload = pkg.files[f"src/kp_{pkg.mod_slug}_preload.js"]
        self.assertIn("if_passage_exists", preload)
        self.assertIn('"PassageFooter"', preload)
        self.assertIn('"GamePassage"', preload)
        self.assertIn("PRE", preload)
        self.assertIn("POST", preload)


class EmitterDeletionTests(BaseKp2mlTest):
    def boot_addon_names(self, pkg: Any) -> list[str]:
        return [a.get("modName", "") for a in pkg.boot_json.get("addonPlugin", [])]

    def test_delete_in_passage_uses_core_replace_patch_to_empty(self) -> None:
        directive = make_directive(
            "delete_in_passage", target="EventPassage2", find="Second OLD"
        )
        pkg, _ = self.emit([directive])
        patches = self.patch_json(pkg)
        self.assertIn(
            {"passageName": "EventPassage2", "from": "Second OLD", "to": ""},
            patches["twee"],
        )
        patch_path = f"patches/kp_{pkg.mod_slug}_replace.json"
        self.assertIn(patch_path, pkg.boot_json["replacePatchList"])
        self.assertIn(patch_path, pkg.boot_json["additionFile"])
        self.assertNotIn("ReplacePatcher", self.boot_addon_names(pkg))
        self.assertEqual(walk_falsy_replace(pkg.boot_json), [])

    def test_delete_in_passage_missing_anchor_uses_empty_capture_group(self) -> None:
        directive = make_directive(
            "delete_in_passage", target="EventPassage2", find="MISSING_ANCHOR"
        )
        pkg, _ = self.emit([directive])
        rules = self.twee_rules(pkg)
        self.assertEqual(len(rules), 1)
        rule = rules[0]
        self.assertEqual(rule["passage"], "EventPassage2")
        self.assertEqual(rule["replace"], "$1")
        self.assertEqual(rule["findRegex"], "(?:MISSING_ANCHOR)()")
        self.assertTrue(rule["all"])
        self.assertEqual(walk_falsy_replace(pkg.boot_json), [])
        self.assertNotIn('"replace": ""', json.dumps(pkg.boot_json))
        deps = {d["modName"]: d["version"] for d in pkg.boot_json["dependenceInfo"]}
        self.assertEqual(deps.get("TweeReplacer"), "^1.6.0")
        self.assertIn("TweeReplacer", self.boot_addon_names(pkg))

    def test_delete_span_static_passage_and_js(self) -> None:
        directives = [
            make_directive(
                "delete_span",
                target="Second",
                find="Second",
                secondary_target="OLD",
            ),
            make_directive(
                "delete_span",
                target="var worldAnchor",
                find="var worldAnchor",
                secondary_target=";",
            ),
        ]
        pkg, _ = self.emit(directives)
        patches = self.patch_json(pkg)
        self.assertIn(
            {"passageName": "EventPassage2", "from": "Second OLD", "to": ""},
            patches["twee"],
        )
        self.assertIn(
            {"fileName": "worldgen.js", "from": 'var worldAnchor = "WORLD_ANCHOR";', "to": ""},
            patches["js"],
        )

    def test_delete_block_passage_uses_preload_delete_passage(self) -> None:
        directive = make_directive("delete_block", target="EventsOnly")
        pkg, _ = self.emit([directive])
        preload = pkg.files[f"src/kp_{pkg.mod_slug}_preload.js"]
        self.assertIn('map.delete("EventsOnly")', preload)

    def test_no_forbidden_addons_anywhere(self) -> None:
        directives = [
            make_directive("delete_in_passage", target="EventPassage2", find="MISSING_ANCHOR"),
            make_directive("prepend_to_passage", target="PassageFooter", replace="PRE"),
            make_directive("add_css", replace=".x { color: red; }"),
        ]
        pkg, _ = self.emit(directives)
        names = self.boot_addon_names(pkg)
        for forbidden in (
            "ReplacePatcher",
            "TweePrefixPostfixAddon",
            "ModuleCssReplacer",
        ):
            self.assertNotIn(forbidden, names)
            self.assertNotIn(f'"modName": "{forbidden}"', json.dumps(pkg.boot_json))
        deps = {d["modName"] for d in pkg.boot_json.get("dependenceInfo", [])}
        for name in names:
            self.assertIn(name, deps, f"addon {name} missing from dependenceInfo")


class EmitterGuardAndRouteDTests(BaseKp2mlTest):
    def test_if_version_at_least_adds_gameversion_dependency(self) -> None:
        directive = make_directive(
            "add_storyvar",
            target="verVar",
            replace="1",
            guards=[GuardClause("if_version_at_least", "v0.8.5e")],
        )
        pkg, _ = self.emit([directive])
        deps = pkg.boot_json.get("dependenceInfo", [])
        self.assertIn(
            {"modName": "GameVersion", "version": ">=0.8.5-e"},
            deps,
        )
        runtime = pkg.files[f"src/kp_{pkg.mod_slug}_runtime.js"]
        self.assertIn("if_version_at_least", runtime)
        self.assertIn("v0.8.5e", runtime)

    def test_static_guard_false_skips_directive(self) -> None:
        directives = [
            make_directive(
                "delete_in_passage",
                target="EventPassage2",
                find="Second OLD",
                guards=[GuardClause("if_exists", "NOT_PRESENT_XYZ")],
            ),
            make_directive(
                "delete_in_passage",
                target="EventPassage2",
                find="Second OLD",
                guards=[GuardClause("if_exists", "Second OLD")],
            ),
        ]
        pkg, _ = self.emit(directives)
        patches = self.patch_json(pkg)
        self.assertEqual(len(patches["twee"]), 1)
        self.assertTrue(any("guard not satisfied" in w for w in pkg.warnings))

    def test_guarded_add_passage_uses_runtime_preload(self) -> None:
        directive = make_directive(
            "add_passage",
            target="GuardedPassage",
            replace="Guarded body",
            passage_meta={"name": "GuardedPassage", "tags": ["g"]},
            guards=[GuardClause("if_mod_loaded", "Other.mod")],
        )
        pkg, classified = self.emit([directive])
        self.assertEqual(classified[0].tier, Tier.T2)
        self.assertEqual(classified[0].strategy, RouteStrategy.RUNTIME_BRIDGE)
        self.assertEqual(pkg.boot_json["tweeFileList"], [])
        preload = pkg.files[f"src/kp_{pkg.mod_slug}_preload.js"]
        self.assertIn("GuardedPassage", preload)
        self.assertIn("if_mod_loaded", preload)

        static_guard = make_directive(
            "add_passage",
            target="StaticGuardPassage",
            replace="Static body",
            passage_meta={"name": "StaticGuardPassage", "tags": []},
            guards=[GuardClause("if_exists", "Event content OLD")],
        )
        pkg2, classified2 = self.emit([static_guard])
        self.assertEqual(classified2[0].tier, Tier.T1)
        self.assertEqual(classified2[0].strategy, RouteStrategy.STATIC)
        self.assertIn("StaticGuardPassage", pkg2.files[f"twee/kp_{pkg2.mod_slug}_passages.twee"])

    def test_route_d_result_merge_and_skip_duplicate(self) -> None:
        directives = [
            make_directive("replace", find="Event content OLD", replace="DIRECT_NEW"),
            make_directive(
                "add_passage",
                target="StaticPassage",
                replace="Static body",
                passage_meta={"name": "StaticPassage", "tags": []},
            ),
        ]
        result = RouteDResult(
            success=True,
            js_patches=[
                {
                    "name": "worldgen.js",
                    "fileName": "worldgen.js",
                    "from": 'var worldAnchor = "WORLD_ANCHOR";',
                    "to": 'var worldAnchor = "RD_JS";',
                }
            ],
            css_patches=[
                {
                    "name": "style.css",
                    "fileName": "style.css",
                    "from": ".anchorCss { display: block; }",
                    "to": ".anchorCss { display: none; }",
                }
            ],
            twee_patches=[
                {
                    "name": "GamePassage",
                    "passageName": "GamePassage",
                    "from": "Hello",
                    "to": "RD_HELLO",
                }
            ],
            extracted_js_tails=["setup.rdTail = 1;"],
            extracted_css_tails=[".rd-tail { color: green; }"],
            added_passages=[
                {"name": "RDPassage", "tags": ["rd"], "content": "RD body &amp; more"},
                {"name": "Bad:RD", "tags": [], "content": "Bad RD body"},
            ],
            audit={"kept": 10},
        )
        pkg, classified = self.emit(
            directives, enable_route_d=True, route_d_result=result
        )
        self.assertEqual(classified[0].strategy, RouteStrategy.ROUTE_D)
        patches = self.patch_json(pkg)
        # Direct replace was delegated -> not emitted by Route C.
        self.assertFalse(
            any(p.get("passageName") == "EventPassage" for p in patches["twee"])
        )
        # Route D patches merged.
        self.assertTrue(
            any(p.get("fileName") == "worldgen.js" and p["to"] == 'var worldAnchor = "RD_JS";' for p in patches["js"])
        )
        self.assertTrue(
            any(p.get("fileName") == "style.css" and p["to"] == ".anchorCss { display: none; }" for p in patches["css"])
        )
        self.assertTrue(
            any(p.get("passageName") == "GamePassage" and p["to"] == "RD_HELLO" for p in patches["twee"])
        )
        # Extracted tails merged into user js/css.
        user_js = pkg.files[f"src/kp_{pkg.mod_slug}_user.js"]
        self.assertIn("setup.rdTail = 1;", user_js)
        self.assertIn(".rd-tail { color: green; }", pkg.files[f"style/kp_{pkg.mod_slug}.css"])
        # Added passages + forbidden name downgrade.
        twee = pkg.files[f"twee/kp_{pkg.mod_slug}_passages.twee"]
        self.assertIn(":: StaticPassage", twee)
        self.assertIn(":: RDPassage [rd]", twee)
        self.assertIn("RD body &amp; more", twee)  # decoded once by Route D; not double-unescaped
        preload = pkg.files[f"src/kp_{pkg.mod_slug}_preload.js"]
        self.assertIn('"Bad:RD"', preload)
        self.assertIn("updatePassageDataMany", preload)
        self.assertTrue(pkg.route_d_summary.get("success"))
        self.assertEqual(pkg.route_d_summary.get("js_patches"), 1)

    def test_route_d_failure_falls_back_to_route_c_emission(self) -> None:
        directives = [
            make_directive("replace", find="Event content OLD", replace="DIRECT_NEW")
        ]
        result = RouteDResult(success=False, skipped_reason="oracle failed", errors=["boom"])
        pkg, classified = self.emit(
            directives, enable_route_d=True, route_d_result=result
        )
        self.assertEqual(classified[0].strategy, RouteStrategy.ROUTE_D)
        patches = self.patch_json(pkg)
        self.assertIn(
            {"passageName": "EventPassage", "from": "Event content OLD", "to": "DIRECT_NEW"},
            patches["twee"],
        )
        self.assertFalse(pkg.route_d_summary.get("success"))


class PackagingTests(BaseKp2mlTest):
    def make_rich_package(self) -> Any:
        directives = [
            make_directive("add_javascript", replace="setup.rich = { loaded: true };"),
            make_directive("add_css", replace=".kp-rich { color: red; }"),
            make_directive(
                "add_passage",
                target="RichPassage",
                replace="<e>\nRich &amp; body\n</e>",
                passage_meta={"name": "RichPassage", "tags": ["rich"]},
            ),
            make_directive("add_storyvar", target="richVar", replace="[]"),
            make_directive("hook", target="setup.hookTarget", sub_sections={"after": "window.__rich = true;"}),
            make_directive("delete_in_passage", target="EventPassage2", find="Second OLD"),
            make_directive("prepend_to_passage", target="PassageFooter", replace="PRE"),
            make_directive("replace_in_all_passages", target="event", find="OLD", replace="NEW"),
            make_directive("merge_into_object", target="setup.people", replace="added: 1"),
            make_directive("add_tag_to_passage", target="GamePassage", find="tagx"),
        ]
        pkg, _ = self.emit(directives, name="RichMod", version="1.2.3")
        return pkg

    def test_full_package_passes_cot_pack_strict(self) -> None:
        require_cot_pack(self)
        pkg = self.make_rich_package()
        with tempfile.TemporaryDirectory(prefix="kp2ml-pack-") as d:
            out_dir = Path(d) / "mod"
            zip_path = Path(d) / "RichMod.mod.zip"
            returned, notes = pack_mod_zip(
                pkg, out_dir, zip_path=zip_path, run_cot_pack_strict=True
            )
            self.assertEqual(Path(returned).resolve(), zip_path.resolve())
            self.assertEqual(notes, [])
            self.assertTrue(zip_path.is_file())
            with zipfile.ZipFile(zip_path) as zf:
                self.assertIsNone(zf.testzip())
                names = zf.namelist()
                self.assertEqual(names[0], "boot.json")
                self.assertTrue(all(".." not in n and not n.startswith("/") for n in names))
                boot = json.loads(zf.read("boot.json").decode("utf-8"))
                self.assertEqual(boot["name"], "RichMod")
                self.assertEqual(boot["version"], "1.2.3")
                for key in (
                    "styleFileList",
                    "scriptFileList",
                    "tweeFileList",
                    "imgFileList",
                    "additionFile",
                ):
                    self.assertIn(key, boot)
                self.assertEqual(boot["additionFile"][0], "README.md")
                self.assertIn("migration-report.md", boot["additionFile"])
                # Every referenced file is present in the archive.
                for key in (
                    "styleFileList",
                    "scriptFileList",
                    "tweeFileList",
                    "additionFile",
                    "scriptFileList_preload",
                    "replacePatchList",
                ):
                    for rel in boot.get(key, []):
                        self.assertIn(rel, names)
                # TweeReplacer dependency declared.
                deps = {dep["modName"]: dep["version"] for dep in boot.get("dependenceInfo", [])}
                self.assertEqual(deps.get("TweeReplacer"), "^1.6.0")
                addon_names = [a["modName"] for a in boot.get("addonPlugin", [])]
                for name in addon_names:
                    self.assertIn(name, deps)
                # No BOM anywhere.
                for name in names:
                    self.assertFalse(zf.read(name).startswith(b"\xef\xbb\xbf"), name)

    def test_deterministic_zip_hash_two_runs(self) -> None:
        pkg = self.make_rich_package()
        hashes = []
        with tempfile.TemporaryDirectory(prefix="kp2ml-det-") as d:
            for run in (1, 2):
                out_dir = Path(d) / f"mod{run}"
                zip_path = Path(d) / f"RichMod-{run}.mod.zip"
                returned, _ = pack_mod_zip(
                    pkg, out_dir, zip_path=zip_path, run_cot_pack_strict=True
                )
                hashes.append(hashlib.sha256(Path(returned).read_bytes()).hexdigest())
        self.assertEqual(hashes[0], hashes[1])

    def test_write_mod_directory_strips_bom_and_normalizes_lf(self) -> None:
        pkg = self.make_rich_package()
        pkg.files["README.md"] = "\ufeff# Title\r\nLine one\r\nLine two\r\n"
        with tempfile.TemporaryDirectory(prefix="kp2ml-write-") as d:
            root = write_mod_directory(pkg, d)
            for rel in list(pkg.files) + ["boot.json"]:
                data = (root / rel).read_bytes()
                self.assertFalse(data.startswith(b"\xef\xbb\xbf"), rel)
                self.assertNotIn(b"\r\n", data, rel)
            self.assertIn("Line one\nLine two", (root / "README.md").read_text())

    def test_pack_strict_failure_raises_runtime_error(self) -> None:
        require_cot_pack(self)
        pkg = self.make_rich_package()
        pkg.boot_json["scriptFileList"] = ["src/missing-file.js"]
        with tempfile.TemporaryDirectory(prefix="kp2ml-fail-") as d:
            with self.assertRaises(RuntimeError):
                pack_mod_zip(pkg, Path(d) / "mod", zip_path=Path(d) / "bad.zip", run_cot_pack_strict=True)

    def test_no_host_absolute_path_leaks(self) -> None:
        pkg = self.make_rich_package()
        blob = all_boot_text(pkg)
        for needle in ("/home/", "/Users/", "/root/", "/tmp/"):
            self.assertNotIn(needle, blob)

    def test_version_sanitization(self) -> None:
        directives = [make_directive("add_css", replace=".x { color: red; }")]
        pkg, _ = self.emit(directives, version="bad version!!")
        self.assertRegex(pkg.version, r"^[0-9A-Za-z][0-9A-Za-z.+-]*$")
        self.assertTrue(any("sanitized" in w for w in pkg.warnings))
        self.assertRegex(pkg.boot_json["version"], r"^[0-9A-Za-z][0-9A-Za-z.+-]*$")


class ReportTests(BaseKp2mlTest):
    def test_migration_report_sections_and_t3(self) -> None:
        directives = [
            make_directive("replace", find="HEAD_ANCHOR", replace="X", line_no=3),
            make_directive("replace", find="NO_SUCH_ANCHOR_ABC", replace="Y", line_no=7),
            make_directive("merge_into_object", target="setup.people", replace="x: 1", line_no=9),
            make_directive("hook", target="setup.hookTarget", sub_sections={"after": "return;"}, line_no=11),
            make_directive("replace_in_all_passages", target="event", find="OLD", replace="NEW", line_no=13),
        ]
        mod = make_mod(directives)
        topo = TopoOrderResult(
            ordered_mods=[mod],
            cycle_warnings=["cycle between A and B"],
            missing_dependencies=["MissingDep.mod"],
            inner_replacements_applied=3,
            resolution_notes=["sorted by priority"],
        )
        classified = classify_directives([mod], self.index)
        report = generate_migration_report(
            "ReportMod",
            classified,
            topo,
            self.index,
            route_d_summary={
                "enabled": True,
                "eligible": 1,
                "selected": 0,
                "js_patches": 2,
                "audit": {"kept": 5},
            },
        )
        for heading in (
            "# kp2ml Migration Report — ReportMod",
            "## Summary table",
            "## Directive classification",
            "## Dependency & topological sort notes",
            "## Fixed KittyPatcher defects (semantic fixes)",
            "## Route D audit",
            "## Version-drift unmatched anchors",
            "## T3 manual-intervention items",
        ):
            self.assertIn(heading, report)
        self.assertIn("cycle between A and B", report)
        self.assertIn("MissingDep.mod", report)
        self.assertIn("sorted by priority", report)
        self.assertIn("T3=1", report)
        self.assertIn("HEAD_ANCHOR", report)
        self.assertIn("NO_SUCH_ANCHOR_ABC", report)
        self.assertIn("BL2", report)
        self.assertIn("BL1", report)
        # Paths must be basenames only (no host absolute paths).
        self.assertNotIn("/home/", report)
        self.assertNotIn("/virtual/", report)
        self.assertIn("TestMod.mod", report)

    def test_empty_classification_report(self) -> None:
        topo = TopoOrderResult(ordered_mods=[])
        report = generate_migration_report("Empty", [], topo, self.index)
        self.assertIn("# kp2ml Migration Report — Empty", report)
        self.assertIn("No mods were provided", report)
        self.assertIn("## T3 manual-intervention items", report)
        self.assertIn("- None.", report)


class AdditionalEmitterTests(BaseKp2mlTest):
    def test_replace_static_js_and_css_patches(self) -> None:
        directives = [
            make_directive("replace", find="WORLD_ANCHOR", replace="NEW_WORLD"),
            make_directive("replace", find=".anchorCss", replace=".anchorCss2"),
        ]
        pkg, _ = self.emit(directives)
        patches = self.patch_json(pkg)
        self.assertIn(
            {"fileName": "worldgen.js", "from": "WORLD_ANCHOR", "to": "NEW_WORLD"},
            patches["js"],
        )
        self.assertIn(
            {"fileName": "style.css", "from": ".anchorCss", "to": ".anchorCss2"},
            patches["css"],
        )

    def test_replace_reg_rewrites_capture_group_span(self) -> None:
        directive = make_directive(
            "replace_reg",
            target=r"(setup)\.(people)",
            find=r"(setup)\.(people)",
            with_groups=[(2, "PEOPLE")],
        )
        pkg, _ = self.emit([directive])
        patches = self.patch_json(pkg)
        self.assertIn(
            {"fileName": "worldgen.js", "from": "setup.people", "to": "setup.PEOPLE"},
            patches["js"],
        )

    def test_function_level_patches_against_baseline_js(self) -> None:
        directive = make_directive(
            "replace_function", target="setup.hookTarget", replace="return a * b;"
        )
        pkg, _ = self.emit([directive])
        patches = self.patch_json(pkg)
        self.assertTrue(
            any(
                p.get("fileName") == "pregnancy.js"
                and "setup.hookTarget" in p.get("from", "")
                and "return a * b;" in p.get("to", "")
                for p in patches["js"]
            )
        )

        sig = self.emit(
            [
                make_directive(
                    "replace_function_signature",
                    target="setup.hookTarget",
                    replace="a, b, c",
                )
            ]
        )[0]
        sig_patches = self.patch_json(sig)
        self.assertTrue(
            any("(a, b, c)" in p.get("to", "") for p in sig_patches["js"])
        )

        ins = self.emit(
            [
                make_directive(
                    "insert_into_function",
                    target="setup.hookTarget",
                    find="return a + b;",
                    replace="const k = 1;",
                )
            ]
        )[0]
        ins_patches = self.patch_json(ins)
        self.assertTrue(
            any("const k = 1;" in p.get("to", "") for p in ins_patches["js"])
        )

        rep = self.emit(
            [
                make_directive(
                    "replace_in_function",
                    target="setup.hookTarget",
                    find="return a + b;",
                    replace="return a - b;",
                )
            ]
        )[0]
        rep_patches = self.patch_json(rep)
        self.assertTrue(
            any("return a - b;" in p.get("to", "") for p in rep_patches["js"])
        )

    def test_to_wildcard_anchor_resolved_to_literal(self) -> None:
        directive = make_directive(
            "replace", find="Event content[to]OLD", replace="REPLACED"
        )
        pkg, classified = self.emit([directive])
        self.assertTrue(classified[0].locations)
        patches = self.patch_json(pkg)
        self.assertIn(
            {"passageName": "EventPassage", "from": "Event content OLD", "to": "REPLACED"},
            patches["twee"],
        )

    def test_replace_in_passage_decodes_entities_once(self) -> None:
        directive = make_directive(
            "replace_in_passage",
            target="GamePassage",
            find="&lt;&lt;set $x to 1&gt;&gt;",
            replace="&lt;&lt;set $x to 2&gt;&gt;",
        )
        pkg, _ = self.emit([directive])
        patches = self.patch_json(pkg)
        self.assertIn(
            {"passageName": "GamePassage", "from": "<<set $x to 1>>", "to": "<<set $x to 2>>"},
            patches["twee"],
        )

    def test_delete_block_anchor_form_static_and_unknown_passage_runtime(self) -> None:
        pkg, _ = self.emit(
            [make_directive("delete_block", target="WORLD", find="WORLD")]
        )
        patches = self.patch_json(pkg)
        self.assertIn(
            {"passageName": "GamePassage", "from": "WORLD", "to": ""},
            patches["twee"],
        )

        pkg2, _ = self.emit(
            [make_directive("delete_block", target="SomeRuntimePassage")]
        )
        self.assertIn("scriptFileList_preload", pkg2.boot_json)
        preload = pkg2.files[f"src/kp_{pkg2.mod_slug}_preload.js"]
        self.assertIn('map.delete("SomeRuntimePassage")', preload)

    def test_guarded_storyvar_keeps_runtime_guard_and_skips_twee_rule(self) -> None:
        directive = make_directive(
            "add_storyvar",
            target="guardedVar",
            replace="1",
            guards=[GuardClause("if_mod_loaded", "Other.mod")],
        )
        pkg, _ = self.emit([directive])
        self.assertEqual(self.twee_rules(pkg), [])
        runtime = pkg.files[f"src/kp_{pkg.mod_slug}_runtime.js"]
        self.assertIn("if_mod_loaded", runtime)
        self.assertIn("guardedVar", runtime)

    def test_route_d_merge_accepts_name_only_keys(self) -> None:
        directive = make_directive("replace", find="Event content OLD", replace="X")
        result = RouteDResult(
            success=True,
            js_patches=[{"name": "worldgen.js", "from": "WORLD_ANCHOR", "to": "RD_ONLY_NAME"}],
            twee_patches=[{"name": "EventPassage", "from": "Event content OLD", "to": "RD_TWEE"}],
        )
        pkg, _ = self.emit([directive], enable_route_d=True, route_d_result=result)
        patches = self.patch_json(pkg)
        self.assertTrue(
            any(p.get("to") == "RD_ONLY_NAME" for p in patches["js"])
        )
        self.assertTrue(
            any(p.get("to") == "RD_TWEE" for p in patches["twee"])
        )

    def test_multi_mod_merge_defaults_and_order(self) -> None:
        mod_a = make_mod(
            [make_directive("add_css", replace=".a { color: red; }", mod_file="/home/virtual/A.mod")],
            name="ModA",
            version="1.0.0",
            file_path="/home/virtual/A.mod",
        )
        mod_b = make_mod(
            [make_directive("add_css", replace=".b { color: blue; }", mod_file="/home/virtual/B.mod")],
            name="ModB",
            version="2.0.0",
            file_path="/home/virtual/B.mod",
        )
        topo = TopoOrderResult(ordered_mods=[mod_a, mod_b])
        classified = classify_directives([mod_a, mod_b], self.index)
        pkg = emit_mod_package([mod_a, mod_b], classified, topo, self.index)
        self.assertEqual(pkg.mod_name, "ModA")
        self.assertEqual(pkg.version, "1.0.0")
        css = pkg.files[f"style/kp_{pkg.mod_slug}.css"]
        self.assertIn(".a { color: red; }", css)
        self.assertIn(".b { color: blue; }", css)
        self.assertTrue(css.index(".a {") < css.index(".b {"))

    def test_pack_mod_zip_default_output_path(self) -> None:
        require_cot_pack(self)
        pkg, _ = self.emit([make_directive("add_css", replace=".x { color: teal; }")])
        with tempfile.TemporaryDirectory(prefix="kp2ml-default-") as d:
            zp, notes = pack_mod_zip(pkg, Path(d) / "mod", run_cot_pack_strict=True)
            self.assertTrue(Path(zp).is_file())
            self.assertEqual(Path(zp).suffix, ".zip")
            self.assertEqual(notes, [])


class AuditRegressionTests(BaseKp2mlTest):
    def emit_capture_ops(
        self,
        directives: list[Directive],
        *,
        name: str = "TestMod",
        version: str = "1.0.0",
        enable_route_d: bool = False,
        mod: ParsedMod | None = None,
    ) -> tuple[Any, list[ClassifiedDirective], list[str]]:
        """Emit while capturing RuntimeOperation op_type strings per stage."""
        import kp2ml.runtime_gen as runtime_gen

        captured: list[str] = []

        def fake_script(slug: str, ops: list[Any], *, game_version: str = "v0.8.5e") -> str:
            for op in ops:
                captured.append(f"script:{op.op_type}")
            return ";(function () { 'use strict'; })();"

        def fake_preload(slug: str, ops: list[Any], *, game_version: str = "v0.8.5e") -> str:
            for op in ops:
                captured.append(f"preload:{op.op_type}")
            return "(() => {\n})();"

        with mock.patch.object(
            runtime_gen, "generate_script_runtime", side_effect=fake_script
        ), mock.patch.object(
            runtime_gen, "generate_preload_runtime", side_effect=fake_preload
        ):
            pkg, classified = self.emit(
                directives,
                name=name,
                version=version,
                enable_route_d=enable_route_d,
                mod=mod,
            )
        return pkg, classified, captured

    # -- Fix 1: Route D eligibility / single-mod / report determinism --------

    def test_route_d_eligibility_requires_baseline_match_and_single_mod(self) -> None:
        found = classify_directives(
            [make_mod([make_directive("replace", find="Event content OLD", replace="X")])],
            self.index,
        )[0]
        self.assertTrue(found.route_d_eligible)

        drifted = classify_directives(
            [make_mod([make_directive("replace", find="NO_SUCH_ANCHOR_XYZ", replace="X")])],
            self.index,
        )[0]
        self.assertFalse(drifted.route_d_eligible)

        cases = [
            make_directive("replace_in_passage", target="GamePassage", find="NO_SUCH_ANCHOR", replace="X"),
            make_directive("delete_in_passage", target="EventPassage2", find="NO_SUCH_ANCHOR"),
            make_directive("prepend_to_passage", target="MissingPassage", replace="PRE"),
            make_directive("append_to_passage", target="MissingPassage", replace="POST"),
            make_directive("insert_before", target="NO_SUCH_ANCHOR", find="NO_SUCH_ANCHOR", replace="X"),
            make_directive("insert_after", target="NO_SUCH_ANCHOR", find="NO_SUCH_ANCHOR", replace="X"),
        ]
        for directive in cases:
            cd = classify_directives([make_mod([directive])], self.index)[0]
            self.assertFalse(
                cd.route_d_eligible,
                f"{directive.kind} [{directive.target}] must not be Route D eligible",
            )

        self.assertTrue(
            classify_directives(
                [make_mod([make_directive("replace_in_passage", target="GamePassage", find="Hello", replace="Hi")])],
                self.index,
            )[0].route_d_eligible
        )
        self.assertTrue(
            classify_directives(
                [make_mod([make_directive("delete_in_passage", target="EventPassage2", find="Second OLD")])],
                self.index,
            )[0].route_d_eligible
        )

        # Multi-mod packages are never Route D eligible, even without conflicts.
        mod_a = make_mod(
            [make_directive("replace", find="Event content OLD", replace="A", mod_file="/home/virtual/A.mod")],
            name="ModA",
            file_path="/home/virtual/A.mod",
        )
        mod_b = make_mod(
            [make_directive("replace", find="Hello", replace="B", mod_file="/home/virtual/B.mod")],
            name="ModB",
            file_path="/home/virtual/B.mod",
        )
        multi = classify_directives([mod_a, mod_b], self.index)
        self.assertEqual(len(multi), 2)
        for cd in multi:
            self.assertFalse(cd.route_d_eligible)
            self.assertNotIn(
                BlacklistReason.BL3_MULTI_MOD_CONFLICT_OR_HOOK,
                cd.blacklist_reasons,
            )

    def test_report_omits_elapsed_sec_and_is_deterministic(self) -> None:
        mod = make_mod([make_directive("replace", find="Event content OLD", replace="X")])
        classified = classify_directives([mod], self.index)
        topo = TopoOrderResult(ordered_mods=[mod])
        r1 = generate_migration_report(
            "Timed",
            classified,
            topo,
            self.index,
            route_d_summary={
                "enabled": True,
                "elapsed_sec": 1.234,
                "audit": {"elapsed_sec": 0.5, "kept": 5},
            },
        )
        r2 = generate_migration_report(
            "Timed",
            classified,
            topo,
            self.index,
            route_d_summary={
                "enabled": True,
                "elapsed_sec": 9.876,
                "audit": {"elapsed_sec": 8.0, "kept": 5},
            },
        )
        self.assertNotIn("elapsed_sec", r1)
        self.assertEqual(r1, r2)
        self.assertIn('"kept": 5', r1)

    # -- Fix 2: phase ordering ------------------------------------------------

    def test_phase_order_add_function_before_insert_and_hook(self) -> None:
        # Deliberately source the Hook before Add Function; phase sorting must
        # still emit Add Function (4,0) before Insert (4,1) and Hook (5,0).
        directives = [
            make_directive(
                "hook",
                target="setup.phaseFn",
                sub_sections={"after": "window.__phaseAfter = true;"},
            ),
            make_directive(
                "add_function",
                target="setup.phaseFn",
                replace="setup.phaseFn = function (a) {\n  return a + 1;\n};",
            ),
            make_directive(
                "insert_into_function",
                target="setup.phaseFn",
                find="return a + 1;",
                replace="const extra = 2;\n  return a + 1 + extra;",
            ),
        ]
        pkg, classified, ops = self.emit_capture_ops(directives)
        user_js = pkg.files[f"src/kp_{pkg.mod_slug}_user.js"]
        self.assertIn("const extra = 2;", user_js)
        self.assertIn("return a + 1 + extra;", user_js)
        self.assertIn("window.__phaseAfter = true;", user_js)
        self.assertNotIn("script:hook", ops)
        self.assertFalse(any("not found" in d for cd in classified for d in cd.diagnostics))

    # -- Fix 3: newline-flex / quote fallback / open-tag Replace & Insert -----

    def test_replace_open_tag_body_restore_noncon_style(self) -> None:
        directive = make_directive(
            "replace",
            find='size="100,100">&lt;&lt;include Makeout&gt;&gt;',
            replace='size="100,100">\n<e>\nNEW BODY\n</e>',
        )
        pkg, _, _ = self.emit_capture_ops([directive])
        patches = self.patch_json(pkg)
        self.assertTrue(
            any(
                p.get("passageName") == "Assault"
                and p.get("from") == "<<include Makeout>>"
                and "NEW BODY" in p.get("to", "")
                for p in patches["twee"]
            ),
            self.dump_pkg_debug(pkg),
        )
        self.assertFalse(any("anchor miss" in w for w in pkg.warnings))

    def test_replace_open_tag_tags_gangbangs_and_legacy_style(self) -> None:
        directive = make_directive(
            "replace",
            find='name="EventNewGuyInTownInside" tags="event nobr"',
            replace='name="EventNewGuyInTownInside" tags="location event nobr locDatePalmStMotelRoom"',
        )
        pkg, _, ops = self.emit_capture_ops([directive])
        self.assertIn("preload:add_tag_to_passage", ops)
        preload = pkg.files[f"src/kp_{pkg.mod_slug}_preload.js"]
        self.assertNotIn("anchor miss", " ".join(pkg.warnings))

        legacy = make_directive(
            "legacy_replace",
            find='name="EventGymSwimGainCrush" tags="event nobr"',
            replace='name="EventGymSwimGainCrush" tags="event nobr swimwear"',
        )
        pkg2, _, ops2 = self.emit_capture_ops([legacy])
        self.assertIn("preload:add_tag_to_passage", ops2)
        self.assertFalse(any("anchor miss" in w for w in pkg2.warnings))

    def test_replace_open_tag_pid_position_auto_regex(self) -> None:
        directive = make_directive(
            "replace",
            find='<tw-passagedata pid="auto" name="Assault" tags="noevents preencounter" position="auto" size="100,100">&lt;&lt;include Makeout&gt;&gt;',
            replace='<tw-passagedata pid="auto" name="Assault" tags="noevents preencounter added" position="auto" size="100,100">NEW_AUTO_BODY',
        )
        pkg, _, ops = self.emit_capture_ops([directive])
        self.assertIn("preload:add_tag_to_passage", ops)
        patches = self.patch_json(pkg)
        self.assertTrue(
            any(
                p.get("passageName") == "Assault"
                and "NEW_AUTO_BODY" in p.get("to", "")
                for p in patches["twee"]
            )
        )
        self.assertFalse(any("anchor miss" in w for w in pkg.warnings))

    def test_replace_in_passage_open_tag_and_newline_flex(self) -> None:
        directive = make_directive(
            "replace_in_passage",
            target="Assault",
            find='size="100,100">&lt;&lt;include Makeout&gt;&gt;',
            replace='size="100,100">\n<e>\nREPLACED_IN_PASSAGE\n</e>',
        )
        pkg, _, _ = self.emit_capture_ops([directive])
        patches = self.patch_json(pkg)
        self.assertTrue(
            any(
                p.get("passageName") == "Assault"
                and p.get("from") == "<<include Makeout>>"
                and "REPLACED_IN_PASSAGE" in p.get("to", "")
                for p in patches["twee"]
            )
        )
        self.assertFalse(any("anchor miss" in w for w in pkg.warnings))

        flex = make_directive(
            "replace_in_passage",
            target="MultiLinePassage",
            find="Alpha\nBeta\nGamma",
            replace="Alpha\nNEW_BETA\nGamma",
        )
        pkg2, _, _ = self.emit_capture_ops([flex])
        patches2 = self.patch_json(pkg2)
        self.assertTrue(
            any(
                p.get("passageName") == "MultiLinePassage"
                and p.get("from") == "Alpha\n  Beta\nGamma"
                for p in patches2["twee"]
            )
        )
        self.assertFalse(any("anchor miss" in w for w in pkg2.warnings))

    def test_replace_js_quote_fallback_and_newline_flex(self) -> None:
        quote = make_directive(
            "replace",
            find="var quoteAnchor = 'QUOTE_ANCHOR';",
            replace="var quoteAnchor = 'QUOTE_CHANGED';",
        )
        pkg, classified, _ = self.emit_capture_ops([quote])
        self.assertTrue(classified[0].locations)
        patches = self.patch_json(pkg)
        self.assertIn(
            {
                "fileName": "pregnancy.js",
                "from": 'var quoteAnchor = "QUOTE_ANCHOR";',
                "to": "var quoteAnchor = 'QUOTE_CHANGED';",
            },
            patches["js"],
        )
        self.assertFalse(any("anchor miss" in w for w in pkg.warnings))

        flex = make_directive(
            "replace",
            find='if (true)\n    {\n            return "FLEX_JS";\n}\n}',
            replace='if (true) { return "FLEX_JS_CHANGED"; }\n}',
        )
        pkg2, _, _ = self.emit_capture_ops([flex])
        patches2 = self.patch_json(pkg2)
        self.assertTrue(
            any(
                p.get("fileName") == "pregnancy.js"
                and 'return "FLEX_JS"' in p.get("from", "")
                and "FLEX_JS_CHANGED" in p.get("to", "")
                for p in patches2["js"]
            ),
            self.dump_pkg_debug(pkg2),
        )
        self.assertFalse(any("anchor miss" in w for w in pkg2.warnings))

    def test_insert_js_quote_fallback_and_passage_flex(self) -> None:
        js_ins = make_directive(
            "insert_after",
            target="var quoteAnchor = 'QUOTE_ANCHOR';",
            find="var quoteAnchor = 'QUOTE_ANCHOR';",
            replace="var insertedAfterQuote = true;",
        )
        pkg, _, _ = self.emit_capture_ops([js_ins])
        patches = self.patch_json(pkg)
        self.assertTrue(
            any(
                p.get("fileName") == "pregnancy.js"
                and 'var quoteAnchor = "QUOTE_ANCHOR";' in p.get("from", "")
                and "insertedAfterQuote" in p.get("to", "")
                for p in patches["js"]
            )
        )
        self.assertFalse(any("anchor miss" in w for w in pkg.warnings))

        p_ins = make_directive(
            "insert_before",
            target="MultiLinePassage",
            find="Alpha\nBeta\nGamma",
            replace="BEFORE_FLEX\n",
        )
        pkg2, _, _ = self.emit_capture_ops([p_ins])
        rules = self.twee_rules(pkg2)
        self.assertTrue(
            any(
                r.get("passage") == "MultiLinePassage"
                and "BEFORE_FLEX" in r.get("replace", "")
                for r in rules
            )
        )
        self.assertFalse(any("anchor miss" in w for w in pkg2.warnings))

    # -- Fix 4: dynamic guards deferred / static guard prescan ----------------

    def test_dynamic_guards_are_never_statically_pruned(self) -> None:
        cases = [
            make_directive(
                "add_tag_to_passage",
                target="EventPassage",
                find="dyntag",
                guards=[GuardClause("if_passage_exists", "DefinitelyMissingPassage")],
            ),
            make_directive(
                "replace",
                find="Event content OLD",
                replace="NEW",
                guards=[GuardClause("if_passage_contains", "EventPassage|NOPE")],
            ),
            make_directive(
                "add_variable",
                target="dynamicGuardVar",
                replace="1",
                guards=[GuardClause("if_mod_loaded", "NeverLoaded.mod")],
            ),
            make_directive(
                "delete_in_passage",
                target="EventPassage2",
                find="Second OLD",
                guards=[GuardClause("if_function_exists", "noSuchFn")],
            ),
        ]
        for directive in cases:
            pkg, classified, ops = self.emit_capture_ops([directive])
            self.assertFalse(
                any("guard not satisfied" in w for w in pkg.warnings),
                f"dynamic guard must not be statically pruned for {directive.kind}: {pkg.warnings}",
            )
            self.assertTrue(
                any("preload:" in op or "script:" in op for op in ops),
                f"{directive.kind} produced no runtime op",
            )
            self.assertNotEqual(classified[0].strategy, RouteStrategy.STATIC)

    def test_static_guard_sees_prescanned_passage_and_function(self) -> None:
        directives = [
            make_directive(
                "prepend_to_passage",
                target="PassageFooter",
                replace="PRE_PASSAGE",
                guards=[GuardClause("if_exists", "PRESCANNED_BODY_MARKER")],
            ),
            make_directive(
                "append_to_passage",
                target="GamePassage",
                replace="POST_FN",
                guards=[GuardClause("if_exists", "PRESCANNED_FN_MARKER")],
            ),
            make_directive(
                "add_passage",
                target="PrescannedPassage",
                replace="PRESCANNED_BODY_MARKER",
                passage_meta={"name": "PrescannedPassage", "tags": []},
            ),
            make_directive(
                "add_function",
                target="setup.prescannedFn",
                replace='setup.prescannedFn = function () { return "PRESCANNED_FN_MARKER"; };',
            ),
        ]
        pkg, _, _ = self.emit_capture_ops(directives)
        self.assertFalse(any("guard not satisfied" in w for w in pkg.warnings))
        rules = self.twee_rules(pkg)
        self.assertTrue(any("PRE_PASSAGE" in r.get("replace", "") for r in rules))
        self.assertTrue(any("POST_FN" in r.get("replace", "") for r in rules))

    def test_prescan_clone_of_package_added_passage(self) -> None:
        directives = [
            make_directive(
                "add_passage",
                target="AddedSrcPassage",
                replace="ADDED_SRC_BODY",
                passage_meta={"name": "AddedSrcPassage", "tags": ["src"]},
            ),
            make_directive(
                "clone_passage",
                target="AddedSrcPassage",
                secondary_target="AddedClonePassage",
            ),
        ]
        pkg, classified, ops = self.emit_capture_ops(directives)
        twee = pkg.files[f"twee/kp_{pkg.mod_slug}_passages.twee"]
        self.assertIn(":: AddedSrcPassage [src]", twee)
        self.assertIn(":: AddedClonePassage [src]", twee)
        self.assertEqual(twee.count("ADDED_SRC_BODY"), 2)
        self.assertNotIn("preload:clone_passage", ops)
        # Clone source is package-added (not in baseline) -> not Route D eligible.
        clone_cd = [
            cd for cd in classified if cd.directive.kind == "clone_passage"
        ][0]
        self.assertFalse(clone_cd.route_d_eligible)

    # -- Fix 5: Delete Block + same-package Add Passage -----------------------

    def test_delete_block_superseded_by_same_package_add_passage(self) -> None:
        directives = [
            make_directive("delete_block", target="EventsOnly"),
            make_directive(
                "add_passage",
                target="EventsOnly",
                replace="NEW_EVENTS_ONLY_BODY",
                passage_meta={"name": "EventsOnly", "tags": ["eventual"]},
            ),
        ]
        pkg, _, ops = self.emit_capture_ops(directives)
        self.assertNotIn("preload:delete_passage", ops)
        twee = pkg.files[f"twee/kp_{pkg.mod_slug}_passages.twee"]
        self.assertIn(":: EventsOnly [eventual]", twee)
        self.assertIn("NEW_EVENTS_ONLY_BODY", twee)
        self.assertTrue(any("superseded" in w for w in pkg.warnings))

    # -- Fix 6: Append Function to Class colon syntax -------------------------

    def test_append_function_to_class_colon_syntax(self) -> None:
        directives = [
            make_directive(
                "append_function_to_class",
                target="PersonClass",
                replace="greet: function (name) { return 'hi ' + name; }",
            ),
            make_directive(
                "append_function_to_class",
                target="PersonClass",
                replace="arrowGreet: (name) => 'hey ' + name",
            ),
            make_directive(
                "append_function_to_class",
                target="PersonClass",
                replace="asyncGreet: async function () { return 1; }",
            ),
        ]
        pkg, _ = self.emit(directives)
        runtime = pkg.files[f"src/kp_{pkg.mod_slug}_runtime.js"]
        self.assertIn('_t["greet"]', runtime)
        self.assertNotIn("greet: function", runtime)
        self.assertNotIn("arrowGreet: (name)", runtime)
        self.assertIn('_t["arrowGreet"]', runtime)
        self.assertIn('_t["asyncGreet"]', runtime)

    # -- Fix 7: Hook param_bindings --------------------------------------------

    def test_hook_payload_includes_param_bindings(self) -> None:
        import kp2ml.runtime_gen as runtime_gen

        captured: list[Any] = []

        def fake_script(slug: str, ops_in: list[Any], *, game_version: str = "v0.8.5e") -> str:
            captured.extend(ops_in)
            return ";(function () { 'use strict'; })();"

        with mock.patch.object(
            runtime_gen, "generate_script_runtime", side_effect=fake_script
        ):
            self.emit(
                [
                    make_directive(
                        "hook",
                        target="bindFn",
                        sub_sections={"after": "return;"},
                    )
                ]
            )
        hook_ops = [op for op in captured if op.op_type == "hook"]
        self.assertEqual(len(hook_ops), 1)
        bindings = hook_ops[0].payload["param_bindings"]
        self.assertEqual(
            bindings,
            [
                {"name": "alpha", "index": 0, "rest": False},
                {"name": "beta", "index": 1, "rest": False},
                {"name": "rest", "index": 3, "rest": True},
            ],
        )
        real_pkg, _ = self.emit(
            [make_directive("hook", target="bindFn", sub_sections={"after": "return;"})]
        )
        runtime = real_pkg.files[f"src/kp_{real_pkg.mod_slug}_runtime.js"]
        self.assertIn("bindFn", runtime)
        self.assertIn("bounds", runtime)

    # -- Fix 8: In Function [scope] JS structural fallback --------------------

    def test_scoped_js_struct_emits_static_replace_patch(self) -> None:
        cases = [
            (
                "append_array",
                "localArr",
                "3",
                "3",
            ),
            (
                "insert_into_array",
                "localArr",
                "0",
                "0",
            ),
            (
                "insert_into_object",
                "localObj",
                "b: 2",
                "b: 2",
            ),
            (
                "merge_into_object",
                "localObj",
                "{ c: 3 }",
                "c: 3",
            ),
        ]
        for kind, target, body, marker in cases:
            directive = make_directive(
                kind, target=target, secondary_target="scopedStructFn", replace=body
            )
            pkg, _, ops = self.emit_capture_ops([directive])
            patches = self.patch_json(pkg)
            self.assertTrue(
                any(
                    p.get("fileName") == "pregnancy.js"
                    and target in p.get("from", "")
                    and marker in p.get("to", "")
                    for p in patches["js"]
                ),
                f"{kind} did not emit a scoped JS patch: {self.dump_pkg_debug(pkg)}",
            )
            self.assertNotIn(f"script:{kind}", ops)
            self.assertFalse(any("not located" in w for w in pkg.warnings))

    def test_scoped_js_struct_unmatched_scope_warns(self) -> None:
        directive = make_directive(
            "append_array",
            target="missingLocal",
            secondary_target="scopedStructFn",
            replace="1",
        )
        pkg, _, ops = self.emit_capture_ops([directive])
        self.assertTrue(any("not located" in w for w in pkg.warnings))
        self.assertNotIn("script:append_array", ops)


class ParserIntegrationTests(BaseKp2mlTest):
    def test_parse_convert_pack_integration(self) -> None:
        require_cot_pack(self)
        from kp2ml.parser import parse_mod_text

        mod_text = "\n".join(
            [
                "# Priority: 100",
                "# Name: Integration",
                "",
                "Add Passage:",
                '<tw-passagedata pid="auto" name="IntPassage" tags="event nobr" position="100,100" size="100,100">',
                "<e>",
                "Int body &amp; safe",
                "</e>",
                "</tw-passagedata>",
                "",
                "Add Javascript:",
                "setup.intMod = { ok: true };",
                "",
                "Add CSS:",
                ".kp-int { color: green; }",
                "",
                "Add StoryVar [intVar]: 7",
                "",
                "Replace In All Passages [event]:",
                "OLD",
                "With:",
                "NEW",
                "",
                "Prepend To Passage [PassageFooter]:",
                "With:",
                "PRE",
                "",
                "Clone Passage [EventPassage]: IntClone",
                "",
                "Add Tag To Passage [IntClone]:",
                "cloned",
                "",
            ]
        )
        mod = parse_mod_text(mod_text, "/home/virtual/Integration.mod")
        self.assertFalse(mod.is_encrypted)
        topo = TopoOrderResult(ordered_mods=[mod])
        classified = classify_directives([mod], self.index)
        pkg = emit_mod_package([mod], classified, topo, self.index, mod_name="Integration", mod_version="2.0.0")
        self.assertEqual(pkg.errors, [])
        with tempfile.TemporaryDirectory(prefix="kp2ml-int-") as d:
            zp, notes = pack_mod_zip(pkg, Path(d) / "mod", zip_path=Path(d) / "int.mod.zip", run_cot_pack_strict=True)
            self.assertTrue(zp.is_file())
            self.assertEqual(notes, [])
        # Valid clone emitted and forbidden/no drift noise for mod-declared passage.
        twee = pkg.files[f"twee/kp_{pkg.mod_slug}_passages.twee"]
        self.assertIn(":: IntPassage [event nobr]", twee)
        self.assertIn("Int body & safe", twee)
        self.assertIn(":: IntClone [event]", twee)
        self.assertNotIn("saveStateFields", all_boot_text(pkg))

    def test_replace_in_passage_body_name_attr_not_misclassified_as_rename(self) -> None:
        # Regression: Replace In Passage with HTML `name="radiobutton-font"` in
        # passage body must emit a normal text patch, NOT a preload rename_passage!
        from kp2ml.models import CanonicalPassage

        self.index.passages["AccessibilityOptions"] = CanonicalPassage(
            pid="999",
            name="AccessibilityOptions",
            tags=["nobr"],
            position="1,1",
            size="100,100",
            raw_body='&lt;input type="radio" name="radiobutton-font"&gt;',
            decoded_body='<input type="radio" name="radiobutton-font">',
            start=0,
            end=0,
            open_tag='<tw-passagedata pid="999" name="AccessibilityOptions" tags="nobr" position="1,1" size="100,100">',
        )
        self.index.passage_order.append("AccessibilityOptions")
        d = make_directive(
            "replace_in_passage",
            target="AccessibilityOptions",
            find='name="radiobutton-font"',
            replace='name="CHANGED"',
        )
        pkg, _ = self.emit([d])
        patches = self.patch_json(pkg)
        self.assertIn(
            {
                "passageName": "AccessibilityOptions",
                "from": 'name="radiobutton-font"',
                "to": 'name="CHANGED"',
            },
            patches["twee"],
        )
        self.assertFalse(pkg.boot_json.get("scriptFileList_preload"))


if __name__ == "__main__":
    unittest.main()
