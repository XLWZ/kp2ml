# SPDX-License-Identifier: LicenseRef-MITNC-1.1
# Rights-Reserved: TDM reserved under EU 2019/790 Art. 4(3), subject to LICENSE
"""Tests for kp2ml canonical index, .mod parser, and dependency resolver."""

from __future__ import annotations

import json
import re
import tempfile
import unittest
from collections import Counter
from pathlib import Path

from kp2ml.canonical import (
    load_canonical_index,
    locate_function,
    locate_identifier_in_js,
    locate_needle,
    locate_regex,
)
from kp2ml.deps import resolve_mod_order
from kp2ml.models import (
    ALL_DIRECTIVES,
    ALL_GUARD_KINDS,
    DEFAULT_COT_HTML,
    KITTY_MODS_DIR,
    KittyEncodeError,
)
from kp2ml.parser import detect_kitty_encode, parse_mod_file, parse_mod_text


class CanonicalIndexTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        if not Path(DEFAULT_COT_HTML).is_file():
            raise unittest.SkipTest(
                f"base CoT HTML not found: {DEFAULT_COT_HTML} "
                "(set KP2ML_COT_HTML or KP2ML_GAME_DIR)"
            )
        cls.index = load_canonical_index(DEFAULT_COT_HTML)

    def test_real_cot_html_counts(self) -> None:
        idx = self.index
        self.assertEqual(idx.html_size, 31058527)
        self.assertEqual(len(idx.js_modules), 75)
        self.assertEqual(len(idx.js_order), 75)
        self.assertEqual(len(idx.css_modules), 11)
        self.assertEqual(len(idx.css_order), 11)
        self.assertEqual(len(idx.passages), 5562)
        self.assertEqual(len(idx.passage_order), 5562)
        # The fake example tag in SC2DataInfoCache.ts must be excluded.
        self.assertNotIn("Upgrade Waiting Room", idx.passages)

    def test_game_version(self) -> None:
        idx = self.index
        self.assertEqual(idx.game_version, "v0.8.5e")
        self.assertEqual(idx.game_version_semver, "0.8.5-e")
        version = idx.passages["Version"]
        self.assertIn("Config.saves.version", version.decoded_body)
        self.assertIn("v0.8.5e", version.raw_body)

    def test_story_attrs_and_module_metadata(self) -> None:
        idx = self.index
        self.assertEqual(idx.story_attrs.get("startnode"), "363")
        self.assertEqual(idx.story_attrs.get("creator"), "Tweego")
        self.assertEqual(idx.story_attrs.get("format-version"), "2.36.1")
        self.assertEqual(idx.js_modules["worldgen.js"].index, 75)
        self.assertEqual(idx.css_modules["style.css"].index, 11)
        self.assertEqual(idx.js_modules["worldgen.js"].kind, "js")
        self.assertEqual(idx.css_modules["bulletin.css"].kind, "css")
        self.assertTrue(
            idx.is_in_script_block(idx.js_modules["worldgen.js"].start)
        )
        self.assertTrue(idx.is_in_engine_or_head(idx.sugarcube_start))
        self.assertFalse(idx.is_in_engine_or_head(idx.story_start + 10))

    def test_locate_needle_js_head_and_decoded(self) -> None:
        idx = self.index

        js_hits = locate_needle(idx, "setup.StripPoker")
        self.assertTrue(any(h.region == "js" for h in js_hits))
        js_hit = next(h for h in js_hits if h.region == "js")
        self.assertEqual(js_hit.target_name, "StripPoker.js")
        self.assertTrue(idx.is_in_script_block(js_hit.offset))

        sugar_hits = locate_needle(idx, '<script id="script-sugarcube"')
        self.assertEqual(sugar_hits[0].region, "sugarcube")

        head_hits = locate_needle(idx, "<head")
        self.assertEqual(head_hits[0].region, "head")

        passage = idx.passages["Aftercare"]
        raw_first = passage.raw_body.split("\n")[0]
        decoded_first = passage.decoded_body.split("\n")[0]
        raw_hits = locate_needle(idx, raw_first)
        self.assertTrue(
            any(h.region == "passage" and h.match_mode == "exact" for h in raw_hits)
        )
        dec_hits = locate_needle(idx, decoded_first)
        self.assertTrue(
            any(
                h.region == "passage"
                and h.target_name == "Aftercare"
                and h.match_mode in ("decoded", "exact")
                for h in dec_hits
            )
        )

    def test_locate_function_identifier_and_regex(self) -> None:
        idx = self.index
        fn_hits = locate_function(idx, "setup.build_encounter")
        self.assertTrue(fn_hits)
        self.assertEqual(fn_hits[0].region, "js")

        ident_hits = locate_identifier_in_js(idx, "setup.inclinations")
        self.assertTrue(ident_hits)
        self.assertEqual(ident_hits[0].region, "js")

        reg_hits = locate_regex(idx, r"Config\.saves\.version\s+to")
        self.assertTrue(
            any(h.region == "passage" and h.target_name == "Version" for h in reg_hits)
        )

    def test_locate_needle_special_modes(self) -> None:
        idx = self.index
        passage = idx.passages["Aftercare"]
        lines = passage.raw_body.split("\n")

        # pid="auto" fallback against the real numeric pid.
        auto_tag = passage.open_tag.replace(
            f'pid="{passage.pid}"', 'pid="auto"'
        )
        hits = locate_needle(idx, auto_tag)
        self.assertTrue(
            any(
                h.region == "passage"
                and h.target_name == "Aftercare"
                and h.match_mode == "pid_auto"
                for h in hits
            )
        )

        # [to] wildcard.
        wildcard = lines[0] + "\n[to]\n" + lines[-2]
        hits = locate_needle(idx, wildcard)
        self.assertTrue(
            any(
                h.region == "passage"
                and h.target_name == "Aftercare"
                and h.match_mode == "regex"
                for h in hits
            )
        )

        # Newline whitespace flexibility.
        flex = lines[0] + "\n" + lines[1].lstrip()
        self.assertNotIn(flex, passage.raw_body)
        hits = locate_needle(idx, flex)
        self.assertTrue(
            any(
                h.region == "passage"
                and h.target_name == "Aftercare"
                and h.match_mode == "whitespace_newline"
                for h in hits
            )
        )

        # Script-block quote fallback ("..." <-> '...').
        found = False
        for mod_name in idx.js_order:
            content = idx.js_modules[mod_name].content
            m = re.search(r"'([A-Za-z_][A-Za-z0-9_ ]{2,20})'", content)
            if not m:
                continue
            double_quoted = '"' + m.group(1) + '"'
            if double_quoted in content:
                continue
            hits = locate_needle(idx, double_quoted)
            if any(
                h.region == "js"
                and h.target_name == mod_name
                and h.match_mode == "quote_fallback"
                for h in hits
            ):
                found = True
                # Disabling the fallback removes the JS hit.
                hits_off = locate_needle(
                    idx, double_quoted, allow_quote_fallback=False
                )
                self.assertFalse(
                    any(h.region == "js" for h in hits_off)
                )
                break
        self.assertTrue(found)

    def test_locate_needle_newline_flex_wider_and_narrower_indent(self) -> None:
        idx = self.index
        passage = idx.passages["Aftercare"]
        lines = passage.raw_body.split("\n")
        baseline_indent = len(lines[1]) - len(lines[1].lstrip(" \t"))
        self.assertGreater(baseline_indent, 0)

        # Wider indentation than the baseline passage line.
        wider_indent = " " * (baseline_indent + 4)
        wider = lines[0] + "\n" + wider_indent + lines[1].lstrip(" \t")
        self.assertNotIn(wider, passage.raw_body)
        hits = locate_needle(idx, wider)
        self.assertTrue(
            any(
                h.region == "passage"
                and h.target_name == "Aftercare"
                and h.match_mode == "whitespace_newline"
                for h in hits
            ),
            f"wider-indent needle did not match: {hits!r}",
        )

        # Narrower indentation than the baseline passage line.
        narrower = lines[0] + "\n" + lines[1].lstrip(" \t")
        self.assertNotIn(narrower, passage.raw_body)
        hits = locate_needle(idx, narrower)
        self.assertTrue(
            any(
                h.region == "passage"
                and h.target_name == "Aftercare"
                and h.match_mode == "whitespace_newline"
                for h in hits
            ),
            f"narrower-indent needle did not match: {hits!r}",
        )


