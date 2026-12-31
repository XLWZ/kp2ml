# SPDX-License-Identifier: LicenseRef-MITNC-1.1
# Rights-Reserved: TDM reserved under EU 2019/790 Art. 4(3), subject to LICENSE
"""Tests for kp2ml runtime generators (mod3) and Route D coprocessor."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

from kp2ml import route_d
from kp2ml.models import (
    DEFAULT_COT_HTML,
    DEFAULT_ECOSYSTEM_LINUX_ZIP,
    BlacklistReason,
    CanonicalIndex,
    CanonicalModule,
    CanonicalPassage,
    ClassifiedDirective,
    Directive,
    GuardClause,
    RouteStrategy,
    RuntimeOperation,
    Tier,
)
from kp2ml.route_d import (
    ROUTE_D_BINARY_MEMBER,
    ROUTE_D_LIB_MEMBERS,
    _compute_unique_hunk,
    _minimal_unique_hunk,
    _parse_modules,
    _parse_passages,
    is_route_d_available,
    run_route_d_diff,
    sanitize_text_privacy,
)
from kp2ml.runtime_gen import (
    AUTO_PARAM_HELPER,
    PRELOAD_HELPER_CORE,
    SCRIPT_HELPER_CORE,
    _as_function_expr,
    generate_preload_runtime,
    generate_script_runtime,
)

NODE = shutil.which("node")


def _run_node(script: str, timeout: int = 30) -> subprocess.CompletedProcess:
    with tempfile.TemporaryDirectory(prefix="kp2ml_test_node_") as td:
        p = Path(td) / "test.js"
        p.write_text(script, encoding="utf-8")
        try:
            return subprocess.run([NODE, str(p)], capture_output=True, text=True, timeout=timeout)
        finally:
            pass


def _node_check(js: str, *, wrapper: bool = True, preamble: str = "", timeout: int = 30) -> subprocess.CompletedProcess:
    with tempfile.TemporaryDirectory(prefix="kp2ml_test_check_") as td:
        p = Path(td) / "check.js"
        if wrapper:
            body = preamble + "(async () => {return " + js + "\n})()\n"
        else:
            body = preamble + js
        p.write_text(body, encoding="utf-8")
        return subprocess.run([NODE, "--check", str(p)], capture_output=True, text=True, timeout=timeout)


# ===========================================================================
# Preload runtime tests
# ===========================================================================


class PreloadRuntimeTests(unittest.TestCase):
    def test_empty_or_only_script_stage_returns_none(self):
        self.assertIsNone(generate_preload_runtime("m", []))
        only_script = [RuntimeOperation("script", "storyvar", {"name": "x", "value_js": "1"})]
        self.assertIsNone(generate_preload_runtime("m", only_script))

    def test_redlines_start_byte0_no_bom_no_leading_semicolon_or_comment(self):
        ops = [
            RuntimeOperation("preload", "inject_passage", {"name": "P", "tags": ["nobr"], "content": "hi"}),
            RuntimeOperation("preload", "add_tag", {"passage": "Start", "tag": "nobr"}),
        ]
        js = generate_preload_runtime("my_mod", ops, game_version="v0.8.5e")
        self.assertIsNotNone(js)
        assert js is not None
        self.assertEqual(js[:8], "(() => {")
        self.assertTrue(js.startswith("(() => {\n"))
        self.assertFalse(js.startswith("\ufeff"))
        self.assertFalse(js.lstrip() != js, "no leading whitespace allowed")
        self.assertNotIn("\ufeff", js)
        self.assertTrue(js.rstrip().endswith("})();"))
        self.assertRegex(js, r'return Promise\.resolve\("ok"\);')
        # ModI18N redline: never touch scriptFileItems / styleFileItems.
        self.assertNotIn("scriptFileItems", js)
        self.assertNotIn("styleFileItems", js)
        # Required verified mutation pattern APIs.
        self.assertIn("getSC2DataInfoAfterPatch", js)
        self.assertIn("cloneSC2DataInfo", js)
        self.assertIn("back2Array", js)
        self.assertIn("replaceFollowSC2DataInfo", js)
        self.assertIn("updatePassageDataMany", js)
        self.assertIn(".clean()", js)
        # No Windows-drive-like substring (e.g. "e:\\") that Tier 1 host-path
        # scanners would flag as a host absolute path leak.
        self.assertIsNone(re.search(r"[A-Za-z]:\\\\", js))

    def test_preload_passes_js_preloader_wrapper_node_check(self):
        if not NODE:
            self.skipTest("node not available")
        ops = [
            RuntimeOperation("preload", "inject_passage", {"name": 'Bad: "Name"', "tags": "nobr", "content": "</script> \u2028"}),
            RuntimeOperation(
                "preload",
                "replace_in_all_passages",
                {"tag": "t", "find": "a", "replace": "b", "is_regex": False, "flags": ""},
                [GuardClause("if_version_at_least", "0.8.5e")],
            ),
        ]
        js = generate_preload_runtime("my_mod", ops)
        r = _node_check(js, wrapper=True)
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_preload_helper_core_under_5kb(self):
        self.assertLess(len(PRELOAD_HELPER_CORE.encode("utf-8")), 5 * 1024)
        one = generate_preload_runtime(
            "m", [RuntimeOperation("preload", "add_tag", {"passage": "Start", "tag": "x"})]
        )
        assert one is not None
        self.assertLess(len(one.encode("utf-8")), 5 * 1024)

    def test_preload_ops_functional_in_node_vm(self):
        if not NODE:
            self.skipTest("node not available")
        ops = [
            RuntimeOperation(
                "preload",
                "inject_passage",
                {"name": "Dyn:Bad Name", "tags": "nobr foo", "content": "Hello <b>x</b>"},
                [GuardClause("if_mod_loaded", "ModI18N")],
            ),
            RuntimeOperation(
                "preload",
                "inject_passage",
                {"name": "SkippedInjection", "tags": [], "content": "nope"},
                [GuardClause("if_mod_not_loaded", "ModI18N")],
            ),
            RuntimeOperation("preload", "add_tag", {"passage": "Start", "tag": "newtag extra"}),
            RuntimeOperation("preload", "remove_tag", {"passage": "Start", "tag": "nobr"}),
            RuntimeOperation("preload", "clone_passage", {"src": "Start", "dst": "StartCopy"}),
            RuntimeOperation("preload", "wrap_passage", {"passage": "StartCopy", "before": "BEFORE", "after": "AFTER"}),
            RuntimeOperation("preload", "rename_passage", {"old_name": "OldName", "new_name": "Renamed"}),
            RuntimeOperation("preload", "move_passage", {"old_name": "MoveSrc", "new_name": "MoveDst"}),
            RuntimeOperation(
                "preload",
                "replace_in_all_passages",
                {"tag": "tagme", "find": "foo", "replace": "FOO", "is_regex": False, "flags": ""},
                [GuardClause("if_passage_has_tag", "Tagged1|tagme")],
            ),
            RuntimeOperation(
                "preload",
                "replace_in_passage_guarded",
                {"passage": "Start", "find": "hello", "replace": "HI", "is_regex": False, "flags": "", "all": True},
                [GuardClause("if_version_at_least", "0.8.5e")],
            ),
            RuntimeOperation(
                "preload",
                "replace_in_passage_guarded",
                {"passage": "Start", "find": "HI", "replace": "NEVER", "all": True},
                [GuardClause("if_version_at_least", "99999.0.0")],
            ),
            RuntimeOperation(
                "preload",
                "delete_in_passage",
                {"passage": "Start", "find": "HELLO"},
                [GuardClause("if_passage_contains", "Start|hello")],
            ),
            RuntimeOperation("preload", "delete_passage", {"passage": "Doomed"}),
            RuntimeOperation(
                "preload",
                "wrap_passage",
                {"passage": "Start", "before": "PRE", "after": "POST"},
                [GuardClause("if_exists", "hello")],
            ),
            RuntimeOperation(
                "preload",
                "add_tag",
                {"passage": "Start", "tag": "neverseen"},
                [GuardClause("if_reg_exists", "THIS_REGEX_MATCHES_NOTHING_ZZZ")],
            ),
            RuntimeOperation(
                "preload",
                "add_tag",
                {"passage": "Start", "tag": "whoishere-guard"},
                [GuardClause("if_mod_loaded", "WhoIsHere-1.0.0.mod.zip")],
            ),
        ]
        js = generate_preload_runtime("my_mod", ops)
        assert js is not None
        harness = r'''
const vm = require("vm");
const code = __CODE__;
function makeItem(o){ return Object.assign({name:"",id:0,tags:[],content:"",position:"",size:""}, o); }
function makeMap(){ return new Map(); }
function createEnv(withUpdate){
  let live = makeMap();
  live.set("Start", makeItem({id:1,name:"Start",tags:["nobr"],content:'hello hello <<goto "MoveSrc">> <<link "Go" "MoveSrc">> <<link "Go", "MoveSrc">> <<display "MoveSrc">> <<include "MoveSrc">> passage: "MoveSrc" [[MoveSrc]] [[Go|MoveSrc]] [[Go->MoveSrc]] [[MoveSrc<-Go]] [[MoveSrc|NotTarget]] [[MoveSrc->NotTarget]]'}));
  live.set("OldName", makeItem({id:2,name:"OldName",tags:[],content:"old"}));
  live.set("MoveSrc", makeItem({id:3,name:"MoveSrc",tags:[],content:"move"}));
  live.set("Doomed", makeItem({id:4,name:"Doomed",tags:[],content:"bye"}));
  live.set("Tagged1", makeItem({id:5,name:"Tagged1",tags:["tagme"],content:"foo bar foo"}));
  live.set("TaggedNo", makeItem({id:6,name:"TaggedNo",tags:["tagmex"],content:"foo"}));
  live.set("Version", makeItem({id:7,name:"Version",tags:["nobr"],content:'<<set Config.saves.version to "v0.8.5e">>'}));
  let replaced = null, updateCalls = 0;
  const scriptFiles = {items: [{id:1,name:"vanilla.js",content:"ORIGINAL"}]};
  const styleFiles = {items: [{id:1,name:"vanilla.css",content:"ORIGINAL"}]};
  const sc = {
    scriptFileItems: scriptFiles,
    styleFileItems: styleFiles,
    passageDataItems: { get map(){ return live; }, items: [], back2Array(){ this.items = Array.from(live.values()); } },
    cloneSC2DataInfo(){
      return {
        scriptFileItems: {items: scriptFiles.items.map(x=>Object.assign({},x))},
        styleFileItems: {items: styleFiles.items.map(x=>Object.assign({},x))},
        passageDataItems: {
          map: new Map(Array.from(live, ([k,v]) => [k, makeItem({name:v.name,id:v.id,tags:[...v.tags],content:v.content,position:v.position,size:v.size})])),
          items: [],
          back2Array(){ this.items = Array.from(this.map.values()); },
        },
        cleanCalls: 0,
        clean(){ this.cleanCalls++; },
      };
    },
    cleanCalls: 0,
    clean(){ this.cleanCalls++; },
  };
  const mgr = {
    getSC2DataInfoAfterPatch(){ return sc; },
    getModLoader(){ return { getModZip(n){ return n === "ModI18N" ? {fileName:"ModI18N-0.8.5e-chs-1.0.0.mod.zip", modInfo:{name:"ModI18N", fileName:"ModI18N-0.8.5e-chs-1.0.0.mod.zip"}} : undefined; } }; },
  };
  const utils = {
    getModListName(){ return ["ModI18N","WhoIsHere"]; },
    getModZip(n){ return mgr.getModLoader().getModZip(n); },
    replaceFollowSC2DataInfo(newSc, oldSc){ replaced = new Map(newSc.passageDataItems.map); },
  };
  if (withUpdate) {
    utils.updatePassageDataMany = function(list, force){ updateCalls++; for (const it of list) live.set(it.name, it); };
  }
  const win = { modSC2DataManager: mgr, modUtils: utils, Config:{saves:{version:"v0.8.5e"}} };
  win.window = win;
  const sandbox = { window: win, console };
  vm.createContext(sandbox);
  return { sandbox, getReplaced: ()=>replaced, getLive: ()=>live, getUpdateCalls: ()=>updateCalls, scriptFiles, styleFiles };
}
(async () => {
  const env = createEnv(true);
  await vm.runInContext("(async () => {return " + code + "\n})()", env.sandbox);
  const out = env.getReplaced();
  const o = {};
  for (const [k,v] of out) o[k] = {name:v.name, id:v.id, tags:v.tags, content:v.content};
  const env2 = createEnv(false);
  await vm.runInContext("(async () => {return " + code + "\n})()", env2.sandbox);
  const out2 = env2.getReplaced();
  console.log(JSON.stringify({
    out: o,
    updateCalls: env.getUpdateCalls(),
    scriptFiles: env.scriptFiles.items,
    styleFiles: env.styleFiles.items,
    fallbackHasInjected: !!(out2 && out2.get("Dyn:Bad Name")),
    fallbackUpdateCalls: env2.getUpdateCalls(),
  }));
})().catch(e => { console.error(e); process.exit(1); });
'''.replace("__CODE__", json.dumps(js))
        r = _run_node(harness)
        self.assertEqual(r.returncode, 0, r.stderr)
        data = json.loads(r.stdout.strip().splitlines()[-1])
        out = data["out"]
        # inject with forbidden chars went through updatePassageDataMany; guarded skip worked
        self.assertIn("Dyn:Bad Name", out)
        self.assertEqual(out["Dyn:Bad Name"]["id"], 0)
        self.assertEqual(out["Dyn:Bad Name"]["tags"], ["nobr", "foo"])
        self.assertEqual(out["Dyn:Bad Name"]["content"], "Hello <b>x</b>")
        self.assertNotIn("SkippedInjection", out)
        self.assertEqual(data["updateCalls"], 1)
        self.assertEqual(data["scriptFiles"], [{"id": 1, "name": "vanilla.js", "content": "ORIGINAL"}])
        self.assertEqual(data["styleFiles"], [{"id": 1, "name": "vanilla.css", "content": "ORIGINAL"}])
        # fallback without updatePassageDataMany
        self.assertTrue(data["fallbackHasInjected"])
        self.assertEqual(data["fallbackUpdateCalls"], 0)

        # Start passage transform assertions
        start = out["Start"]
        self.assertEqual(start["tags"], ["newtag", "extra", "whoishere-guard"])
        content = start["content"]
        self.assertTrue(content.startswith("PRE\n"))
        self.assertTrue(content.endswith("\nPOST"))
        # move passage rewrote goto/link/display/include/passage: references
        for target in ("<<goto \"MoveDst\">>", "<<link \"Go\" \"MoveDst\">>", "<<link \"Go\", \"MoveDst\">>",
                       "<<display \"MoveDst\">>", "<<include \"MoveDst\">>", 'passage: "MoveDst"',
                       "[[MoveDst]]", "[[Go|MoveDst]]", "[[Go->MoveDst]]", "[[MoveDst<-Go]]"):
            self.assertIn(target, content, target)
        # wiki links where MoveSrc is only the label/target-of-other must stay
        self.assertIn("[[MoveSrc|NotTarget]]", content)
        self.assertIn("[[MoveSrc->NotTarget]]", content)
        self.assertNotIn('<<goto "MoveSrc">>', content)
        self.assertNotIn("[[MoveSrc]]", content)
        self.assertNotIn("[[Go|MoveSrc]]", content)
        self.assertNotIn("[[Go->MoveSrc]]", content)
        self.assertNotIn("[[MoveSrc<-Go]]", content)
        # replace_in_all_passages on Tagged1 (first occurrence only)
        self.assertEqual(out["Tagged1"]["content"], "FOO bar foo")
        # exact tag membership: tagmex must NOT match tagme
        self.assertEqual(out["TaggedNo"]["content"], "foo")
        # replace_in_passage_guarded ran with version 0.8.5e; 99999 guard skipped
        self.assertIn("HI HI", out["Start"]["content"])
        self.assertNotIn("NEVER", out["Start"]["content"])
        # delete_passage / rename / clone+wrap
        self.assertNotIn("Doomed", out)
        self.assertNotIn("OldName", out)
        self.assertEqual(out["Renamed"]["name"], "Renamed")
        self.assertEqual(out["StartCopy"]["name"], "StartCopy")
        self.assertEqual(out["StartCopy"]["id"], 0)
        self.assertTrue(out["StartCopy"]["content"].startswith("BEFORE\n"))
        self.assertTrue(out["StartCopy"]["content"].endswith("\nAFTER"))
        self.assertEqual(out["MoveDst"]["name"], "MoveDst")
        # model_version guard and regex-exists guard skipped adding tags
        self.assertNotIn("neverseen", out["Start"]["tags"])
        # filename-style IfModLoaded matches loaded mod bootstrap name "WhoIsHere"
        self.assertIn("whoishere-guard", out["Start"]["tags"])


# ===========================================================================
# Script runtime tests
# ===========================================================================


class ScriptRuntimeTests(unittest.TestCase):
    def test_empty_or_only_preload_returns_none(self):
        self.assertIsNone(generate_script_runtime("m", []))
        self.assertIsNone(
            generate_script_runtime("m", [RuntimeOperation("preload", "delete_passage", {"passage": "X"})])
        )

    def test_redlines_leading_semicolon_and_no_saveStateFields(self):
        ops = [RuntimeOperation("script", "storyvar", {"name": "foo", "value_js": "1"})]
        js = generate_script_runtime("my_mod", ops)
        self.assertIsNotNone(js)
        assert js is not None
        self.assertTrue(js.startswith(';(function () {\n"use strict";'))
        self.assertTrue(js.rstrip().endswith("})();"))
        self.assertIn('if (window["__kp2ml_" + MOD_SLUG + "_rt"]) return;', js)
        self.assertIn('window["__kp2ml_" + MOD_SLUG + "_rt"] = true;', js)
        self.assertNotIn("saveStateFields", js)
        self.assertNotIn("\ufeff", js)
        self.assertNotIn("/home/", js)
        self.assertNotIn("C:\\", js)
        self.assertIsNone(re.search(r"[A-Za-z]:\\\\", js))
        # helper names required by the contract exist
        for fn in ("kpCheckGuards", "kpMergeMissing", "kpHook", "kpEnsureStoryVar"):
            self.assertIn("function " + fn, js)

    def test_script_helper_core_under_5kb(self):
        self.assertLess(len(SCRIPT_HELPER_CORE.encode("utf-8")), 5 * 1024)
        self.assertLess(len(SCRIPT_HELPER_CORE.encode("utf-8")), 5000)

    def test_script_passes_node_check_after_semicolonless_previous_script(self):
        if not NODE:
            self.skipTest("node not available")
        ops = [
            RuntimeOperation(
                "script",
                "hook",
                {"target": "setup.people.get_name", "before": "args[0] = args[0] + '!';", "after": "return _result;", "mod": "m"},
                [GuardClause("if_mod_loaded", "ModI18N")],
            ),
            RuntimeOperation("script", "guarded_js", {"code": "window.__x = 1;"}, []),
            RuntimeOperation("script", "version_check", {"min_version": "0.8.5e"}),
        ]
        js = generate_script_runtime("my_mod", ops)
        assert js is not None
        # A semicolon-less WhoIsHere-style IIFE call immediately before our script.
        preamble = "var wihStub = {a: 1}\n(function(){ window.__wih = 1 })()\n"
        r = _node_check(js, wrapper=False, preamble=preamble)
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_script_runtime_functional_helpers_and_ops(self):
        if not NODE:
            self.skipTest("node not available")
        ops = [
            RuntimeOperation(
                "script",
                "hook",
                {
                    "target": "setup.people.get_name",
                    "before": "args[0] = args[0] + '!';",
                    "after": "if (_result === 'bob') return 'AFTER_OVERRIDE';",
                    "mod": "m",
                },
            ),
            RuntimeOperation(
                "script",
                "hook",
                {"target": "setup.people.get_name", "around": "const r = origBound.apply(this, args); return r + '|around';"},
            ),
            RuntimeOperation(
                "script",
                "hook",
                {"target": "Person.prototype.compute", "after": "return _result + 1;"},
            ),
            RuntimeOperation("script", "merge_into_object", {"target": "setup.miscitems", "patch_js": "{a: 10, b: {c: 2, d: 3}}"}),
            RuntimeOperation("script", "insert_into_object", {"target": "setup.miscitems", "key": "k", "value_js": "42"}),
            RuntimeOperation(
                "script",
                "insert_into_object",
                {"target": "setup.miscitems", "raw_entries_js": "raw1: 'x', raw2: 2, keep: false"},
            ),
            RuntimeOperation("script", "insert_into_object", {"target": "setup.miscitems", "key": "a", "value_js": "5"}),
            RuntimeOperation(
                "script",
                "append_function_to_class",
                {
                    "cls": "Person",
                    "name": "hello",
                    "body_js": "function (n = 'x', {a, b} = {}, ...rest) { return [n, a, b, rest.length, this.id].join(':'); }",
                    "is_static": False,
                },
            ),
            RuntimeOperation(
                "script",
                "append_function_to_class",
                {"cls": "Person", "name": "make", "body_js": "make(id) { return new Person(id); }", "is_static": True},
            ),
            RuntimeOperation(
                "script",
                "append_function_to_class",
                {"cls": "Person", "name": "double", "body_js": "double: function (x) { return x * 2; }", "is_static": False},
            ),
            RuntimeOperation(
                "script",
                "append_variable_to_class",
                {"cls": "Person", "name": "PI", "value_js": "3.14", "is_static": True},
            ),
            RuntimeOperation("script", "append_array", {"target": "setup.arr", "items_js": "1, 2"}),
            RuntimeOperation(
                "script",
                "insert_into_array",
                {"target": "setup.arr", "anchor_js": "2", "items_js": "[8, 9]", "position": "after"},
            ),
            RuntimeOperation("script", "add_events", {"events_js": "{id: 'e1'}", "position": "start"}),
            RuntimeOperation("script", "storyvar", {"name": "$myvar", "value_js": "[]"}),
            RuntimeOperation("script", "add_variable", {"name": "oldvar", "value_js": "7"}),
            RuntimeOperation(
                "script",
                "guarded_js",
                {"code": "window.__guard_99999 = true;"},
                [GuardClause("if_version_at_least", "99999.0.0")],
            ),
            RuntimeOperation(
                "script",
                "guarded_js",
                {"code": "window.__guard_fn = true;"},
                [GuardClause("if_function_exists", "Person.prototype.hello")],
            ),
            RuntimeOperation(
                "script",
                "guarded_js",
                {"code": "window.__guard_mod = true;"},
                [GuardClause("if_mod_loaded", "ModI18N")],
            ),
            RuntimeOperation(
                "script",
                "guarded_js",
                {"code": "window.__guard_v999 = false;"},
                [GuardClause("if_version_at_least", "99999.0.0")],
            ),
            RuntimeOperation(
                "script",
                "guarded_js",
                {"code": "window.__guard_passage = true;"},
                [GuardClause("if_passage_contains", "Start|hello")],
            ),
            RuntimeOperation(
                "script",
                "guarded_js",
                {"code": "window.__guard_tag = true;"},
                [GuardClause("if_passage_has_tag", "Start|tagme")],
            ),
            RuntimeOperation(
                "script",
                "guarded_js",
                {"code": "window.__guard_mod_fn = true;"},
                [GuardClause("if_function_exists", "setup.people.get_name")],
            ),
            RuntimeOperation(
                "script",
                "guarded_js",
                {"code": "window.__guard_passage_not_exist = false;"},
                [GuardClause("if_passage_exists", "NoSuchPassage")],
            ),
            RuntimeOperation("script", "version_check", {"min_version": "0.8.5e"}),
        ]
        js = generate_script_runtime("my_mod", ops)
        assert js is not None
        harness = r'''
const vm = require("vm");
const code = __CODE__;
const listeners = {};
const saveHandlers = [];
const document = {};
let storyVarFactoryCalls = 0;
const jQuery = function(sel){ return { on(ev, fn){ for (const e of ev.split(" ")) { (listeners[e] = listeners[e] || []).push(fn); } } }; };
const passages = {
  Start: { text: "hello world", tags: ["tagme"] },
  Version: { text: '<<set Config.saves.version to "v0.8.5e">>', tags: [] },
};
const Story = {
  has(n){ return Object.prototype.hasOwnProperty.call(passages, n); },
  get(n){ return passages[n]; },
  getAllRegular(){ return passages; },
  getAllWidget(){ return [{ text: "widget text", tags: [] }]; },
};
class Person { constructor(id){ this.id = id; } compute(x){ return x * 2; } }
function setupPeopleGetName(x){ return String(x); }
const setup = { people: { get_name: setupPeopleGetName }, miscitems: { a: 0, keep: true }, arr: [0, 1, 2], Events: { db: [{id: "orig"}] } };
const stateVars = {};
const Save = { onLoad: { add(fn){ saveHandlers.push(fn); } } };
const consoleWarn = [];
const fakeConsole = Object.assign({}, console, { warn: (...a) => consoleWarn.push(a.join(" ")) });
const window = {
  modUtils: { getModListName(){ return ["ModI18N", "WhoIsHere"]; }, getModZip(n){ return n === "ModI18N" ? {fileName:"ModI18N-0.8.5e-chs-1.0.0.mod.zip", modInfo:{name:"ModI18N"}} : undefined; } },
  modSC2DataManager: { getModLoader(){ return { getModZip(n){ return window.modUtils.getModZip(n); } }; } },
  Config: { saves: { version: "v0.8.5e" } }, State: { variables: stateVars }, Story, setup, Person, Save, jQuery, document,
  __guard_v999: undefined,
};
window.window = window;
const ctx = vm.createContext(Object.assign({ window, console: fakeConsole, document, jQuery, Story, State: window.State, Config: window.Config, Save, setup, Person }, { window, console: fakeConsole }));
vm.runInContext(code, ctx);
vm.runInContext(code, ctx); // double-load must be idempotent
const hookNow = setup.people.get_name;
const resBob = hookNow("bob");
const resAlice = hookNow("alice");
const p = new Person(7);
const computed = p.compute(5);
const fnRes = p.hello("n", {a: 1, b: 2}, 3, 4);
const staticPI = Person.PI;
const made = Person.make(9);
const doubled = p.double(4);
// story var: immediate init on State.variables + storyinit + save.onLoad history/delta
saveHandlers.forEach(fn => fn({ state: { history: [{variables:{}}, {variables:{}}], delta: [{variables:{}}] } }));
const saveResult = JSON.stringify(saveHandlers.length);
(listeners[":storyinit"] || []).forEach(fn => fn());
// check factory idempotency: existing value must not be overwritten
stateVars.myvar = "KEEP";
(listeners[":storyinit"] || []).forEach(fn => fn());
console.log(JSON.stringify({
  resBob, resAlice, computed, fnRes, staticPI, made: made && made.id, doubled,
  misc: ctx.setup.miscitems, arr: ctx.setup.arr, events: ctx.setup.Events.db,
  stateVars,
  guard99999: window.__guard_99999,
  guardFn: window.__guard_fn,
  guardMod: window.__guard_mod,
  guardV999: window.__guard_v999,
  guardPassage: window.__guard_passage,
  guardTag: window.__guard_tag,
  guardModFn: window.__guard_mod_fn,
  guardPassageNotExist: window.__guard_passage_not_exist,
  saveHandlers: saveHandlers.length,
  warns: consoleWarn,
  protoClean: ({}).polluted === undefined && !("polluted" in {}),
}));
'''.replace("__CODE__", json.dumps(js))
        r = _run_node(harness)
        self.assertEqual(r.returncode, 0, r.stderr)
        data = json.loads(r.stdout.strip().splitlines()[-1])

        # hook chaining: before (mutates args) -> around -> original -> after override check
        # before adds "!" so _result is "bob!", after override never triggers; around appends "|around".
        self.assertEqual(data["resBob"], "bob!|around")
        self.assertEqual(data["resAlice"], "alice!|around")
        # default/destructured/rest params preserved through wrapper; after override (+1)
        self.assertEqual(data["fnRes"], "n:1:2:2:7")
        self.assertEqual(data["computed"], 11)  # 5*2 then after returns +1
        self.assertEqual(data["staticPI"], 3.14)
        self.assertEqual(data["made"], 9)
        self.assertEqual(data["doubled"], 8)  # `double: function (x) {...}` colon syntax
        # merge does not overwrite existing keys; recursively merges missing nested keys
        # insert_into_object overwrites existing keys (a -> 5, keep -> false)
        self.assertEqual(data["misc"]["a"], 5)
        self.assertEqual(data["misc"]["keep"], False)
        self.assertEqual(data["misc"]["b"], {"c": 2, "d": 3})
        self.assertEqual(data["misc"]["k"], 42)
        self.assertEqual(data["misc"]["raw1"], "x")
        self.assertEqual(data["misc"]["raw2"], 2)
        # arrays / events
        self.assertEqual(data["arr"], [0, 1, 2, 8, 9, 1, 2])
        self.assertEqual(data["events"], [{"id": "e1"}, {"id": "orig"}])
        # storyvar: $ stripped, immediate + save load init (idempotent), existing preserved at end
        self.assertEqual(data["saveHandlers"], 2)  # storyvar + add_variable each register
        self.assertEqual(data["stateVars"]["myvar"], "KEEP")
        self.assertEqual(data["stateVars"]["oldvar"], 7)
        # guards
        self.assertIsNone(data.get("guard99999"))  # key omitted => never set
        self.assertTrue(data["guardFn"])
        self.assertTrue(data["guardMod"])
        self.assertIsNone(data.get("guardV999"))
        self.assertTrue(data["guardPassage"])
        self.assertTrue(data["guardTag"])
        self.assertTrue(data["guardModFn"])
        self.assertIsNone(data.get("guardPassageNotExist"))
        self.assertTrue(data["protoClean"])
        # version_check warning fired for 99999? no: only version_check min 0.8.5e -> no warn
        self.assertEqual(data["warns"], [])


    def test_hook_full_contract_param_names_after_and_around_styles(self):
        if not NODE:
            self.skipTest("node not available")
        ops = [
            RuntimeOperation(
                "script",
                "hook",
                {
                    "target": "setup.calc",
                    "before": "window.__before = [a, b, rest.length, args.length].join(':');",
                    "after": "_result = _result + b;",
                    "mod": "m",
                    "param_bindings": [
                        {"name": "a", "index": 0, "rest": False},
                        {"name": "b", "index": 1, "rest": False},
                        {"name": "rest", "index": 3, "rest": True},
                    ],
                },
            ),
            RuntimeOperation(
                "script",
                "hook",
                {
                    "target": "setup.calc",
                    "around": "window.__around = [arguments.length, this && this.tag].join(':'); return orig.apply(this, arguments);",
                },
            ),
            RuntimeOperation("script", "hook", {"target": "setup.calc", "around": "return _result + 100;"}),
            RuntimeOperation("script", "hook", {"target": "setup.calc", "around": "_result = _result + 1000;"}),
            RuntimeOperation(
                "script",
                "hook",
                {
                    "target": "setup.mul",
                    "around": "return _original.call(this, x, y) + 1;",
                    "param_bindings": [
                        {"name": "x", "index": 0, "rest": False},
                        {"name": "y", "index": 1, "rest": False},
                    ],
                },
            ),
            RuntimeOperation(
                "script",
                "hook",
                {
                    "target": "setup.mul",
                    "around": "return setup_mul__orig(x, y) + 10;",
                    "param_bindings": [
                        {"name": "x", "index": 0, "rest": False},
                        {"name": "y", "index": 1, "rest": False},
                    ],
                },
            ),
            RuntimeOperation(
                "script",
                "hook",
                {
                    "target": "setup.mul",
                    "around": "return orig(x, y) + 100;",
                    "param_bindings": [
                        {"name": "x", "index": 0, "rest": False},
                        {"name": "y", "index": 1, "rest": False},
                    ],
                },
            ),
            RuntimeOperation(
                "script",
                "hook",
                {
                    "target": "setup.mul",
                    "around": "return _orig.apply(this, arguments) + 1000;",
                    "param_bindings": [
                        {"name": "x", "index": 0, "rest": False},
                        {"name": "y", "index": 1, "rest": False},
                    ],
                },
            ),
            RuntimeOperation("script", "hook", {"target": "setup.safe", "around": "throw new Error('boom');"}),
            RuntimeOperation(
                "script",
                "hook",
                {
                    "target": "setup.fallback",
                    "before": "window.__fbBefore = [a, b, rest.length].join(':');",
                    "after": "_result = _result + b;",
                },
            ),
            RuntimeOperation("script", "hook", {"target": "setup.fallback", "around": "return _result + 1;"}),
            RuntimeOperation(
                "script",
                "hook",
                {"target": "setup.arrow", "before": "window.__arrowX = x;", "after": "_result = _result + x;"},
            ),
        ]
        js = generate_script_runtime("hook_contract", ops)
        assert js is not None
        self.assertIn("var a = args[0], b = args[1], rest = args.slice(3);", js)
        self.assertIn("return _result;", js)
        self.assertIn("function kpParams", js)
        self.assertIn(AUTO_PARAM_HELPER.splitlines()[0], js)
        self.assertIn("origBound = __o", js)
        self.assertIn("orig.apply(this, arguments)", js)
        harness = r'''
const vm = require("vm");
const code = __CODE__;
const errors = [];
const fakeConsole = Object.assign({}, console, { error: (...a) => errors.push(a.join(" ")) });
const win = {
  Config: { saves: { version: "v0.8.5e" } },
  setup: {
    calc: function (a, b = 2, { x } = {}, ...rest) { return a + b + rest.length; },
    mul: function (x, y) { return x * y; },
    safe: function () { return 7; },
    fallback: function (a, b = 2, { x } = {}, ...rest) { return a + b + rest.length; },
    arrow: x => x * 3,
  },
};
win.window = win;
const ctx = vm.createContext({ window: win, setup: win.setup, console: fakeConsole, Config: win.Config });
vm.runInContext(code, ctx);
const calcRes = win.setup.calc.call({ tag: "T" }, 1, 3, { x: 9 }, 7, 8);
const mulRes = win.setup.mul(2, 3);
const safeRes = win.setup.safe();
const fbRes = win.setup.fallback(1, 3, { x: 9 }, 7, 8);
const arrowRes = win.setup.arrow(4);
console.log(JSON.stringify({
  calcRes, mulRes, safeRes, fbRes, arrowRes,
  before: win.__before, around: win.__around, fbBefore: win.__fbBefore, arrowX: win.__arrowX,
  errors: errors.length,
}));
'''.replace("__CODE__", json.dumps(js))
        r = _run_node(harness)
        self.assertEqual(r.returncode, 0, r.stderr)
        data = json.loads(r.stdout.strip().splitlines()[-1])
        # calc: 6 -> after +b(3)=9 -> around orig.apply=9 -> post +100=109 -> post assign +1000=1109
        self.assertEqual(data["calcRes"], 1109)
        self.assertEqual(data["before"], "1:3:2:5")
        self.assertEqual(data["around"], "5:T")
        # mul: 6 -> +1 (_original.call w/ bound params) -> +10 (sanitized alias) -> +100 (orig(x,y)) -> +1000 (_orig.apply)
        self.assertEqual(data["mulRes"], 1117)
        self.assertEqual(data["safeRes"], 7)
        self.assertGreaterEqual(data["errors"], 1)
        # fallback without param_bindings: 6 -> after +b(3)=9 -> around +1=10
        self.assertEqual(data["fbRes"], 10)
        self.assertEqual(data["fbBefore"], "1:3:2")
        self.assertEqual(data["arrowRes"], 16)
        self.assertEqual(data["arrowX"], 4)

    def test_if_mod_loaded_filename_normalization_and_metadata(self):
        if not NODE:
            self.skipTest("node not available")
        cases = [
            ("__a", "if_mod_loaded", "WhoIsHere-1.0.0.mod.zip"),
            ("__b", "if_mod_not_loaded", "WhoIsHere-1.0.0.mod.zip"),
            ("__c", "if_mod_loaded", "ModI18N-0.8.5e-chs-1.0.0.mod.zip"),
            ("__d", "if_mod_loaded", "WIH-Alias"),
            ("__e", "if_mod_loaded", "Who Is Here"),
            ("__f", "if_mod_loaded", "谁在这里"),
            ("__g", "if_mod_not_loaded", "NotLoaded-1.0.0.mod.zip"),
            ("__h", "if_mod_loaded", "WhoIsHere/WhoIsHere-1.0.0.mod.zip"),
        ]
        ops = [
            RuntimeOperation(
                "script", "guarded_js", {"code": f"window.{flag} = true;"}, [GuardClause(kind, value)]
            )
            for flag, kind, value in cases
        ]
        js = generate_script_runtime("mod_guard", ops)
        assert js is not None
        harness = r'''
const vm = require("vm");
const code = __CODE__;
const modInfo = {
  WhoIsHere: { name: "WhoIsHere", alias: ["WIH-Alias"], nickName: { en: "Who Is Here", cn: "谁在这里" } },
  ModI18N: { name: "ModI18N" },
};
const win = {
  Config: { saves: { version: "v0.8.5e" } },
  modUtils: {
    getModListName: () => ["WhoIsHere", "ModI18N"],
    getMod: (n) => modInfo[n] || null,
    getModZip: () => null,
  },
};
win.window = win;
const ctx = vm.createContext({ window: win, console, Config: win.Config });
vm.runInContext(code, ctx);
console.log(JSON.stringify({
  a: win.__a, b: win.__b, c: win.__c, d: win.__d, e: win.__e, f: win.__f, g: win.__g, h: win.__h,
}));
'''.replace("__CODE__", json.dumps(js))
        r = _run_node(harness)
        self.assertEqual(r.returncode, 0, r.stderr)
        data = json.loads(r.stdout.strip().splitlines()[-1])
        self.assertTrue(data["a"], "WhoIsHere-1.0.0.mod.zip must match loaded name 'WhoIsHere'")
        self.assertIsNone(data.get("b"), "if_mod_not_loaded must not run")
        self.assertTrue(data["c"])
        self.assertTrue(data["d"], "alias match")
        self.assertTrue(data["e"], "nickName.en match")
        self.assertTrue(data["f"], "nickName.cn exact match")
        self.assertTrue(data["g"])
        self.assertTrue(data["h"])

    def test_as_function_expr_colon_syntax(self):
        self.assertEqual(
            _as_function_expr("foo: function (x) { return x; }"), "function (x) { return x; }"
        )
        self.assertEqual(
            _as_function_expr("foo: async function (x) { return x; }"),
            "async function (x) { return x; }",
        )
        self.assertEqual(_as_function_expr("foo: (x) => x + 1"), "(x) => x + 1")
        self.assertEqual(_as_function_expr("foo: async (x) => x + 1"), "async (x) => x + 1")
        self.assertEqual(_as_function_expr("\"foo\": function (x) { return x; }"), "function (x) { return x; }")


    def test_version_check_warns_when_below(self):
        if not NODE:
            self.skipTest("node not available")
        ops = [RuntimeOperation("script", "version_check", {"min_version": "99999.0.0"})]
        js = generate_script_runtime("my_mod", ops)
        assert js is not None
        harness = r'''
const vm = require("vm");
const code = __CODE__;
const warns = [];
const fakeConsole = Object.assign({}, console, { warn: (...a) => warns.push(a.join(" ")) });
const window = { Config: { saves: { version: "v0.8.5e" } } };
window.window = window;
const ctx = vm.createContext({ window, console: fakeConsole, Config: window.Config });
vm.runInContext(code, ctx);
console.log(JSON.stringify(warns));
'''.replace("__CODE__", json.dumps(js))
        r = _run_node(harness)
        self.assertEqual(r.returncode, 0, r.stderr)
        warns = json.loads(r.stdout.strip().splitlines()[-1])
        self.assertTrue(any("99999.0.0" in w for w in warns), warns)


# ===========================================================================
# Route D: helper unit tests (sanitization + hunk math)
# ===========================================================================


class RouteDSanitizeTests(unittest.TestCase):
    def test_bom_and_crlf_normalization(self):
        cleaned, n = sanitize_text_privacy("\ufeffa\r\nb\rc\n")
        self.assertEqual(cleaned, "a\nb\nc\n")
        self.assertEqual(n, 1)

    def test_scrub_linux_macos_windows_paths_but_not_urls(self):
        text = (
            "log: /home/alice/Games/CoT/file.html /tmp/kp2ml_x/y /var/log/app.log "
            "/Users/bob/Library/Application Support/x C:\\Users\\bob\\file.txt "
            "file:///home/carol/private/z "
            "url https://example.com/home/page stays"
        )
        cleaned, n = sanitize_text_privacy(text)
        self.assertGreaterEqual(n, 5)
        self.assertNotIn("/home/alice", cleaned)
        self.assertNotIn("/tmp/kp2ml_x", cleaned)
        self.assertNotIn("/var/log/app.log", cleaned)
        self.assertNotIn("/Users/bob", cleaned)
        self.assertNotIn("C:\\Users\\bob", cleaned)
        self.assertNotIn("/home/carol", cleaned)
        self.assertIn("https://example.com/home/page", cleaned)
        self.assertIn("<PATH>", cleaned)

    def test_extra_paths_scrubbed(self):
        cleaned, n = sanitize_text_privacy("x /very/unique/abs/path y", extra_paths=["/very/unique/abs/path"])
        self.assertEqual(cleaned, "x <PATH> y")
        self.assertEqual(n, 1)

    def test_plain_text_untouched(self):
        cleaned, n = sanitize_text_privacy("hello world\nline2")
        self.assertEqual(cleaned, "hello world\nline2")
        self.assertEqual(n, 0)


class RouteDHunkTests(unittest.TestCase):
    def test_no_change_returns_none(self):
        self.assertIsNone(_compute_unique_hunk("abc", "abc"))

    def test_unique_hunk_replacement(self):
        a = "prefix foo suffix"
        b = "prefix bar suffix"
        h = _compute_unique_hunk(a, b)
        assert h is not None
        self.assertEqual(a.count(h["from"]), 1)
        self.assertEqual(a.replace(h["from"], h["to"], 1), b)

    def test_unique_hunk_expands_with_context(self):
        a = "aaaaXaaaa"
        b = "aaaaYaaaa"
        h = _compute_unique_hunk(a, b)
        assert h is not None
        self.assertEqual(a.count(h["from"]), 1)
        self.assertEqual(a.replace(h["from"], h["to"], 1), b)

    def test_pure_insertion_at_start_still_unique(self):
        a = "abc"
        b = "XYZabc"
        h = _compute_unique_hunk(a, b)
        assert h is not None
        self.assertTrue(h["from"])
        self.assertEqual(a.count(h["from"]), 1)
        self.assertEqual(a.replace(h["from"], h["to"], 1), b)

    def test_pure_append_tail(self):
        a = "line1\nline2\n"
        b = a + "new tail\n"
        h = _compute_unique_hunk(a, b)
        assert h is not None
        self.assertEqual(a.count(h["from"]), 1)
        self.assertEqual(a.replace(h["from"], h["to"], 1), b)

    def test_min_context_window_24_to_80_chars(self):
        a = "line one has OLD word here\nline two has more text to pad it out nicely"
        b = a.replace("OLD", "NEW")
        h = _minimal_unique_hunk(a, b)
        assert h is not None
        self.assertGreaterEqual(len(h["from"]), 24, h)
        self.assertLessEqual(len(h["from"]), 80, h)
        self.assertEqual(a.count(h["from"]), 1)
        self.assertEqual(a.replace(h["from"], h["to"], 1), b)
        self.assertIs(_compute_unique_hunk, _minimal_unique_hunk)

    def test_min_context_no_fragile_short_hunk(self):
        a = "0123456789abcdefghijklmnopqrstuvwxyz line with unique token TAIL_XYZ end of line"
        b = a.replace("TAIL_XYZ", "NEW_XYZ")
        h = _minimal_unique_hunk(a, b)
        assert h is not None
        self.assertGreaterEqual(len(h["from"]), 24)
        self.assertEqual(a.replace(h["from"], h["to"], 1), b)


# ===========================================================================
# Synthetic baseline + fake KittyPatcher harness for Route D gate tests
# ===========================================================================

SYNTH_STORY_START = "<tw-storydata"
SYNTH_SUGARCUBE = '<script id="script-sugarcube">'


def _synthetic_baseline_html() -> str:
    return (
        "<!DOCTYPE html><html><head><meta charset=\"utf-8\"><title>Synth</title></head><body>\n"
        "<tw-storydata name=\"Synth\" startnode=\"1\" creator=\"Tweego\" creator-version=\"2.1.1+81d1d71\" "
        "ifid=\"11111111-1111-1111-1111-111111111111\" zoom=\"1\" format=\"SugarCube\" format-version=\"2.36.1\" "
        "options=\"\" hidden=\"\">"
        '<style role="stylesheet" id="twine-user-stylesheet" type="text/twine-css">'
        '/* twine-user-stylesheet #1: "reset.css" */\nbody { margin: 0; }\n'
        '/* twine-user-stylesheet #11: "style.css" */\n/* end style */\n'
        "</style>"
        '<script role="script" id="twine-user-script" type="text/twine-javascript">'
        '/* twine-user-script #1: "core.js" */\nsetup.Core = {};\n'
        '/* twine-user-script #75: "worldgen.js" */\nsetup.Worldgen = {};\n'
        "</script>"
        '<tw-passagedata pid="1" name="Start" tags="nobr" position="100,100" size="100,100">'
        "Hello &lt;&lt;set $x to 1&gt;&gt;</tw-passagedata>"
        '<tw-passagedata pid="2" name="Other" tags="tagme" position="100,100" size="100,100">'
        "Other body &lt;&lt;set $y to 2&gt;&gt;</tw-passagedata>"
        "</tw-storydata>\n"
        '<script id="script-sugarcube">engine core && nothing else</script></body></html>\n'
    )


def _build_synth_index(html_path: Path, baseline_lf: str) -> CanonicalIndex:
    passages, porder = _parse_passages(baseline_lf)
    jsm, jorder = _parse_modules(baseline_lf, "js")
    cssm, corder = _parse_modules(baseline_lf, "css")
    return CanonicalIndex(
        html_path=str(html_path),
        html_size=len(baseline_lf.encode("utf-8")),
        story_start=baseline_lf.find(SYNTH_STORY_START),
        story_end=baseline_lf.find("</tw-storydata>"),
        sugarcube_start=baseline_lf.find(SYNTH_SUGARCUBE),
        sugarcube_end=len(baseline_lf),
        user_script_start=0,
        user_script_end=0,
        user_style_start=0,
        user_style_end=0,
        story_attrs={},
        game_version="v0.8.5e",
        game_version_semver="0.8.5-e",
        js_modules={k: CanonicalModule(v["id"], k, v["content"], 0, 0, "js") for k, v in jsm.items()},
        js_order=jorder,
        css_modules={k: CanonicalModule(v["id"], k, v["content"], 0, 0, "css") for k, v in cssm.items()},
        css_order=corder,
        passages={
            k: CanonicalPassage(v["pid"], k, v["tags"], v["position"], v["size"], v["raw"], v["content"], 0, 0, "")
            for k, v in passages.items()
        },
        passage_order=porder,
    )


def _make_fake_zip(zip_path: Path) -> Path:
    with zipfile.ZipFile(zip_path, "w") as zf:
        for member in (ROUTE_D_BINARY_MEMBER, *ROUTE_D_LIB_MEMBERS):
            zf.writestr(member, b"#!/bin/sh\nexit 0\n")
    return zip_path


class _FakePatcher:
    """Simulates the C# KittyPatcher subprocess for unit tests."""

    def __init__(
        self,
        transform=None,
        *,
        stdout="Completed in 0.10s\nReplacements made: 1  Failed: 0\n  1 mods OK, 0 failed, 0 warned\n",
        stderr="",
        fails_log="",
        write_patched=True,
        write_fails=True,
        returncode=0,
        crlf=True,
        bom=True,
        exit_raise_timeout=False,
    ):
        self.transform = transform
        self.stdout = stdout
        self.stderr = stderr
        self.fails_log = fails_log
        self.write_patched = write_patched
        self.write_fails = write_fails
        self.returncode = returncode
        self.crlf = crlf
        self.bom = bom
        self.exit_raise_timeout = exit_raise_timeout
        self.calls = []
        self.mod_text = ""
        self.baseline_text = ""
        self.tmpdir_used = None

    def run(self, cmd, **kwargs):
        self.calls.append((list(cmd), kwargs))
        if self.exit_raise_timeout:
            raise subprocess.TimeoutExpired(cmd, kwargs.get("timeout", 1))
        html = Path(cmd[1])
        self.tmpdir_used = html.parent
        mods = list((html.parent / "mods").glob("*.mod"))
        self.mod_text = "\n".join(p.read_text(encoding="utf-8") for p in mods)
        self.baseline_text = html.read_text(encoding="utf-8")
        patched = self.transform(self.baseline_text) if self.transform else self.baseline_text
        if self.write_patched:
            data = patched.encode("utf-8")
            if self.crlf:
                data = data.replace(b"\n", b"\r\n")
            if self.bom:
                data = b"\xef\xbb\xbf" + data
            (html.parent / (html.stem + ".patched.html")).write_bytes(data)
        if self.write_fails:
            logp = html.parent / "mods" / "logs" / "FailsPatchLog.txt"
            logp.parent.mkdir(parents=True, exist_ok=True)
            logp.write_bytes(b"\xef\xbb\xbf" + self.fails_log.encode("utf-8"))
        return subprocess.CompletedProcess(cmd, self.returncode, self.stdout, self.stderr)


