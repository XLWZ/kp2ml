# SPDX-License-Identifier: LicenseRef-MITNC-1.1
# Rights-Reserved: TDM reserved under EU 2019/790 Art. 4(3), subject to LICENSE
"""Lightweight runtime generators for kp2ml (Route C preload + script stages).

Two generators are exported:

* :func:`generate_preload_runtime` -> ``scriptFileList_preload`` JS.
  The returned string starts at byte 0 with ``(() => {`` (JsPreloader wraps the
  content as ``(async () => {return ${content}\\n})()`` so leading ``;``,
  comments, BOM or whitespace would break the mod).  It only mutates
  ``sc.passageDataItems`` (never ``scriptFileItems`` / ``styleFileItems``) and
  uses the verified SC2DataInfo clone/map/replaceFollow pattern.

* :func:`generate_script_runtime` -> ``scriptFileList`` JS.
  The returned string starts with ``;(function () {`` to stay safe when
  concatenated after semicolon-less mod scripts such as WhoIsHere.
  It never touches ``setup.saveStateFields``.
"""

from __future__ import annotations

import json
import re
from typing import Any

from .models import GuardClause, RuntimeOperation, slugify_mod_id

__all__ = [
    "generate_preload_runtime",
    "generate_script_runtime",
    "PRELOAD_HELPER_CORE",
    "SCRIPT_HELPER_CORE",
    "AUTO_PARAM_HELPER",
]

# ---------------------------------------------------------------------------
# Common Python helpers
# ---------------------------------------------------------------------------


def _js_str(value: Any) -> str:
    """Encode a Python string as a JS/JSON string literal safely for <script>."""
    s = json.dumps("" if value is None else str(value), ensure_ascii=True)
    return s.replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")


def _js_json(obj: Any) -> str:
    s = json.dumps(obj, ensure_ascii=True)
    return s.replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")


def _guard_list(guards: list[GuardClause] | None) -> str:
    arr = []
    for g in guards or []:
        kind = getattr(g, "kind", None)
        value = getattr(g, "value", None)
        if kind is None and isinstance(g, dict):
            kind = g.get("kind")
            value = g.get("value")
        arr.append({"kind": "" if kind is None else str(kind), "value": "" if value is None else str(value)})
    return _js_json(arr)


def _strip_leading_bom(text: str) -> str:
    return text[1:] if text.startswith("\ufeff") else text


def _split_tags(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, (list, tuple, set)):
        out: list[str] = []
        for item in value:
            for part in str(item).split():
                if part:
                    out.append(part)
        return out
    return [p for p in str(value).split() if p]