ALL_DIRECTIVES_MOD = r"""[Mod]
Name: AllDirectives Mod
Version: 2.3.4
Author: Tester
Description: Synthetic coverage mod
Priority: 42
Requires: base.mod, ?optional.mod
Modifies: PassageA, setup.foo
[/Mod]

IfExists [some text]:
IfNotExists [other text]:
IfRegExists [foo\d+]:
IfRegNotExists [bar\s+]:
IfModLoaded [base.mod]:
IfModNotLoaded [other.mod]:
IfPassageExists [StoryInit]:
IfPassageNotExists [NoSuchPassage]:
IfPassageContains [PassageA|needle\]here]:
IfPassageHasTag [PassageA|tag1]:
IfFunctionExists [setup.foo]:
IfFunctionNotExists [setup.nope]:
IfVersionAtLeast [0.8.0]:
Replace:
old text
With:
new text

~~~~
&lt;&lt;old&gt;&gt;
~
<e>
<<new>>
</e>
~~
Replace:
old2
With:
IfExists [inline text]:
new2

ReplaceReg [foo(\d+)]:
With{1}:
bar$1
With{2}:
baz

Add Passage:
<tw-passagedata pid="auto" name="NewPassage" tags="tag1 tag2" position="100,100" size="100,100">
Body <<if $x>>ok<</if>>
</tw-passagedata>

Add Passage:
ShorthandPassage [tagA tagB]
Shorthand body

Add Javascript:
setup.foo = function() { return 1; };

Add CSS:
.foo { color: red; }

Add Events:
{ id: "evt1", passage: "Event1" }

Add Function [myFunc]:
function myFunc(a) { return a; }

Add Variable [myVar]:
123

Append Array [myArray]:
1, 2, 3

Append Variable to Class [MyClass]:
myVar: 1

Append Function to Class [MyClass]:
myMethod() { return 1; }

Replace Function [myFunc]:
function myFunc(a) { return a + 1; }

Replace Function Signature [myFunc]:
(a, b)

Insert Before [anchor [ONCE] [soft] [typeof:myFunc]]:
With:
inserted before

Insert After [anchor2] [ONCE]:
With:
inserted after

Insert Into Function [myFunc]:
someAnchor
With:
inserted body

Delete Block [some anchor]:

Rename Passage [OldName]:
NewName

Hook [myFunc]:
before:
before hook body
after:
after hook body
around:
around hook body

Insert Into Array [myArray]:
4, 5

Insert Into Object [setup.obj]:
key: "value"

Replace In Passage [PassageA]:
oldAnchor
With:
newAnchor

Delete Span [startAnchor] To [endAnchor]:

Prepend To Passage [PassageA]:
With:
prepended

Append To Passage [PassageA]:
With:
appended

Add Tag To Passage [PassageA]:
newtag

Remove Tag From Passage [PassageA]:
oldtag

Replace In Function [myFunc]:
anchor in fn
With:
replaced

Delete In Passage [PassageA]:
delete me

Move Passage [OldPlace] To [NewPlace]:

Merge Into Object [setup.obj]:
{
  nested: { a: 1 }
}

Clone Passage [Src1]: Dst1

Clone Passage [Src2]: As [Dst2]

Clone Passage [Src3] As [Dst3]:

Wrap Passage [PassageA]:
before:
before wrap
after:
after wrap

Replace In All Passages [tagA]:
anchorInTagged
With:
replacement

Add StoryVar [myStoryVar]:
0
"""