class RouteDFakeRunTests(unittest.TestCase):
    def _run_fake(self, fake: _FakePatcher, directives, *, html_text: str | None = None):
        td = tempfile.TemporaryDirectory(prefix="kp2ml_test_route_d_")
        try:
            root = Path(td.name)
            html_path = root / "CourseOfTemptation.html"
            baseline = html_text if html_text is not None else _synthetic_baseline_html()
            html_path.write_text(baseline, encoding="utf-8")
            index = _build_synth_index(html_path, baseline)
            zpath = _make_fake_zip(root / "fake_eco.zip")
            with mock.patch.object(route_d.subprocess, "run", side_effect=fake.run):
                result = run_route_d_diff(directives, index, ecosystem_zip=zpath, timeout_sec=17)
            self.tmpdir_used = fake.tmpdir_used
            return result, index, baseline, root
        finally:
            self._td = td
            td.cleanup()

    def _whitelisted_replace(self, **kw):
        d = Directive(
            kind=kw.get("kind", "replace_in_passage"),
            mod_file=kw.get("mod_file", "Test.mod"),
            line_no=kw.get("line_no", 1),
            target=kw.get("target", "Start"),
            secondary_target=kw.get("secondary_target", ""),
            find=kw.get("find", "<<set $x to 1>>"),
            replace=kw.get("replace", "<<set $x to 1>>\nKP_MARKER"),
        )
        return ClassifiedDirective(
            directive=d,
            tier=Tier.T1,
            strategy=RouteStrategy.ROUTE_D,
            route_d_eligible=kw.get("eligible", True),
            blacklist_reasons=list(kw.get("reasons", [])),
        )

    @staticmethod
    def _tail_and_patch_transform(html: str) -> str:
        # Append JS + CSS tails (with a host path to test privacy scrub).
        html = html.replace(
            "</script><tw-passagedata",
            "\nwindow.__added_js = 1;\n// /home/alice/secret/path\n</script><tw-passagedata",
            1,
        )
        html = html.replace(
            "/* end style */\n</style>",
            "/* end style */\n.kp-tail { color: red; }\n</style>",
            1,
        )
        # Modify Start passage and add a new passage.
        html = html.replace(
            "Hello &lt;&lt;set $x to 1&gt;&gt;</tw-passagedata>",
            "Hello &lt;&lt;set $x to 1&gt;&gt; CHANGED</tw-passagedata>",
            1,
        )
        html = html.replace(
            "</tw-storydata>",
            '<tw-passagedata pid="9" name="KpAdded" tags="nobr" position="100,100" size="100,100">'
            "New &lt;&lt;set $y to 2&gt;&gt; body</tw-passagedata></tw-storydata>",
            1,
        )
        return html

    def test_clean_run_tail_stripping_diffs_and_audit(self):
        fake = _FakePatcher(self._tail_and_patch_transform)
        directives = [self._whitelisted_replace()]
        before_tmp = set(Path(tempfile.gettempdir()).glob("kp2ml_route_d_*"))
        result, index, baseline, _ = self._run_fake(fake, directives)
        after_tmp = set(Path(tempfile.gettempdir()).glob("kp2ml_route_d_*"))
        self.assertEqual(before_tmp, after_tmp, "Route D temp dir must be cleaned up")
        self.assertTrue(result.success, result.errors)
        self.assertEqual(result.errors, [])
        # 5 sanitization rules
        args, kwargs = fake.calls[0]
        self.assertIs(kwargs.get("stdin"), subprocess.DEVNULL)
        self.assertEqual(kwargs.get("timeout"), 17)
        self.assertTrue(result.audit["pre_storydata_unchanged"])
        self.assertTrue(result.audit["post_sugarcube_unchanged"])
        self.assertTrue(result.audit["bom_stripped"])
        self.assertTrue(result.audit["fails_log_clean"])
        self.assertGreaterEqual(result.audit["paths_scrubbed"], 1)
        self.assertEqual(result.audit["whitelisted_count"], 1)
        # Tails stripped from worldgen.js/style.css instead of patching them
        self.assertEqual(result.js_patches, [])
        self.assertEqual(result.css_patches, [])
        self.assertEqual(len(result.extracted_js_tails), 1)
        self.assertEqual(len(result.extracted_css_tails), 1)
        self.assertIn("window.__added_js = 1;", result.extracted_js_tails[0])
        self.assertIn("<PATH>", result.extracted_js_tails[0])
        self.assertNotIn("/home/alice", result.extracted_js_tails[0])
        self.assertIn(".kp-tail { color: red; }", result.extracted_css_tails[0])
        # Passage diff hunk exact + unique; applying reproduces patched passage
        self.assertEqual(len(result.twee_patches), 1)
        tp = result.twee_patches[0]
        self.assertEqual(tp["name"], "Start")
        self.assertEqual(tp["passageName"], "Start")
        base_start = html_baseline_passage = _parse_passages(baseline)[0]["Start"]["content"]
        self.assertEqual(base_start, "Hello <<set $x to 1>>")
        self.assertEqual(base_start.count(tp["from"]), 1)
        self.assertEqual(base_start.replace(tp["from"], tp["to"], 1), "Hello <<set $x to 1>> CHANGED")
        # Added passage (exact-once unescaped)
        self.assertEqual(len(result.added_passages), 1)
        ap = result.added_passages[0]
        self.assertEqual(ap["name"], "KpAdded")
        self.assertEqual(ap["tags"], ["nobr"])
        self.assertEqual(ap["content"], "New <<set $y to 2>> body")

    def test_fails_log_nonempty_fails_even_with_exit0(self):
        fake = _FakePatcher(
            self._tail_and_patch_transform,
            stdout="Completed in 0.1s\nReplacements made: 0  Failed: 0\n",
            fails_log="RIP [Start]: anchor not found.\n",
        )
        result, *_ = self._run_fake(fake, [self._whitelisted_replace()])
        self.assertFalse(result.success)
        self.assertTrue(any("FailsPatchLog" in e for e in result.errors), result.errors)
        self.assertFalse(result.audit["fails_log_clean"])

    def test_negative_failed_stdout_rejected(self):
        fake = _FakePatcher(
            self._tail_and_patch_transform,
            stdout="Completed in 0.1s\nReplacements made: 1  Failed: -1\n  2 mods OK, 0 failed, 0 warned\n",
            fails_log="",
        )
        result, *_ = self._run_fake(fake, [self._whitelisted_replace()])
        self.assertFalse(result.success)
        self.assertTrue(any("non-zero Failed" in e or "negative" in e for e in result.errors), result.errors)
        self.assertEqual(result.audit["stdout_failed"], [-1])
        self.assertFalse(result.audit["fails_log_clean"])

    def test_positive_failed_stdout_rejected(self):
        fake = _FakePatcher(
            self._tail_and_patch_transform,
            stdout="Replacements made: 1  Failed: 2\n  1 directive(s) failed -- see FailsPatchLog.txt\n",
        )
        result, *_ = self._run_fake(fake, [self._whitelisted_replace()])
        self.assertFalse(result.success)
        self.assertTrue(any("non-zero Failed" in e for e in result.errors), result.errors)
        self.assertEqual(result.audit["stdout_failed"], [2])

    def test_missing_patched_html_fails(self):
        fake = _FakePatcher(self._tail_and_patch_transform, write_patched=False)
        result, *_ = self._run_fake(fake, [self._whitelisted_replace()])
        self.assertFalse(result.success)
        self.assertTrue(any("did not produce" in e for e in result.errors), result.errors)

    def test_byte_range_prefix_audit_failure(self):
        fake = _FakePatcher(lambda h: h.replace("<!DOCTYPE html>", "<!DOCTYPE  html>", 1))
        result, *_ = self._run_fake(fake, [self._whitelisted_replace()])
        self.assertFalse(result.success)
        self.assertTrue(any("Byte-range audit failed" in e for e in result.errors), result.errors)
        self.assertFalse(result.audit["pre_storydata_unchanged"])
        self.assertTrue(result.audit["post_sugarcube_unchanged"])

    def test_byte_range_suffix_audit_failure(self):
        fake = _FakePatcher(lambda h: h.replace("engine core && nothing else", "engine core CHANGED", 1))
        result, *_ = self._run_fake(fake, [self._whitelisted_replace()])
        self.assertFalse(result.success)
        self.assertTrue(any("Byte-range audit failed" in e for e in result.errors), result.errors)
        self.assertFalse(result.audit["post_sugarcube_unchanged"])
        self.assertTrue(result.audit["pre_storydata_unchanged"])

    def test_blacklist_and_not_eligible_gate_never_invokes_patcher(self):
        fake = _FakePatcher(self._tail_and_patch_transform)
        directives = [
            self._whitelisted_replace(reasons=[BlacklistReason.BL1_REPLACE_IN_ALL_PASSAGES]),
            self._whitelisted_replace(eligible=False),
            self._whitelisted_replace(line_no=3),
        ]
        # Only the third item is eligible -> it IS sent; verify blacklisted text absent.
        directives[0].directive.find = "BLACKLISTED_DIRECTIVE_ANCHOR_SHOULD_NOT_APPEAR"
        directives[0].directive.replace = "BLACKLISTED_REPLACEMENT"
        result, *_ = self._run_fake(fake, directives[:2])
        self.assertFalse(result.success)
        self.assertEqual(result.skipped_reason, "No Route D whitelisted directives")
        self.assertEqual(len(fake.calls), 0, "patcher must not run without eligible directives")
        self.assertEqual(result.audit["whitelisted_count"], 0)
        self.assertEqual(result.audit["rejected_blacklist_count"], 1)

        # With one eligible item present: blacklisted directive is not fed to C#.
        result2, *_ = self._run_fake(fake, directives)
        self.assertTrue(result2.success, result2.errors)
        self.assertEqual(len(fake.calls), 1)
        self.assertNotIn("BLACKLISTED_DIRECTIVE_ANCHOR_SHOULD_NOT_APPEAR", fake.mod_text)
        self.assertNotIn("BLACKLISTED_REPLACEMENT", fake.mod_text)
        self.assertEqual(result2.audit["whitelisted_count"], 1)
        self.assertEqual(result2.audit["rejected_blacklist_count"], 1)

    def test_dynamic_guard_and_unsupported_are_rejected_before_csharp(self):
        fake = _FakePatcher(self._tail_and_patch_transform)
        dyn = self._whitelisted_replace()
        dyn.directive.guards = [GuardClause("if_version_at_least", "0.8.5e")]
        dyn2 = self._whitelisted_replace(kind="replace_in_all_passages", target="tagme")
        dyn2.directive.guards = [GuardClause("if_mod_loaded", "ModI18N")]
        result, *_ = self._run_fake(fake, [dyn, dyn2])
        self.assertFalse(result.success)
        self.assertEqual(result.skipped_reason, "No Route D whitelisted directives")
        self.assertEqual(len(fake.calls), 0)
        self.assertEqual(result.audit["rejected_dynamic_or_unsupported_count"], 2)

    def test_single_mod_enforcement_rejects_multi_mod_inputs(self):
        fake = _FakePatcher(self._tail_and_patch_transform)
        d1 = self._whitelisted_replace(mod_file="A.mod")
        d2 = self._whitelisted_replace(mod_file="B.mod", line_no=2)
        result, *_ = self._run_fake(fake, [d1, d2])
        self.assertFalse(result.success)
        self.assertEqual(
            result.skipped_reason,
            "Route D strictly allows single-mod inputs only (SSOT 5.4)",
        )
        self.assertEqual(len(fake.calls), 0, "multi-mod input must not reach C#")
        self.assertEqual(result.audit["distinct_mod_files"], ["A.mod", "B.mod"])

    def test_single_mod_enforcement_ignores_empty_mod_file(self):
        fake = _FakePatcher(self._tail_and_patch_transform)
        d1 = self._whitelisted_replace(mod_file="")
        d2 = self._whitelisted_replace(mod_file="Same.mod", line_no=2)
        result, *_ = self._run_fake(fake, [d1, d2])
        self.assertTrue(result.success, result.errors)
        self.assertEqual(result.audit["distinct_mod_files"], ["Same.mod"])
        self.assertEqual(len(fake.calls), 1)

    def test_strategy_gate_only_route_d_is_delegated(self):
        fake = _FakePatcher(self._tail_and_patch_transform)
        d_static = self._whitelisted_replace(line_no=1)
        d_static.strategy = RouteStrategy.STATIC
        d_static.directive.find = "STATIC_GATE_ANCHOR_SHOULD_NOT_APPEAR"
        d_static.directive.replace = "STATIC_GATE_REPLACEMENT"
        d_bridge = self._whitelisted_replace(line_no=2)
        d_bridge.strategy = RouteStrategy.RUNTIME_BRIDGE
        d_bridge.directive.find = "BRIDGE_GATE_ANCHOR_SHOULD_NOT_APPEAR"
        d_bridge.directive.replace = "BRIDGE_GATE_REPLACEMENT"
        d_route = self._whitelisted_replace(line_no=3)
        result, *_ = self._run_fake(fake, [d_static, d_bridge, d_route])
        self.assertTrue(result.success, result.errors)
        self.assertEqual(result.audit["whitelisted_count"], 1)
        self.assertEqual(len(fake.calls), 1)
        self.assertIn("<<set $x to 1>>", fake.mod_text)
        self.assertNotIn("STATIC_GATE_ANCHOR_SHOULD_NOT_APPEAR", fake.mod_text)
        self.assertNotIn("BRIDGE_GATE_ANCHOR_SHOULD_NOT_APPEAR", fake.mod_text)

    def test_quote_aware_passage_attribute_regex(self):
        html = (
            '<tw-passagedata pid="1" name="A>B" tags="x y" position="10,20" size="100,100">'
            "Body &lt;&lt;set $a to 1&gt;&gt;</tw-passagedata>"
            "<tw-passagedata pid='2' name='Single' tags='z' position='1,2' size='3,4'>"
            "Other</tw-passagedata>"
        )
        passages, order = _parse_passages(html)
        self.assertEqual(order, ["A>B", "Single"])
        self.assertEqual(passages["A>B"]["tags"], ["x", "y"])
        self.assertEqual(passages["A>B"]["content"], "Body <<set $a to 1>>")
        self.assertEqual(passages["Single"]["content"], "Other")

    def test_clone_passage_normalized_to_csharp_syntax(self):
        fake = _FakePatcher(lambda h: h)
        d = Directive(kind="clone_passage", mod_file="C.mod", line_no=2, target="Start", secondary_target="ClonedPassage")
        cd = ClassifiedDirective(directive=d, tier=Tier.T1, strategy=RouteStrategy.ROUTE_D, route_d_eligible=True)
        result, *_ = self._run_fake(fake, [cd])
        self.assertTrue(result.success, result.errors)
        self.assertIn("Clone Passage [Start]: ClonedPassage", fake.mod_text)
        self.assertNotIn("As [", fake.mod_text)

    def test_add_passage_block_generated(self):
        fake = _FakePatcher(lambda h: h)
        d = Directive(
            kind="add_passage",
            mod_file="A.mod",
            line_no=4,
            target="MyNewPassage",
            passage_meta={"name": "MyNewPassage", "tags": ["nobr"], "position": "10,20", "size": "100,100", "content": "Body <<set $z to 3>>"},
        )
        cd = ClassifiedDirective(directive=d, tier=Tier.T1, strategy=RouteStrategy.ROUTE_D, route_d_eligible=True)
        result, *_ = self._run_fake(fake, [cd])
        self.assertTrue(result.success, result.errors)
        self.assertIn('name="MyNewPassage"', fake.mod_text)
        self.assertIn('tags="nobr"', fake.mod_text)
        self.assertIn("Body <<set $z to 3>>", fake.mod_text)
        self.assertIn("Add Passage:", fake.mod_text)

    def test_unavailable_ecosystem_zip(self):
        fake = _FakePatcher(lambda h: h)
        td = tempfile.TemporaryDirectory(prefix="kp2ml_test_avail_")
        try:
            root = Path(td.name)
            html_path = root / "CourseOfTemptation.html"
            baseline = _synthetic_baseline_html()
            html_path.write_text(baseline, encoding="utf-8")
            index = _build_synth_index(html_path, baseline)
            res = run_route_d_diff(
                [self._whitelisted_replace()], index, ecosystem_zip=root / "missing.zip", timeout_sec=5
            )
            self.assertFalse(res.success)
            self.assertIn("unavailable", res.skipped_reason.lower())
            self.assertEqual(len(fake.calls), 0)
        finally:
            td.cleanup()

    def test_is_route_d_available_checks(self):
        td = tempfile.TemporaryDirectory(prefix="kp2ml_test_avail2_")
        try:
            root = Path(td.name)
            self.assertFalse(is_route_d_available(root / "nope.zip"))
            bad = root / "bad.zip"
            bad.write_bytes(b"not a zip")
            self.assertFalse(is_route_d_available(bad))
            incomplete = root / "incomplete.zip"
            with zipfile.ZipFile(incomplete, "w") as zf:
                zf.writestr(ROUTE_D_BINARY_MEMBER, b"x")
            self.assertFalse(is_route_d_available(incomplete))
            good = _make_fake_zip(root / "good.zip")
            self.assertTrue(is_route_d_available(good))
        finally:
            td.cleanup()

    def test_timeout_returns_failure(self):
        fake = _FakePatcher(self._tail_and_patch_transform, exit_raise_timeout=True)
        fake.run = lambda cmd, **kw: (_ for _ in ()).throw(subprocess.TimeoutExpired(cmd, kw.get("timeout", 1)))
        result, *_ = self._run_fake(fake, [self._whitelisted_replace()])
        self.assertFalse(result.success)
        self.assertTrue(any("timed out" in e.lower() for e in result.errors), result.errors)