def _truthy(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value.strip().lower() in ("1", "true", "yes", "on")
    return bool(value)


# ---------------------------------------------------------------------------
# Preload runtime (direct codegen + compact helper core < 5 KB)
# ---------------------------------------------------------------------------

PRELOAD_HELPER_CORE = r'''
const S=__SLUG__,GV=__GV__;
const o=s=>s==null?"":String(s),N=s=>o(s).toLowerCase().replace(/\\/g,"/").split("/").pop().replace(/\.(mod\.zip|zip|mod|kdiff|patch)$/,"").replace(/[-_ .]v?\d[\w.-]*$/,"").replace(/[^a-z0-9]/g,""),T=t=>Array.isArray(t)?t.filter(Boolean):o(t).split(/\s+/).filter(Boolean),C=i=>Object.assign({},i,{tags:T(i.tags)});
const M=()=>{const r={},A=v=>{if(typeof v=="string"&&v.trim()){v=v.trim().toLowerCase();r[v]=1;const n=N(v);if(n)r[n]=1}},MM=m=>{if(!m)return;A(m.name);A(m.fileName);if(m.alias)for(const a of (Array.isArray(m.alias)?m.alias:[m.alias]))A(a);const k=m.nickName;if(typeof k=="string")A(k);else if(k){A(k.en);A(k.cn)}};try{const u=window.modUtils,l=window.modSC2DataManager&&window.modSC2DataManager.getModLoader?window.modSC2DataManager.getModLoader():null,n=u&&u.getModListName?u.getModListName()||[]:[];for(const x of n){A(x);try{const m=u&&u.getMod?u.getMod(x):null;MM(m);const z=(u&&u.getModZip?u.getModZip(x):null)||(l&&l.getModZip?l.getModZip(x):null);if(z){A(z.fileName);MM(z.modInfo)}}catch(e){}}}catch(e){}return r};
const VC=(a,b)=>{const Q=s=>{const m=o(s).trim().replace(/^[vV]/,"").match(/^(\d+(?:\.\d+)*)[\s._-]*([A-Za-z][0-9A-Za-z.-]*)?/);return m?[m[1].split(".").map(Number),(m[2]||"").toLowerCase()]:[[0],""]},x=Q(a),y=Q(b);for(let i=0;i<Math.max(x[0].length,y[0].length);i++){const d=(x[0][i]||0)-(y[0][i]||0);if(d)return d>0?1:-1}for(let i=0;i<Math.max(x[1].length,y[1].length);i++){const d=(x[1].charCodeAt(i)||0)-(y[1].charCodeAt(i)||0);if(d)return d>0?1:-1}return 0};
const GVF=m=>{try{const c=m.get("Version"),q=c&&c.content?String(c.content).match(/Config\.saves\.version\s*(?:=|to)\s*["']([^"']+)["']/):null;if(q)return q[1]}catch(e){}try{if(window.Config&&Config.saves&&Config.saves.version)return Config.saves.version}catch(e){}return GV};
const AT=m=>{let t="";for(const it of m.values())t+=o(it.content)+"\n";return t};
const checkGuards=(gs,m)=>{if(!gs||!gs.length)return true;let ms=null,hy=null;for(const g of gs){const k=g.kind,v=o(g.value);let h;if(k=="if_mod_loaded"||k=="if_mod_not_loaded"){ms=ms||M();h=!!ms[v.trim().toLowerCase()]||!!ms[N(v)];if(h===(k=="if_mod_not_loaded"))return false}else if(k=="if_passage_exists"||k=="if_passage_not_exists"){if(m.has(v)===(k=="if_passage_not_exists"))return false}else if(k=="if_passage_contains"||k=="if_passage_has_tag"){const i=v.indexOf("|");if(i<0)continue;const it=m.get(v.slice(0,i));h=!!it&&(k=="if_passage_contains"?o(it.content).indexOf(v.slice(i+1))>=0:T(it.tags).includes(v.slice(i+1)));if(!h)return false}else if(k=="if_version_at_least"){if(VC(GVF(m),v)<0)return false}else if(k=="if_exists"||k=="if_not_exists"||k=="if_reg_exists"||k=="if_reg_not_exists"){if(hy===null)hy=AT(m);let re=null;if(k=="if_reg_exists"||k=="if_reg_not_exists"){try{re=new RegExp(v,"s")}catch(e){}}h=(k=="if_reg_exists"||k=="if_reg_not_exists")?(!!re&&re.test(hy)):hy.indexOf(v)>=0;if(h===(k=="if_not_exists"||k=="if_reg_not_exists"))return false}}return true};
const RP=(s,f,t,r,fl,al)=>{f=o(f);t=o(t);fl=o(fl);if(!f)return s;if(r){fl=fl.replace(/[gy]/g,"")+(al?"g":"");try{return s.replace(new RegExp(f,fl),()=>t)}catch(e){return s}}if(al)return s.split(f).join(t);const i=s.indexOf(f);return i<0?s:s.slice(0,i)+t+s.slice(i+f.length)};
const RF=(m,x,y)=>{const e=o(x).replace(/[.*+?^${}()|[\]\\]/g,"\\$&"),ps=[["(<<(?:goto|link|display|include)\\s+[\"']?)"+e+"([\"']?)(?=\\s*>>)","g"],["(<<link\\s+[^>]*?[\"'][^>]*?[\"']\\s*,?\\s*[\"']?)"+e+"([\"']?)(?=\\s*(?:>>|\\[|,))","g"],["(passage\\x3a\\s*[\"'])"+e+"([\"'])","g"],["(\\[\\[\\s*)"+e+"(\\s*\\]\\])","g"],["(\\[\\[\\s*)"+e+"(\\s*<-)","g"],["(\\[\\[[^\\[\\]]*\\|)"+e+"(\\s*\\]\\])","g"],["(\\[\\[[^\\[\\]]*?->)"+e+"(\\s*\\]\\])","g"]];for(const it of m.values()){let c=o(it.content);const s0=c;for(const [a,f] of ps)c=c.replace(new RegExp(a,f),(_,b,q)=>b+y+q);if(c!==s0)it.content=c}};
'''.strip()


def _emit_preload_op(op: RuntimeOperation) -> str:
    t = str(getattr(op, "op_type", ""))
    p = getattr(op, "payload", None) or {}
    guards = getattr(op, "guards", None) or []

    code = ""
    if t == "inject_passage":
        name = p.get("name", "")
        tags = _split_tags(p.get("tags"))
        content = p.get("content", "")
        code = (
            "{ const _x = { name: "
            + _js_str(name)
            + ", id: 0, tags: "
            + _js_json(tags)
            + ", content: "
            + _js_str(content)
            + ', position: "", size: "" };\n'
            + '  if (typeof mu.updatePassageDataMany === "function") { mu.updatePassageDataMany([_x], true); map.set(_x.name, _x); } else map.set(_x.name, _x); }'
        )
    elif t in ("add_tag", "add_tag_to_passage"):
        passage = p.get("passage") if p.get("passage") is not None else p.get("name", "")
        tags = _split_tags(p.get("tags") if p.get("tags") is not None else p.get("tag"))
        code = (
            "{ const _it = map.get("
            + _js_str(passage)
            + ");\n"
            + "  if (_it) { const _tg = "
            + _js_json(tags)
            + "; for (const _g of _tg) if (_it.tags.indexOf(_g) < 0) _it.tags.push(_g); } }"
        )
    elif t in ("remove_tag", "remove_tag_from_passage"):
        passage = p.get("passage") if p.get("passage") is not None else p.get("name", "")
        tags = _split_tags(p.get("tags") if p.get("tags") is not None else p.get("tag"))
        code = (
            "{ const _it = map.get("
            + _js_str(passage)
            + ");\n"
            + "  if (_it) { const _tg = "
            + _js_json(tags)
            + "; _it.tags = _it.tags.filter((_x) => _tg.indexOf(_x) < 0); } }"
        )
    elif t in ("rename_passage", "move_passage"):
        old = p.get("old")
        if old is None:
            old = p.get("old_name")
        if old is None:
            old = p.get("name", "")
        new = p.get("new")
        if new is None:
            new = p.get("new_name")
        if new is None:
            new = p.get("to", "")
        extra = ("\n  RF(map, " + _js_str(old) + ", " + _js_str(new) + ");") if t == "move_passage" else ""
        code = (
            "{ const _it = map.get("
            + _js_str(old)
            + ");\n"
            + "  if (_it) { map.delete("
            + _js_str(old)
            + "); _it.name = "
            + _js_str(new)
            + "; map.set(_it.name, _it);"
            + extra
            + " } }"
        )
    elif t == "wrap_passage":
        passage = p.get("passage") if p.get("passage") is not None else p.get("name", "")
        before = p.get("before") or ""
        after = p.get("after") or ""
        prefix = (str(before) + "\n") if before else ""
        suffix = ("\n" + str(after)) if after else ""
        code = (
            "{ const _it = map.get("
            + _js_str(passage)
            + ");\n"
            + "  if (_it) _it.content = "
            + _js_str(prefix)
            + " + o(_it.content) + "
            + _js_str(suffix)
            + "; }"
        )
    elif t == "clone_passage":
        src = p.get("src") if p.get("src") is not None else p.get("old_name", "")
        dst = p.get("dst") if p.get("dst") is not None else p.get("new", "")
        code = (
            "{ const _s = map.get("
            + _js_str(src)
            + ");\n"
            + "  if (_s) { const _c = C(_s); _c.name = "
            + _js_str(dst)
            + "; _c.id = 0; map.set(_c.name, _c); } }"
        )
    elif t == "delete_passage":
        passage = p.get("passage") if p.get("passage") is not None else p.get("name", "")
        code = "map.delete(" + _js_str(passage) + ");"
    elif t == "replace_in_all_passages":
        tag = p.get("tag") if p.get("tag") is not None else p.get("tags", "")
        is_regex = _truthy(p.get("is_regex")) or _truthy(p.get("regex"))
        flags = p.get("flags") or ""
        repl_all = _truthy(p.get("all"))
        code = (
            "for (const _z of map.values()) if (T(_z.tags).includes("
            + _js_str(tag)
            + ")) _z.content = RP(o(_z.content), "
            + _js_str(p.get("find", ""))
            + ", "
            + _js_str(p.get("replace", ""))
            + ", "
            + ("true" if is_regex else "false")
            + ", "
            + _js_str(flags)
            + ", "
            + ("true" if repl_all else "false")
            + ");"
        )
    elif t in ("replace_in_passage", "replace_in_passage_guarded"):
        passage = p.get("passage") if p.get("passage") is not None else p.get("name", "")
        is_regex = _truthy(p.get("is_regex")) or _truthy(p.get("regex"))
        flags = p.get("flags") or ""
        repl_all = _truthy(p.get("all"))
        code = (
            "{ const _it = map.get("
            + _js_str(passage)
            + ");\n"
            + "  if (_it) _it.content = RP(o(_it.content), "
            + _js_str(p.get("find", ""))
            + ", "
            + _js_str(p.get("replace", ""))
            + ", "
            + ("true" if is_regex else "false")
            + ", "
            + _js_str(flags)
            + ", "
            + ("true" if repl_all else "false")
            + "); }"
        )
    elif t == "delete_in_passage":
        passage = p.get("passage") if p.get("passage") is not None else p.get("name", "")
        is_regex = _truthy(p.get("is_regex")) or _truthy(p.get("regex"))
        flags = p.get("flags") or ""
        repl_all = _truthy(p.get("all"))
        code = (
            "{ const _it = map.get("
            + _js_str(passage)
            + ");\n"
            + "  if (_it) _it.content = RP(o(_it.content), "
            + _js_str(p.get("find", ""))
            + ', "", '
            + ("true" if is_regex else "false")
            + ", "
            + _js_str(flags)
            + ", "
            + ("true" if repl_all else "false")
            + "); }"
        )
    elif t in ("prepend_to_passage", "append_to_passage"):
        passage = p.get("passage") if p.get("passage") is not None else p.get("name", "")
        text = p.get("text")
        if text is None:
            text = p.get("content")
        if text is None:
            text = p.get("body", "")
        if t == "prepend_to_passage":
            expr = _js_str(str(text) + "\n") + " + o(_it.content)"
        else:
            expr = "o(_it.content) + " + _js_str("\n" + str(text))
        code = (
            "{ const _it = map.get("
            + _js_str(passage)
            + ");\n"
            + "  if (_it) _it.content = "
            + expr
            + "; }"
        )
    else:
        return ""

    if guards:
        code = "if (checkGuards(" + _guard_list(guards) + ", map)) {\n" + code + "\n}"
    return code


def generate_preload_runtime(
    mod_slug: str,
    ops: list[RuntimeOperation],
    *,
    game_version: str = "v0.8.5e",
) -> str | None:
    """Generate ``scriptFileList_preload`` runtime JS, or ``None`` if no ops.

    Byte 0 is guaranteed to be ``(`` from ``(() => {`` — no BOM, no leading
    ``;``, no leading comment and no leading whitespace.
    """
    preload_ops = [op for op in (ops or []) if getattr(op, "stage", None) == "preload"]
    if not preload_ops:
        return None
    slug = slugify_mod_id(mod_slug or "kp_mod")
    core = (
        PRELOAD_HELPER_CORE.replace("__SLUG__", _js_str(slug)).replace("__GV__", _js_str(game_version or "v0.8.5e"))
    )
    op_chunks = [_emit_preload_op(op) for op in preload_ops]
    ops_js = "\n".join(c for c in op_chunks if c)
    commit = r'''
const old = mgr.getSC2DataInfoAfterPatch(), sc = old.cloneSC2DataInfo();
for (const n of Array.from(sc.passageDataItems.map.keys())) if (!map.has(n)) sc.passageDataItems.map.delete(n);
for (const [n, it] of map) sc.passageDataItems.map.set(n, Object.assign({}, it, { tags: T(it.tags) }));
sc.passageDataItems.back2Array();
mu.replaceFollowSC2DataInfo(sc, old);
sc.clean(); old.clean();'''.strip()
    return (
        "(() => {\n"
        '"use strict";\n'
        + core
        + "\n"
        + 'const PRE_KEY = "__kp2ml_" + S + "_pre";\n'
        + 'if (window[PRE_KEY]) return Promise.resolve("ok");\n'
        + "window[PRE_KEY] = true;\n"
        + "try {\n"
        + 'if (!window.modSC2DataManager || !window.modUtils) { console.warn("[kp2ml:" + S + "] ModLoader API unavailable"); return Promise.resolve("skip"); }\n'
        + "const mgr = window.modSC2DataManager, mu = window.modUtils, map = new Map();\n"
        + "for (const [k, v] of mgr.getSC2DataInfoAfterPatch().passageDataItems.map) map.set(k, C(v));\n"
        + ops_js
        + "\n"
        + commit
        + "\n"
        + '} catch (e) { console.error("[kp2ml:" + S + "] preload runtime error", e); }\n'
        + 'return Promise.resolve("ok");\n'
        + "})();\n"
    )


# ---------------------------------------------------------------------------
# Script runtime (forced leading ';', <5 KB helper core)
# ---------------------------------------------------------------------------

SCRIPT_HELPER_CORE = r'''
var P="[kp2ml] ";
function NN(s){return String(s==null?"":s).toLowerCase().replace(/\\/g,"/").split("/").pop().replace(/\.(mod\.zip|zip|mod|kdiff|patch)$/,"").replace(/[-_ .]v?\d[\w.-]*$/,"").replace(/[^a-z0-9]/g,"")}
function kpMods(){var S={},A=function(v){v=(v==null?"":v+"").trim().toLowerCase();if(v){S[v]=1;v=NN(v);if(v)S[v]=1}};try{var u=window.modUtils,l=window.modSC2DataManager&&window.modSC2DataManager.getModLoader?window.modSC2DataManager.getModLoader():null,n=u&&u.getModListName?u.getModListName()||[]:[];for(var i=0;i<n.length;i++){var r=[n[i]],m=u&&u.getMod?u.getMod(n[i]):null;if(!m&&l&&l.getModByNameOne){var c=l.getModByNameOne(n[i]);m=c&&(c.mod||c)}if(m){r.push(m.name);if(m.alias)r=r.concat(Array.isArray(m.alias)?m.alias:[m.alias]);var k=m.nickName;if(typeof k=="string")r.push(k);else if(k)r.push(k.en,k.cn)}r.forEach(A)}}catch(e){}return S}
function kpResolve(p){var a=String(p==null?"":p).trim().split("."),r=a.shift(),v,i;if(!r)return null;if(/^[\w$]+$/.test(r))try{v=Function("return typeof "+r+"!=='undefined'?"+r+":undefined")()}catch(e){}if(v===undefined)v=window[r];if(v==null)return null;if(!a.length)return{owner:window,key:r,value:v};for(i=0;i<a.length-1;i++)if((v=v[a[i]])==null)return null;var q=a.pop();return{owner:v,key:q,value:v[q]}}
function kpGet(p){var r=kpResolve(p);return r?r.value:undefined}
function kpVerCmp(a,b){function Q(s){var m=String(s||"").trim().replace(/^[vV]/,"").match(/^(\d+(?:\.\d+)*)[\s._-]*([A-Za-z][0-9A-Za-z.-]*)?/);return m?m[1].split(".").map(n=>("000000000"+n).slice(-9)).join(".")+(m[2]?"-"+m[2].toLowerCase():""):""}var x=Q(a),y=Q(b);return x===y?0:x>y?1:-1}
function kpGameVer(){try{if(window.Config&&Config.saves&&Config.saves.version)return String(Config.saves.version)}catch(e){}return GAME_VERSION}
function kpCheckGuards(gs){if(!gs||!gs.length)return true;var ms,i,g,k,v,h,j,p;for(i=0;i<gs.length;i++){g=gs[i]||{};k=g.kind;v=g.value==null?"":String(g.value);if(k=="if_mod_loaded"||k=="if_mod_not_loaded"){if(!ms)ms=kpMods();var q=v.trim().toLowerCase();h=!!ms[q]||!!ms[NN(q)];if(h==(k=="if_mod_not_loaded"))return false}else if(k=="if_function_exists"||k=="if_function_not_exists"){h=typeof kpGet(v)=="function";if(h==(k=="if_function_not_exists"))return false}else if(k=="if_passage_exists"||k=="if_passage_not_exists"){try{h=!!Story.has(v)}catch(e){h=false}if(h==(k=="if_passage_not_exists"))return false}else if(k=="if_passage_contains"||k=="if_passage_has_tag"){if((j=v.indexOf("|"))<0)continue;try{p=Story.get(v.slice(0,j));h=!!p&&(k=="if_passage_contains"?(p.text||"").indexOf(v.slice(j+1))>=0:p.tags.indexOf(v.slice(j+1))>=0)}catch(e){h=false}if(!h)return false}else if(k=="if_version_at_least"){if(kpVerCmp(kpGameVer(),v)<0)return false}}return true}
function kpMergeMissing(t,p){if(!t||typeof t!="object"||!p||typeof p!="object")return t;for(var ks=Object.keys(p),i=0,k,pv,pl;i<ks.length;i++){k=ks[i];if(k=="__proto__"||k=="constructor"||k=="prototype")continue;pv=p[k];pl=pv&&typeof pv=="object"&&pv.constructor===Object;if(!Object.prototype.hasOwnProperty.call(t,k)){if(pl){t[k]={};kpMergeMissing(t[k],pv)}else t[k]=pv}else if(pl&&t[k]&&typeof t[k]=="object"&&!Array.isArray(t[k]))kpMergeMissing(t[k],pv)}return t}
function kpComp(b){if(!b)return null;try{return Function("__s","with(__s){return function(){"+b+"\n}}")}catch(e){console.error(P+"hook compile error",e)}}
function kpHook(t,spec){var r=kpResolve(t);if(!r||typeof r.value!="function"){console.warn(P+"no hook target: "+t);return}var o=r.value,ow=r.owner,ky=r.key,b=kpComp(spec.before),a=kpComp(spec.after),u=kpComp(spec.around),N=null;function ns(){return N||(N=spec.bounds||kpParams(o))}function sc(x,s,e){var c={args:x,self:s},n=ns(),i;for(i=0;i<n.length;i++){var q=n[i];c[q.name]=q.rest?x.slice(q.index):x[q.index]}if(e)for(var k in e)c[k]=e[k];return c}function E(e){console.error(P+"hook error",e)}ow[ky]=function(){var s=this,x=[].slice.call(arguments),res,c;if(b){try{c=sc(x,s);b(c).apply(s,x)}catch(e){E(e)}}if(u){var n=function(){return o.apply(s,arguments)};c=sc(x,s,{__o:n});var post=spec.aroundMode===1;if(post)c._result=o.apply(s,x);try{var v=u(c).apply(s,x);return post&&v===undefined?c._result:v}catch(e2){E(e2);return post?c._result:o.apply(s,x)}}res=o.apply(s,x);if(a){try{c=sc(x,s,{_result:res});var av=a(c).apply(s,x);if(av!==undefined)res=av}catch(e3){E(e3)}}return res}}
function kpEnsureStoryVar(n,f){var k=String(n||"").replace(/^\$/,"");function mk(){try{return typeof f=="function"?f():f}catch(e){}}function en(v){if(v&&typeof v=="object"&&v[k]===undefined)v[k]=mk()}function es(){try{if(window.State&&State.variables)en(State.variables)}catch(e){}}es();try{if(window.jQuery)jQuery(document).on(":storyinit :storyready :passagestart",es)}catch(e){}try{var S=window.Save;if(S&&S.onLoad&&S.onLoad.add)S.onLoad.add(function(v){try{var s=v&&v.state;if(s){[].concat(s.history||[],Array.isArray(s.delta)?s.delta:s.delta?[s.delta]:[]).forEach(function(m){en(m&&m.variables)})}}catch(e){}es()})}catch(e){}}
'''.strip()


# Emitted only when a hook op omits param_bindings (runtime fallback parsing
# of the hooked function signature).  Kept out of SCRIPT_HELPER_CORE to stay <5 KB.
AUTO_PARAM_HELPER = r"""function kpParams(f){var s=String(f||"").replace(/\/\*[\s\S]*?\*\//g,"").replace(/\/\/[^\n\r]*/g,""),m=s.match(/^\s*(?:async\s+)?([A-Za-z_$][\w$]*)\s*=>/);if(m)return[{name:m[1],index:0,rest:false}];m=s.match(/^[^(]*\(([^)]*)\)/);if(!m)return[];var a=[],p="",k=0,parts=m[1].split(",");for(var i=0;i<parts.length;i++){p=(p?p+",":"")+parts[i];if((p.match(/[(\[{]/g)||[]).length>(p.match(/[)\]}]/g)||[]).length)continue;var t=p.trim();p="";if(t.indexOf("...")==0){var r=t.slice(3).trim().match(/^[A-Za-z_$][\w$]*/);if(r)a.push({name:r[0],index:k,rest:true})}else if("([{".indexOf(t[0])<0){var mm=t.match(/^([A-Za-z_$][\w$]*)/);if(mm)a.push({name:mm[1],index:k,rest:false})}k++}return a}""".strip()


def _is_full_array_literal(src: str) -> bool:
    """Return True if *src* is one complete ``[...]`` array literal."""
    s = src.strip()
    if not s.startswith("["):
        return False
    depth = 0
    i = 0
    n = len(s)
    quote: str | None = None
    while i < n:
        ch = s[i]
        if quote:
            if ch == "\\":
                i += 2
                continue
            if ch == quote:
                quote = None
        else:
            if ch in ("'", '"', "`"):
                quote = ch
            elif ch == "[":
                depth += 1
            elif ch == "]":
                depth -= 1
                if depth == 0:
                    return i == n - 1
        i += 1
    return False


def _is_full_object_literal(src: str) -> bool:
    s = src.strip()
    if not s.startswith("{"):
        return False
    depth = 0
    i = 0
    n = len(s)
    quote: str | None = None
    while i < n:
        ch = s[i]
        if quote:
            if ch == "\\":
                i += 2
                continue
            if ch == quote:
                quote = None
        else:
            if ch in ("'", '"', "`"):
                quote = ch
            elif ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    return i == n - 1
        i += 1
    return False


def _array_items_expr(src: str) -> str:
    """Turn comma-separated JS entries or a full array literal into an array expr."""
    s = src.strip()
    if not s:
        return "[]"
    if _is_full_array_literal(s):
        return "(" + s + ")"
    return "[" + s + "]"


def _as_function_expr(body: str) -> str:
    b = body.strip()
    # Property-style method syntax: `foo: function () {}`, `foo: async function () {}`,
    # `foo: (x) => x` — strip the leading `ident:` prefix so a valid function
    # expression remains.
    pm = re.match(
        r"^(?:[\"'][A-Za-z_$][\w$]*[\"']|[A-Za-z_$][\w$]*)\s*:\s*([\s\S]+)$", b
    )
    if pm:
        inner = pm.group(1).strip()
        if re.match(r"^(?:async\s+)?function\b", inner) or (
            "=>" in inner and re.match(r"^(?:async\s+)?(?:\([^)]*\)|[A-Za-z_$][\w$]*)\s*=>", inner)
        ):
            b = inner
    if re.match(r"^(?:async\s+)?function\b", b):
        return b
    if "=>" in b and re.match(r"^(?:async\s+)?(?:\([^)]*\)|[A-Za-z_$][\w$]*)\s*=>", b):
        return b
    m = re.match(r"^(?:static\s+)?(?:async\s+)?[A-Za-z_$][\w$]*\s*(\([^)]*\)\s*\{[\s\S]*\})$", b)
    if m:
        return "function " + m.group(1)
    return "function () {\n" + body + "\n}"


def _hook_bindings(p: dict[str, Any]) -> list[dict[str, Any]] | None:
    """Return normalized param_bindings from payload, or None if absent."""
    if "param_bindings" not in p or p.get("param_bindings") is None:
        return None
    out: list[dict[str, Any]] = []
    raw = p.get("param_bindings")
    if not isinstance(raw, (list, tuple)):
        return out
    for item in raw:
        if isinstance(item, dict):
            name = str(item.get("name", "")).strip()
            try:
                index = int(item.get("index", 0))
            except Exception:
                index = 0
            rest = bool(item.get("rest", False))
        else:
            name = str(getattr(item, "name", "") or "").strip()
            try:
                index = int(getattr(item, "index", 0) or 0)
            except Exception:
                index = 0
            rest = bool(getattr(item, "rest", False))
        if index < 0 or not re.match(r"^[A-Za-z_$][\w$]*$", name):
            continue
        out.append({"name": name, "index": index, "rest": rest})
    return out


def _hook_bind_prelude(bindings: list[dict[str, Any]] | None) -> str:
    """Emit explicit `var <name> = args[idx]` / `args.slice(idx)` bindings."""
    if not bindings:
        return ""
    parts = []
    for b in bindings:
        expr = f"args.slice({b['index']})" if b["rest"] else f"args[{b['index']}]"
        parts.append(f"{b['name']} = {expr}")
    return "var " + ", ".join(parts) + ";\n"


def _sanitized_hook_alias(target: str) -> str:
    alias = re.sub(r"[^A-Za-z0-9_$]", "_", target or "") + "__orig"
    if not re.match(r"^[A-Za-z_$]", alias):
        alias = "_" + alias
    return alias


def _around_is_post_call(body: str, target: str) -> bool:
    """True for KittyPatcher post-call `_result` around bodies.

    A body that references any original-function alias is wrapper-style
    (`orig.apply(this, arguments)`, `origBound(...)`, `orig(a, b)`); a body that
    does not reference an alias is treated as post-call style where `_result`
    is pre-evaluated and preserved when the body returns undefined.
    """
    alias = re.escape(_sanitized_hook_alias(target))
    pat = r"\b(?:origBound|orig|_orig|_original|__orig|" + alias + r")\b"
    return re.search(pat, body or "") is None


def _emit_hook(p: dict[str, Any]) -> str:
    target = p.get("target") or p.get("name") or ""
    if not target:
        return ""
    before = p.get("before")
    around = p.get("around")
    after = p.get("after")
    if before in (None, "") and around in (None, "") and after in (None, ""):
        return ""
    bindings = _hook_bindings(p)
    prelude = _hook_bind_prelude(bindings)
    props: list[str] = []
    if p.get("mod"):
        props.append("mod: " + _js_str(str(p["mod"])))
    if bindings is not None:
        # Include even an empty list so kpHook knows not to call kpParams().
        props.append("bounds: " + _js_json(bindings))
    if before not in (None, ""):
        props.append("before: " + _js_str(prelude + str(before)))
    if around not in (None, ""):
        ar = str(around)
        alias = _sanitized_hook_alias(target)
        post = _around_is_post_call(ar, target)
        alias_decl = (
            "var origBound = __o, orig = __o, _orig = __o, _original = __o, __orig = __o, "
            + alias
            + " = __o;\n"
        )
        body = (
            alias_decl
            + (prelude if bindings is not None else "")
            + "var __r = (function () {\n"
            + ar
            + "\n}).apply(this, arguments);\n"
            + ("return __r === undefined ? _result : __r;" if post else "return __r;")
        )
        props.append("around: " + _js_str(body))
        props.append("aroundMode: " + ("1" if post else "0"))
    if after not in (None, ""):
        after_src = prelude + str(after) + "\nreturn _result;"
        props.append("after: " + _js_str(after_src))
    if not props or all(k.startswith("mod:") for k in props):
        return ""
    return "kpHook(" + _js_str(str(target)) + ", {\n" + ",\n".join(props) + "\n});"


def _emit_merge_into_object(p: dict[str, Any]) -> str:
    target = p.get("target") or ""
    patch = p.get("patch_js", p.get("body"))
    if not target or patch in (None, ""):
        return ""
    return (
        "(function () {\n"
        f"var _o = kpGet({_js_str(str(target))});\n"
        f'if (_o && typeof _o === "object") kpMergeMissing(_o, ({patch}));\n'
        "})();"
    )


def _emit_insert_into_object(p: dict[str, Any]) -> str:
    target = p.get("target") or ""
    key = p.get("key") or ""
    value_js = p.get("value_js", p.get("value", "undefined"))
    if value_js in (None, ""):
        value_js = "undefined"
    raw = p.get("raw_entries_js") or p.get("raw_entries") or ""
    if not target or (not key and not raw):
        return ""
    lines = [
        "(function () {",
        f"var _o = kpGet({_js_str(str(target))});",
        'if (!_o || typeof _o !== "object") return;',
    ]
    if raw:
        raw_s = str(raw).strip()
        obj_expr = "(" + raw_s + ")" if _is_full_object_literal(raw_s) else "({" + raw_s + "})"
        lines.append("var _e = " + obj_expr + ";")
        lines.append(
            "for (var _k in _e) if (Object.prototype.hasOwnProperty.call(_e, _k) && _k !== '__proto__' && _k !== 'constructor' && _k !== 'prototype') _o[_k] = _e[_k];"
        )
    if key:
        kjs = _js_str(str(key))
        lines.append(
            f"if ({kjs} !== '__proto__' && {kjs} !== 'constructor' && {kjs} !== 'prototype') _o[{kjs}] = ({value_js});"
        )
    lines.append("})();")
    return "\n".join(lines)


def _emit_append_array(p: dict[str, Any]) -> str:
    target = p.get("target") or ""
    items = p.get("items_js", p.get("body"))
    if not target or items in (None, ""):
        return ""
    return (
        "(function () {\n"
        f"var _a = kpGet({_js_str(str(target))});\n"
        "if (!Array.isArray(_a)) return;\n"
        f"var _it = {_array_items_expr(str(items))};\n"
        "_a.push.apply(_a, _it);\n"
        "})();"
    )


def _emit_insert_into_array(p: dict[str, Any]) -> str:
    target = p.get("target") or ""
    items = p.get("items_js", p.get("body"))
    if not target or items in (None, ""):
        return ""
    anchor = p.get("anchor_js", p.get("anchor"))
    position = p.get("position")
    pos_s = "" if position is None else str(position).strip().lower()
    lines = [
        "(function () {",
        f"var _a = kpGet({_js_str(str(target))});",
        "if (!Array.isArray(_a)) return;",
        f"var _it = {_array_items_expr(str(items))};",
    ]
    if anchor not in (None, ""):
        lines.append(f"var _anchor = ({anchor});")
        lines.append("var _i = -1;")
        lines.append("for (var _k = 0; _k < _a.length; _k++) {")
        lines.append("  if (_a[_k] === _anchor) { _i = _k; break; }")
        lines.append(
            '  try { if (typeof _anchor === "object" && _anchor !== null && JSON.stringify(_a[_k]) === JSON.stringify(_anchor)) { _i = _k; break; } } catch (e) {}'
        )
        lines.append("}")
        lines.append("if (_i < 0) {")
        lines.append("  _a.push.apply(_a, _it);")
        lines.append("} else {")
        lines.append(f"  _a.splice.apply(_a, [_i + {1 if pos_s == 'after' else 0}, 0].concat(_it));")
        lines.append("}")
    elif pos_s.isdigit():
        lines.append(f"_a.splice.apply(_a, [{int(pos_s)}, 0].concat(_it));")
    elif pos_s in ("start", "begin", "prepend", "unshift"):
        lines.append("_a.unshift.apply(_a, _it);")
    else:
        lines.append("_a.push.apply(_a, _it);")
    lines.append("})();")
    return "\n".join(lines)


def _emit_class_member(p: dict[str, Any], *, is_function: bool) -> str:
    cls = p.get("cls") or p.get("target") or ""
    name = p.get("name") or ""
    if is_function:
        body = p.get("body_js", p.get("body"))
        if body in (None, ""):
            return ""
        value_expr = _as_function_expr(str(body))
    else:
        value_expr = p.get("value_js", p.get("value", "undefined"))
        if value_expr in (None, ""):
            value_expr = "undefined"
    if not cls or not name:
        return ""
    t_expr = "_c" if bool(p.get("is_static")) else "_c.prototype"
    njs = _js_str(str(name))
    return (
        "(function () {\n"
        f"var _c = kpGet({_js_str(str(cls))});\n"
        'if (typeof _c !== "function") return;\n'
        f"var _t = {t_expr};\n"
        f"if (_t && !Object.prototype.hasOwnProperty.call(_t, {njs})) _t[{njs}] = ({value_expr});\n"
        "})();"
    )


def _emit_add_events(p: dict[str, Any]) -> str:
    items = p.get("events_js", p.get("body"))
    if items in (None, ""):
        return ""
    position = p.get("position")
    pos_s = "" if position is None else str(position).strip().lower()
    target = p.get("target") or "setup.Events.db"
    push = "_a.unshift.apply(_a, _it);" if pos_s in ("start", "begin", "prepend", "unshift") else "_a.push.apply(_a, _it);"
    return (
        "(function () {\n"
        f"var _a = kpGet({_js_str(str(target))});\n"
        "if (!Array.isArray(_a)) return;\n"
        f"var _it = {_array_items_expr(str(items))};\n"
        + push
        + "\n"
        "})();"
    )


def _emit_storyvar(p: dict[str, Any]) -> str:
    name = p.get("name") or p.get("var") or ""
    if not name:
        return ""
    value = p.get("value_js", p.get("value", "undefined"))
    if value in (None, ""):
        value = "undefined"
    return f"kpEnsureStoryVar({_js_str(str(name))}, function () {{ return ({value}); }});"


def _emit_guarded_js(p: dict[str, Any], guards: list[GuardClause]) -> str:
    code = p.get("code", p.get("body"))
    if code in (None, "") or not str(code).strip():
        return ""
    return "if (kpCheckGuards(" + _guard_list(guards) + ")) {\n" + str(code) + "\n}"


def _emit_version_check(p: dict[str, Any]) -> str:
    min_version = p.get("min_version") or p.get("version") or ""
    if not min_version:
        return ""
    gl = _guard_list([GuardClause(kind="if_version_at_least", value=str(min_version))])
    return (
        "if (!kpCheckGuards(" + gl + ")) {\n"
        '  console.warn(P + "game version " + kpGameVer() + " is below required " + '
        + _js_str(str(min_version))
        + ");\n"
        "}"
    )


def _emit_script_op(op: RuntimeOperation) -> str:
    t = str(getattr(op, "op_type", ""))
    p = getattr(op, "payload", None) or {}
    guards = getattr(op, "guards", None) or []
    if t == "hook":
        return _emit_hook(p)
    if t == "merge_into_object":
        return _emit_merge_into_object(p)
    if t == "insert_into_object":
        return _emit_insert_into_object(p)
    if t == "append_array":
        return _emit_append_array(p)
    if t == "insert_into_array":
        return _emit_insert_into_array(p)
    if t == "append_function_to_class":
        return _emit_class_member(p, is_function=True)
    if t == "append_variable_to_class":
        return _emit_class_member(p, is_function=False)
    if t == "add_events":
        return _emit_add_events(p)
    if t in ("storyvar", "add_variable"):
        return _emit_storyvar(p)
    if t == "guarded_js":
        return _emit_guarded_js(p, guards)
    if t == "version_check":
        return _emit_version_check(p)
    return ""


def _wrap_script_guards(code: str, guards: list[GuardClause] | None) -> str:
    if not code or not guards:
        return code
    return "if (kpCheckGuards(" + _guard_list(guards) + ")) {\n" + code + "\n}"


def generate_script_runtime(
    mod_slug: str,
    ops: list[RuntimeOperation],
    *,
    game_version: str = "v0.8.5e",
) -> str | None:
    """Generate ``scriptFileList`` runtime JS, or ``None`` if no script ops.

    Always begins with ``;(function () {`` followed by ``"use strict";`` for
    ASI safety next to semicolon-less mods such as WhoIsHere.
    """
    script_ops = [op for op in (ops or []) if getattr(op, "stage", None) == "script"]
    if not script_ops:
        return None
    slug = slugify_mod_id(mod_slug or "kp_mod")
    chunks: list[str] = []
    for op in script_ops:
        t = str(getattr(op, "op_type", ""))
        code = _emit_script_op(op)
        if not code:
            continue
        if t == "guarded_js":
            # guarded_js is always emitted inside kpCheckGuards for its own guards;
            # do not double-wrap.
            chunks.append(code)
        else:
            chunks.append(_wrap_script_guards(code, getattr(op, "guards", None)))
    needs_param_helper = False
    for op in script_ops:
        if str(getattr(op, "op_type", "")) == "hook":
            payload = getattr(op, "payload", None) or {}
            if "param_bindings" not in payload or payload.get("param_bindings") is None:
                needs_param_helper = True
                break
    auto_helper = (AUTO_PARAM_HELPER + "\n") if needs_param_helper else ""
    body = "\n".join(chunks)
    js = (
        ";(function () {\n"
        '"use strict";\n'
        f"const MOD_SLUG = {_js_str(slug)}, GAME_VERSION = {_js_str(game_version or 'v0.8.5e')};\n"
        'if (window["__kp2ml_" + MOD_SLUG + "_rt"]) return;\n'
        'window["__kp2ml_" + MOD_SLUG + "_rt"] = true;\n'
        + _strip_leading_bom(SCRIPT_HELPER_CORE)
        + "\n"
        + auto_helper
        + (body if body else "")
        + "\n})();\n"
    )
    return js