class ParserTests(unittest.TestCase):
    def setUp(self) -> None:
        self.mod = parse_mod_text(ALL_DIRECTIVES_MOD, "all.mod")
        self.by_kind: dict[str, list] = {}
        for d in self.mod.directives:
            self.by_kind.setdefault(d.kind, []).append(d)

    def test_metadata_header(self) -> None:
        meta = self.mod.metadata
        self.assertEqual(meta.name, "AllDirectives Mod")
        self.assertEqual(meta.version, "2.3.4")
        self.assertEqual(meta.author, "Tester")
        self.assertEqual(meta.description, "Synthetic coverage mod")
        self.assertEqual(meta.priority, 42)
        self.assertEqual(meta.requires, ["base.mod"])
        self.assertEqual(meta.optional_requires, ["optional.mod"])
        self.assertEqual(meta.modifies, ["PassageA", "setup.foo"])
        self.assertEqual(meta.stem, "all")

    def test_all_35_directives_plus_legacy_present(self) -> None:
        self.assertEqual(set(self.by_kind.keys()), set(ALL_DIRECTIVES))
        self.assertEqual(len(self.by_kind["legacy_replace"]), 1)
        self.assertEqual(len(self.by_kind["clone_passage"]), 3)
        self.assertEqual(len(self.by_kind["add_passage"]), 2)

    def test_all_13_guards_hoisted_and_inline(self) -> None:
        replace0 = self.by_kind["replace"][0]
        hoisted = {g.kind for g in replace0.guards}
        self.assertEqual(hoisted, set(ALL_GUARD_KINDS))
        guard_map = {g.kind: g.value for g in replace0.guards}
        self.assertEqual(guard_map["if_reg_exists"], r"foo\d+")
        self.assertEqual(guard_map["if_passage_contains"], "PassageA|needle]here")
        self.assertEqual(guard_map["if_version_at_least"], "0.8.0")
        self.assertEqual(guard_map["if_mod_loaded"], "base.mod")

        replace1 = self.by_kind["replace"][1]
        inline = {g.kind for g in replace1.guards}
        self.assertEqual(inline, {"if_exists"})
        self.assertEqual(replace1.guards[0].value, "inline text")
        self.assertEqual(replace1.replace, "new2")
        self.assertNotIn("IfExists", replace1.replace)

    def test_hoisted_guard_block_terminates_previous_directive_body(self) -> None:
        text = (
            "Add Tag To Passage [PassageFooter]:\n"
            "firsttag\n"
            "\n"
            "IfVersionAtLeast [0.8.0]:\n"
            "IfModLoaded [WhoIsHere-1.0.0.mod.zip]:\n"
            "Add Tag To Passage [PassageFooter]:\n"
            "secondtag\n"
        )
        mod = parse_mod_text(text, "hoisted_guards.mod")
        tags = [d for d in mod.directives if d.kind == "add_tag_to_passage"]
        self.assertEqual(len(tags), 2)

        self.assertEqual(tags[0].find, "firsttag")
        self.assertEqual(tags[0].guards, [])

        self.assertEqual(tags[1].find, "secondtag")
        self.assertEqual(
            [g.kind for g in tags[1].guards],
            ["if_version_at_least", "if_mod_loaded"],
        )
        self.assertEqual(
            [g.value for g in tags[1].guards],
            ["0.8.0", "WhoIsHere-1.0.0.mod.zip"],
        )

    def test_inline_guard_in_with_body_stays_on_current_directive(self) -> None:
        text = (
            "Replace:\n"
            "old\n"
            "With:\n"
            "IfExists [inline text]:\n"
            "new\n"
            "Add Tag To Passage [PassageFooter]:\n"
            "tagged\n"
        )
        mod = parse_mod_text(text, "inline_guard.mod")

        replaces = [d for d in mod.directives if d.kind == "replace"]
        self.assertEqual(len(replaces), 1)
        rep = replaces[0]
        self.assertEqual(rep.find, "old")
        self.assertEqual(rep.replace, "new")
        self.assertEqual(
            [(g.kind, g.value) for g in rep.guards],
            [("if_exists", "inline text")],
        )

        tags = [d for d in mod.directives if d.kind == "add_tag_to_passage"]
        self.assertEqual(len(tags), 1)
        self.assertEqual(tags[0].find, "tagged")
        self.assertEqual(tags[0].guards, [])

    def test_legacy_split_and_comment_tilde(self) -> None:
        legacy = self.by_kind["legacy_replace"][0]
        self.assertIn("&lt;&lt;old&gt;&gt;", legacy.find)
        self.assertIn("<<new>>", legacy.replace)
        self.assertIn("<e>", legacy.replace)
        self.assertEqual(legacy.line_no, 30)

        mod = parse_mod_text(
            "~~~~\nold /* a ~ b */\n~\nnew\n~~\n", "legacy.mod"
        )
        self.assertEqual(len(mod.directives), 1)
        d = mod.directives[0]
        self.assertEqual(d.kind, "legacy_replace")
        self.assertIn("/* a ~ b */", d.find)
        self.assertEqual(d.replace, "new")

    def test_modifiers(self) -> None:
        ib = self.by_kind["insert_before"][0]
        self.assertEqual(ib.target, "anchor")
        self.assertEqual(ib.modifiers, ["ONCE", "soft", "typeof:myFunc"])
        self.assertEqual(ib.replace, "inserted before")
        ia = self.by_kind["insert_after"][0]
        self.assertEqual(ia.target, "anchor2")
        self.assertEqual(ia.modifiers, ["ONCE"])
        self.assertEqual(ia.replace, "inserted after")

    def test_clone_three_syntaxes(self) -> None:
        clones = self.by_kind["clone_passage"]
        pairs = {(d.target, d.secondary_target) for d in clones}
        self.assertEqual(
            pairs, {("Src1", "Dst1"), ("Src2", "Dst2"), ("Src3", "Dst3")}
        )

    def test_structured_sections_and_fields(self) -> None:
        rr = self.by_kind["replace_reg"][0]
        self.assertEqual(rr.target, r"foo(\d+)")
        self.assertEqual(rr.with_groups, [(1, "bar$1"), (2, "baz")])

        ap = self.by_kind["add_passage"][0]
        self.assertEqual(ap.target, "NewPassage")
        self.assertEqual(ap.passage_meta["pid"], "auto")
        self.assertEqual(ap.passage_meta["tags"], ["tag1", "tag2"])
        self.assertEqual(ap.passage_meta["position"], "100,100")
        self.assertIn("raw_tag", ap.passage_meta)
        self.assertIn("<<if $x>>", ap.replace)
        self.assertIn("<<if $x>>", ap.passage_meta["decoded_body"])

        ap2 = self.by_kind["add_passage"][1]
        self.assertEqual(ap2.target, "ShorthandPassage")
        self.assertEqual(ap2.passage_meta["tags"], ["tagA", "tagB"])
        self.assertEqual(ap2.replace.strip(), "Shorthand body")

        hook = self.by_kind["hook"][0]
        self.assertEqual(hook.target, "myFunc")
        self.assertEqual(set(hook.sub_sections.keys()), {"before", "after", "around"})
        self.assertEqual(hook.sub_sections["before"], "before hook body")

        wrap = self.by_kind["wrap_passage"][0]
        self.assertEqual(wrap.sub_sections["before"], "before wrap")
        self.assertEqual(wrap.sub_sections["after"], "after wrap")

        ds = self.by_kind["delete_span"][0]
        self.assertEqual((ds.target, ds.secondary_target), ("startAnchor", "endAnchor"))

        mv = self.by_kind["move_passage"][0]
        self.assertEqual((mv.target, mv.secondary_target), ("OldPlace", "NewPlace"))

        rn = self.by_kind["rename_passage"][0]
        self.assertEqual((rn.target, rn.secondary_target), ("OldName", "NewName"))

        av = self.by_kind["add_variable"][0]
        self.assertEqual((av.target, av.replace), ("myVar", "123"))

        asv = self.by_kind["add_storyvar"][0]
        self.assertEqual((asv.target, asv.replace), ("myStoryVar", "0"))

        rfs = self.by_kind["replace_function_signature"][0]
        self.assertEqual(rfs.replace, "(a, b)")

        obj = self.by_kind["merge_into_object"][0]
        self.assertEqual(obj.target, "setup.obj")
        self.assertIn("nested:", obj.replace)

        aj = self.by_kind["add_javascript"][0]
        self.assertIn("setup.foo = function", aj.replace)
        ac = self.by_kind["add_css"][0]
        self.assertEqual(ac.replace, ".foo { color: red; }")
        ae = self.by_kind["add_events"][0]
        self.assertEqual(ae.target, "setup.Events.db")
        self.assertIn("evt1", ae.replace)

        rip = self.by_kind["replace_in_passage"][0]
        self.assertEqual((rip.target, rip.find, rip.replace), ("PassageA", "oldAnchor", "newAnchor"))

        iap = self.by_kind["replace_in_all_passages"][0]
        self.assertEqual((iap.target, iap.find, iap.replace), ("tagA", "anchorInTagged", "replacement"))

        iif = self.by_kind["insert_into_function"][0]
        self.assertEqual((iif.target, iif.find, iif.replace), ("myFunc", "someAnchor", "inserted body"))

        rif = self.by_kind["replace_in_function"][0]
        self.assertEqual((rif.target, rif.find, rif.replace), ("myFunc", "anchor in fn", "replaced"))

        ptp = self.by_kind["prepend_to_passage"][0]
        self.assertEqual((ptp.target, ptp.replace), ("PassageA", "prepended"))
        atp = self.by_kind["append_to_passage"][0]
        self.assertEqual((atp.target, atp.replace), ("PassageA", "appended"))

        att = self.by_kind["add_tag_to_passage"][0]
        self.assertEqual((att.target, att.find), ("PassageA", "newtag"))
        rtf = self.by_kind["remove_tag_from_passage"][0]
        self.assertEqual((rtf.target, rtf.find), ("PassageA", "oldtag"))

        dip = self.by_kind["delete_in_passage"][0]
        self.assertEqual((dip.target, dip.find), ("PassageA", "delete me"))

    def test_kitty_encode_detection(self) -> None:
        self.assertEqual(detect_kitty_encode(b"Replace:\nfoo\nWith:\nbar\n"), (False, ""))
        enc, reason = detect_kitty_encode(b"KITTY_ENCODE_V1\nabc")
        self.assertTrue(enc)
        self.assertIn("KittyEncode", reason)
        enc2, _ = detect_kitty_encode(b"KE1:abcdef")
        self.assertTrue(enc2)
        enc3, _ = detect_kitty_encode(b"\x00\x01\x02binary")
        self.assertTrue(enc3)
        enc4, _ = detect_kitty_encode(b"\xff\xfe\xfa\xfb")
        self.assertTrue(enc4)

        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "encrypted.mod"
            p.write_bytes(b"KITTY_ENCODED\npayload\n")
            with self.assertRaises(KittyEncodeError):
                parse_mod_file(p)
            with self.assertRaises(KittyEncodeError):
                parse_mod_text("KE1:dGVzdA==\n", "memory.mod")

    def test_real_mod_files_parse_without_exception(self) -> None:
        if not KITTY_MODS_DIR.is_dir():
            self.skipTest(
                f"kitty-mods directory not found: {KITTY_MODS_DIR} "
                "(set KP2ML_KITTY_MODS_DIR or KP2ML_GAME_DIR)"
            )
        files = sorted(KITTY_MODS_DIR.glob("*.mod"))
        self.assertGreaterEqual(len(files), 8)
        counts: dict[str, int] = {}
        for path in files:
            with self.subTest(mod=path.name):
                parsed = parse_mod_file(path)
                self.assertGreater(len(parsed.directives), 0)
                counts[path.name] = len(parsed.directives)

        self.assertEqual(counts["Night&Garment V0.1.4.mod"], 8)
        self.assertGreater(counts["Bits_Fun_V1.3.3f.mod"], 1000)
        bits = parse_mod_file(KITTY_MODS_DIR / "Bits_Fun_V1.3.3f.mod")
        kinds = Counter(d.kind for d in bits.directives)
        self.assertIn("legacy_replace", kinds)
        self.assertEqual(kinds["insert_into_function"], 1)
        self.assertEqual(kinds["replace"], 1)
        self.assertEqual(kinds["add_passage"], 109)

    def test_multi_passagedata_add_passage_block(self) -> None:
        src = (
            "IfModLoaded [Base.mod]:\n"
            "Add Passage:\n"
            '<tw-passagedata pid="1" name="MultiOne" tags="nobr" position="1,1" size="100,100">'
            "Body 1</tw-passagedata>\n"
            '<tw-passagedata pid="2" name="MultiTwo" tags="widget nobr" position="2,2" size="100,100">'
            "Body 2</tw-passagedata>\n"
        )
        parsed = parse_mod_text(src, "multi_passage.mod")
        self.assertEqual(len(parsed.directives), 2)
        self.assertEqual([d.target for d in parsed.directives], ["MultiOne", "MultiTwo"])
        self.assertEqual([d.replace for d in parsed.directives], ["Body 1", "Body 2"])
        self.assertEqual(parsed.directives[1].passage_meta["tags"], ["widget", "nobr"])
        for d in parsed.directives:
            self.assertEqual([(g.kind, g.value) for g in d.guards], [("if_mod_loaded", "Base.mod")])