# ===========================================================================
# LIVE Route D integration test against the real CoT ModLoader HTML + zip
# ===========================================================================


class RouteDLiveIntegrationTests(unittest.TestCase):
    """Real C# KittyPatcher execution against the 31 MB baseline HTML."""

    @classmethod
    def setUpClass(cls):
        cls.baseline_path = Path(DEFAULT_COT_HTML)
        cls.ecosystem_zip = Path(DEFAULT_ECOSYSTEM_LINUX_ZIP)
        if not cls.baseline_path.is_file() or not cls.ecosystem_zip.is_file():
            raise unittest.SkipTest("Real CoT ModLoader HTML or KittyEcosystem Linux zip not present")
        if not is_route_d_available(cls.ecosystem_zip):
            raise unittest.SkipTest("KittyEcosystem Linux Patcher binary not available")

        raw = cls.baseline_path.read_bytes().decode("utf-8", errors="replace").lstrip("\ufeff")
        cls.baseline_lf = raw.replace("\r\n", "\n").replace("\r", "\n")
        cls.story_start = cls.baseline_lf.find("<tw-storydata")
        cls.sugarcube_start = cls.baseline_lf.find('<script id="script-sugarcube"')
        cls.passages, porder = _parse_passages(cls.baseline_lf)
        jsm, jorder = _parse_modules(cls.baseline_lf, "js")
        cssm, corder = _parse_modules(cls.baseline_lf, "css")
        cls.index = CanonicalIndex(
            html_path=str(cls.baseline_path),
            html_size=len(cls.baseline_lf.encode("utf-8")),
            story_start=cls.story_start,
            story_end=cls.baseline_lf.find("</tw-storydata>"),
            sugarcube_start=cls.sugarcube_start,
            sugarcube_end=len(cls.baseline_lf),
            user_script_start=0,
            user_script_end=0,
            user_style_start=0,
            user_style_end=0,
            story_attrs={},
            game_version="v0.8.5e",
            game_version_semver="0.8.5-e",
            js_modules={k: CanonicalModule(v["id"], k, v["content"], 0, 0, "js") for k, v in jsm.items()},
            js_order=jorder,
            css_modules={k: CanonicalModule(v["id"], k, v["content"], 0, 0, "css") for k, v in cssm.items()},
            css_order=corder,
            passages={
                k: CanonicalPassage(v["pid"], k, v["tags"], v["position"], v["size"], v["raw"], v["content"], 0, 0, "")
                for k, v in cls.passages.items()
            },
            passage_order=porder,
        )

    def test_live_route_d_replace_clone_add_passage(self):
        marker = "KP2ML_LIVE_MARKER_85E"
        directives = [
            ClassifiedDirective(
                directive=Directive(
                    kind="replace_in_passage",
                    mod_file="Live.mod",
                    line_no=1,
                    target="Aftercare",
                    find="<<set $aftercare.rounds++>>",
                    replace="<<set $aftercare.rounds++>>\n" + marker,
                ),
                tier=Tier.T1,
                strategy=RouteStrategy.ROUTE_D,
                route_d_eligible=True,
            ),
            ClassifiedDirective(
                directive=Directive(
                    kind="clone_passage",
                    mod_file="Live.mod",
                    line_no=10,
                    target="Start",
                    secondary_target="Kp2mlLiveCloneMod3",
                ),
                tier=Tier.T1,
                strategy=RouteStrategy.ROUTE_D,
                route_d_eligible=True,
            ),
            ClassifiedDirective(
                directive=Directive(
                    kind="add_passage",
                    mod_file="Live.mod",
                    line_no=20,
                    target="Kp2mlLiveAddMod3",
                    passage_meta={
                        "name": "Kp2mlLiveAddMod3",
                        "tags": ["nobr"],
                        "position": "100,100",
                        "size": "100,100",
                        "content": "Live body <b>bold</b> &amp; friends",
                    },
                ),
                tier=Tier.T1,
                strategy=RouteStrategy.ROUTE_D,
                route_d_eligible=True,
            ),
            # Blacklisted: must never reach C#.
            ClassifiedDirective(
                directive=Directive(
                    kind="replace_in_all_passages",
                    mod_file="Live.mod",
                    line_no=30,
                    target="nobr",
                    find="Aftercare",
                    replace="BLACKLISTED_SHADOW_MARKER",
                ),
                tier=Tier.T3,
                strategy=RouteStrategy.REJECTED,
                route_d_eligible=True,
                blacklist_reasons=[BlacklistReason.BL1_REPLACE_IN_ALL_PASSAGES],
            ),
        ]

        temps_before = set(Path(tempfile.gettempdir()).glob("kp2ml_route_d_*"))
        result = run_route_d_diff(directives, self.index, timeout_sec=120)
        temps_after = set(Path(tempfile.gettempdir()).glob("kp2ml_route_d_*"))
        self.assertEqual(temps_before, temps_after, "temporary extraction dir must be cleaned up")

        self.assertTrue(result.success, result.errors)
        self.assertEqual(result.errors, [])

        # 5 sanitization rules audit
        audit = result.audit
        self.assertTrue(audit["pre_storydata_unchanged"])
        self.assertTrue(audit["post_sugarcube_unchanged"])
        self.assertTrue(audit["bom_stripped"])
        self.assertTrue(audit["fails_log_clean"])
        self.assertGreater(audit["elapsed_sec"], 0)
        self.assertEqual(audit["whitelisted_count"], 3)
        self.assertEqual(audit["rejected_blacklist_count"], 1)
        self.assertIn("BL1", " ".join(audit["rejected_blacklist"]))

        # No static patches to vanilla worldgen.js/style.css (only passages modified).
        self.assertEqual(result.js_patches, [])
        self.assertEqual(result.css_patches, [])
        self.assertEqual(result.extracted_js_tails, [])
        self.assertEqual(result.extracted_css_tails, [])

        # Replace In Passage diff extraction: exactly one twee patch on Aftercare
        self.assertEqual(len(result.twee_patches), 1, result.twee_patches)
        tp = result.twee_patches[0]
        self.assertEqual(tp["name"], "Aftercare")
        self.assertEqual(tp["passageName"], "Aftercare")
        base_aftercare = self.passages["Aftercare"]["content"]
        self.assertEqual(base_aftercare.count(tp["from"]), 1)
        patched_aftercare = base_aftercare.replace(tp["from"], tp["to"], 1)
        expected = base_aftercare.replace("<<set $aftercare.rounds++>>", "<<set $aftercare.rounds++>>\n" + marker, 1)
        self.assertEqual(patched_aftercare, expected)
        self.assertIn(marker, patched_aftercare)
        self.assertNotIn("BLACKLISTED_SHADOW_MARKER", tp["to"])

        # New passages: clone + add
        names = {p["name"] for p in result.added_passages}
        self.assertEqual(names, {"Kp2mlLiveCloneMod3", "Kp2mlLiveAddMod3"})
        added = {p["name"]: p for p in result.added_passages}
        clone = added["Kp2mlLiveCloneMod3"]
        self.assertEqual(clone["tags"], self.passages["Start"]["tags"])
        self.assertEqual(clone["content"], self.passages["Start"]["content"])
        add = added["Kp2mlLiveAddMod3"]
        self.assertEqual(add["tags"], ["nobr"])
        self.assertEqual(add["content"], "Live body <b>bold</b> &amp; friends")


if __name__ == "__main__":
    unittest.main()