class DependencyTests(unittest.TestCase):
    def _write_mod(
        self, directory: Path, stem: str, body: str, sidecar: dict | None = None
    ) -> Path:
        path = directory / f"{stem}.mod"
        path.write_text(body, encoding="utf-8")
        if sidecar is not None:
            (directory / f"{stem}.json").write_text(
                json.dumps(sidecar), encoding="utf-8"
            )
        return path

    def test_sidecar_global_priority_and_optional_deps(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            self._write_mod(d, "a", "# Priority: 500\nAdd Javascript:\nvar a = 1;\n")
            self._write_mod(
                d, "b", "# Priority: 1000\nAdd Javascript:\nvar b = 1;\n",
                sidecar={"dependencies": ["a", "?opt_missing"]},
            )
            self._write_mod(
                d, "c", "# Priority: 10\nAdd Javascript:\nvar c = 1;\n"
            )
            # Global registry adds a dependency -> overridden by sidecar for b.
            global_path = d / "cm_dependencies.json"
            global_path.write_text(
                json.dumps({"c": ["a"], "b": ["c"]}), encoding="utf-8"
            )

            mods = [parse_mod_file(p) for p in sorted(d.glob("*.mod"))]
            result = resolve_mod_order(mods, cm_dependencies_path=global_path)
            order = [m.metadata.stem for m in result.ordered_mods]
            self.assertEqual(order, ["a", "c", "b"])
            # Unknown optional dep is not reported as missing.
            self.assertEqual(result.missing_dependencies, [])

            # Hard missing dependency is reported.
            self._write_mod(
                d, "e", "Add Javascript:\nvar e = 1;\n",
                sidecar={"dependencies": ["missing_hard"]},
            )
            mods2 = [parse_mod_file(p) for p in sorted(d.glob("*.mod"))]
            result2 = resolve_mod_order(mods2)
            self.assertTrue(result2.missing_dependencies)

    def test_explicit_load_order(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            for stem, prio in (("a", 1), ("b", 2), ("c", 3)):
                self._write_mod(
                    d, stem, f"# Priority: {prio}\nAdd Javascript:\nvar {stem} = 1;\n"
                )
            mods = [parse_mod_file(p) for p in sorted(d.glob("*.mod"))]
            result = resolve_mod_order(mods, load_order=["c", "b", "a"])
            self.assertEqual(
                [m.metadata.stem for m in result.ordered_mods], ["c", "b", "a"]
            )

    def test_cycle_detection(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            self._write_mod(d, "x", "Add Javascript:\nvar x = 1;\n", sidecar={"dependencies": ["y"]})
            self._write_mod(d, "y", "Add Javascript:\nvar y = 1;\n", sidecar={"dependencies": ["x"]})
            mods = [parse_mod_file(p) for p in sorted(d.glob("*.mod"))]
            result = resolve_mod_order(mods)
            self.assertTrue(result.cycle_warnings)
            self.assertEqual(
                sorted(m.metadata.stem for m in result.ordered_mods), ["x", "y"]
            )

    def test_inner_replacement_intra_and_cross_mod(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            # Intra-mod: later Replace target inside earlier Add Passage body.
            self._write_mod(
                d,
                "a",
                "Add Passage:\nTestPassage\nHello world\n\n"
                "Replace:\nworld\nWith:\nthere\n",
            )
            # Cross-mod chain: B replaces TOKEN_A inside A's JS payload;
            # C replaces the TOKEN_B produced by B.
            self._write_mod(
                d,
                "b",
                'Add Javascript:\nconst msg = "TOKEN_A";\n',
            )
            self._write_mod(
                d,
                "c",
                "Replace:\nTOKEN_A\nWith:\nTOKEN_B\n",
            )
            self._write_mod(
                d,
                "d",
                "Replace:\nTOKEN_B\nWith:\nTOKEN_C\n",
            )

            mods = [parse_mod_file(p) for p in sorted(d.glob("*.mod"))]
            result = resolve_mod_order(mods)
            self.assertEqual(result.inner_replacements_applied, 3)

            by_stem = {m.metadata.stem: m for m in result.ordered_mods}
            a_directives = by_stem["a"].directives
            self.assertEqual([dd.kind for dd in a_directives], ["add_passage"])
            self.assertEqual(a_directives[0].replace, "Hello there")

            b_directives = by_stem["b"].directives
            self.assertEqual(len(b_directives), 1)
            self.assertIn("TOKEN_C", b_directives[0].replace)
            self.assertEqual(by_stem["c"].directives, [])
            self.assertEqual(by_stem["d"].directives, [])

    def test_inner_replacement_disabled(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            self._write_mod(d, "a", "Add Javascript:\nconst x = 'OLD';\n")
            self._write_mod(d, "b", "Replace:\nOLD\nWith:\nNEW\n")
            mods = [parse_mod_file(p) for p in sorted(d.glob("*.mod"))]
            result = resolve_mod_order(mods, resolve_inner=False)
            self.assertEqual(result.inner_replacements_applied, 0)
            by_stem = {m.metadata.stem: m for m in result.ordered_mods}
            self.assertIn("OLD", by_stem["a"].directives[0].replace)
            self.assertEqual(len(by_stem["b"].directives), 1)


if __name__ == "__main__":
    unittest.main()
