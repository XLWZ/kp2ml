# kp2ml

[![License: MITNC-1.1](https://img.shields.io/badge/License-MITNC--1.1-red.svg)](./LICENSE)

KittyPatcher / KittyEcosystem v1（`.mod` / `.kdiff` / `.patch`）→ Course of Temptation **ModLoader**（`.mod.zip`）混合编译器。

> 设计依据：`docs/KittyPatcher-to-ModLoader-Feasibility-Report.md`（v2.0 SSOT）。
> kp2ml 不复刻 KittyPatcher Python / C# 双端缺陷，而是按指令设计意图做**语义修复式转换**，并在转换报告 `migration-report.md` 中逐条标注行为差异。

---

## 1. 架构总览

```
输入 .mod/.kdiff/.patch ──► parser（35 指令 + Legacy ~~/~ + 13 守卫超集解析）
        │
        ▼
deps.resolve_mod_order（Phase 0：cm_dependencies.json / sidecar / Priority / 文件序 + 跨 mod inner replacement）
        │
        ▼
canonical index（基准 HTML：75 JS / 11 CSS / 5562 Passage）──► classifier（T1/T2/T3/BLOCKED + 路线 D 白名单/黑名单门禁）
        │
        ├── T1 静态资产 ──► boot.json scriptFileList / styleFileList / tweeFileList / replacePatchList
        ├── T2 动态/段落元操作 ──► 轻量 kp-runtime 脚本（earlyload / preload / scriptFileList）
        ├── T3 引擎核心/高危项 ──► 不自动直译，写入 migration-report.md 供人工重构
        └── 白名单复杂 Phase 1/2 锚点（仅 --route-d）──► 路线 D C# Oracle 差分协处理器 ──► 5 条强制净化规程
        │
        ▼
emitter（EmittedPackage）──► packager（write_mod_directory + deterministic .mod.zip + cot_pack --check-only --strict）
```

- **路线 C（主干）**：静态编译为主，动态守卫（`IfModLoaded`、`IfPassageHasTag` 等）与段落元操作（`Add/Remove Tag`、`Rename`/`Move`/`Wrap`/`Clone`、`Replace In All Passages`）编译为随包附带的轻量运行期脚本（`kp-runtime` 形态，数 KB 级），零原生 JS/CSS 覆盖。
- **路线 D（受控协处理器，非主编译器）**：仅在 `--route-d` 显式开启且 C# `KittyEcosystem v1` 二进制可用时，针对**单 mod、无动态守卫、无冲突**的白名单文本锚点做局部差分；命中 8 类黑名单一律禁入，由路线 C 语义修复发射器接管。**严禁把路线 D 当 100% 保真主编译器或“D 主 C 辅”**。
- **硬阻断**：`KittyEncode` 加密 `.mod`（闭源 `kitty_encode.py`）无法转换，kp2ml 明确报 `BLOCKED`，不做逆向/破解。

---

## 2. 安装与依赖

| 项 | 要求 |
| :--- | :--- |
| Python | 3.10+（仅标准库） |
| Node.js | 22+（Tier 1 `node --check`；Tier 2/3 测试） |
| Chromium（仅 Tier 3） | 可执行 `chromium` / `google-chrome`（或 `CHROMIUM` 环境变量指定） |
| 基准 HTML | 默认 `CourseOfTemptation-ModLoader-v0.8.5e-2.101.1.html`，可用 `--html` 覆盖 |
| 路线 D（可选） | `KittyEcosystem_Linux.v1.zip`（`--ecosystem-zip`），非 Linux 平台传入对应平台 zip |
| 共存测试 zip（仅 Tier 3 `--with-coexistence`） | 基准 HTML 同目录下的 `WhoIsHere-1.0.0.mod.zip` 与 `ModI18N-0.8.5e-chs-1.0.0.mod.zip` |

### 外部资源路径

仓库不内置 CoT 游戏资源与外部校验脚本，也不包含任何宿主机绝对路径。路径按以下优先级解析（见 `kp2ml/paths.py`）：

1. 专用环境变量：`KP2ML_COT_HTML`、`KP2ML_ECOSYSTEM_ZIP`、`KP2ML_COT_PACK`、`KP2ML_COT_SMOKE`、`KP2ML_KITTY_MODS_DIR`
2. `KP2ML_GAME_DIR`（指向包含 CoT 资源的根目录）
3. 自动探测：从项目根目录、当前工作目录逐级向上查找标准 CoT 目录布局（基准 HTML、`kitty-mods/`、`KittyEcosystem/`、`.agents/skills/...`）
4. 未找到时回退到项目根目录下的同名相对路径（缺资源时 CLI 会报错并提示设置哪个环境变量）

在任意位置 clone 后指定资源位置即可：

```bash
git clone git@github.com:XLWZ/kp2ml.git
cd kp2ml
# 方式一：指定资源根目录（含 HTML / kitty-mods / KittyEcosystem / .agents）
export KP2ML_GAME_DIR=/path/to/CoT
# 方式二：分别指定
export KP2ML_COT_HTML=/path/to/CourseOfTemptation-ModLoader-v0.8.5e-2.101.1.html
export KP2ML_COT_PACK=/path/to/cot_pack.py
```

若外部 `cot_pack.py` 不存在：`convert` 仍会生成 `.mod.zip`，但会输出跳过 strict 校验的警告；`verify --tier 1` 也会将该检查标记为跳过。设置 `KP2ML_COT_PACK`（或 `KP2ML_GAME_DIR`）即可启用外部校验。

无需 `pip install`。在项目根目录直接运行：

```bash
python3 -m kp2ml --help
python3 -m kp2ml analyze --help
python3 -m kp2ml convert --help
python3 -m kp2ml verify --help
```

（也可在任意目录 `PYTHONPATH=/path/to/kp2ml python3 -m kp2ml ...`。）

---

## 3. CLI 用法

### 3.1 `analyze` — 只读预检

```bash
python3 -m kp2ml analyze path/to/mods/
python3 -m kp2ml analyze a.mod b.kdiff --deps cm_dependencies.json --json
python3 -m kp2ml analyze a.mod --out report.md
python3 -m kp2ml analyze batch/ --out summary.json --strict
```

- 输入：一个或多个 `.mod` / `.kdiff` / `.patch` 文件，或目录（自动收集目录内这三种后缀的文件）。
- 输出：
  - `T1/T2/T3/BLOCKED` 分级计数、指令总数；
  - 路线 D 白名单可委派数（`routeD_eligible`）与黑名单命中明细（`blacklist_hits`）；
  - 版本漂移未命中锚点（`unmatched_anchors`：分类诊断含未匹配/缺失，或 T3/manual_t3 且无基准定位）；
  - 多输入时附带**合并装载视图**（JSON 字段 `combined`）：按 `--deps` / sidecar / `Priority` 拓扑排序后的指令集、合并后分级与跨 Mod 冲突（BL3，如多 Mod 同锚点且无法被 inner replacement 吸收）；
  - `--out PATH` 写入 Markdown 汇总报告（目录默认写 `migration-report.md`）；`--json` 打印或写入 JSON 汇总。
- 加密 `.mod`：单文件请求返回非零；批量扫描时标记为 `BLOCKED` 并继续，不崩溃。`--strict` 下任意 `BLOCKED`/解析错误均返回非零。

### 3.2 `convert` — 编译出 `.mod.zip`

```bash
# 单 mod
python3 -m kp2ml convert my.mod --out dist/
# 多 mod 拓扑合编（Phase 0 拓扑排序 + 跨 mod inner replacement）
python3 -m kp2ml convert pack_a.mod pack_b.mod pack_c.mod --out dist/ --name "Combined Pack" --version 1.2.0
# 启用受控路线 D
python3 -m kp2ml convert complex.mod --out dist/ --route-d --ecosystem-zip path/to/KittyEcosystem_Linux.v1.zip
```

- 输出（写入 `--out`）：
  - `<ModName>-v<Version>.mod.zip`（确定性 zip，根目录直出 `boot.json`）；
  - `migration-report.md`（逐条分级/行为差异/警告）；
  - 默认使用临时 staging；`--keep-dir` 时保留 `<slug>-staging/` 在 `--out` 中。
- 打包后用 `cot_pack.py --check-only --strict` 校验（`--no-strict` 关闭 strict）。
- `--route-d` 前先探测路线 D 可用性；不可用则告警并退回纯路线 C。
- `--name` / `--version` 覆盖 `boot.json` 的 `name` / `version`。
- 读取 `--deps` 作为 `cm_dependencies.json` / `[load_order]` 依赖配置。
- 退出码非零：输入为加密/无法解析、依赖解析失败、emit 错误、打包校验失败等。

### 3.3 `verify` — 三层验证

```bash
# 只跑 Tier 1（静态规范 + 语法）
python3 -m kp2ml verify dist/MyMod-v1.0.0.mod.zip --tier 1
# Tier 1 + Tier 2（runtime 单测 + 目标包 ASI/脚本检查）
python3 -m kp2ml verify dist/MyMod-v1.0.0.mod.zip --tier 2
# Tier 3：真实 CoT HTML 无头 Chromium 冒烟 + 生态共存
python3 -m kp2ml verify dist/MyMod-v1.0.0.mod.zip --tier 3 --with-coexistence \
  --expect-mod MyMod --assert "Boolean(window.MyMod && window.MyMod.version)"
# 全部（默认 --tier all）
python3 -m kp2ml verify dist/MyMod-v1.0.0.mod.zip --with-coexistence --expect-mod MyMod
```

- `<target>`：解包目录或 `.mod.zip`（zip 会安全解包到临时目录，拒绝路径穿越条目）。
- `--html PATH`：基准 HTML（默认 0.8.5e 文件；Tier 3 透传为 `--game`）。
- `--tier 1|2|3|all`：选择验证层（默认 `all`）。
- `--expect-mod NAME`（可重复）：Tier 3 期望加载的 mod 名；默认自动加入目标包的 `boot.json.name`。
- `--assert EXPR`（可重复）：Tier 3 额外断言表达式（在真实页面内求值）。
- `--with-coexistence`：Tier 3 依次注入 `WhoIsHere-1.0.0.mod.zip`、`ModI18N-0.8.5e-chs-1.0.0.mod.zip` 与目标包，并断言：
  - `WhoIsHere` / `ModI18N` / 目标 mod 均已加载；
  - `window.modI18N` 存在且 `window.modSC2DataManager.getLanguageManager().mainLanguage === 'zh'`（中文汉化未被破坏）；
  - `window.modLoaderGui.modLoadSwitch.isSafeModeOn()` 为 `false`（未进 SafeMode）；
  - 所有 `--expect-mod` 与 `--assert` 通过；零未捕获页面异常。
- `--smoke-timeout SEC`：Tier 3 超时（默认 180 秒）。

#### Tier 1 检查项（静态与打包规范）

1. `cot_pack.py --check-only --strict` 通过；
2. 包内文件（`boot.json` 及其声明的所有文件）**零 UTF-8 BOM**；
3. **零宿主机绝对路径泄漏**（`/home/`、`/Users/`、`/root/`、`C:\...` 等）；
4. `scriptFileList` 全部文件 `node --check` 通过（另附 `scriptFileList_inject_early` 语法检查）；
5. **`scriptFileList` 强制前导 `;`**：剥离前导空白/注释后首个代码 token 必须是 `;`（连 `var x = 1;` 也会失败，不依赖 `cot_pack.py` 仅针对 `(`/`[`/`` ` `` 的告警）；
6. **原版 75 JS / 11 CSS basename 冲突**：`scriptFileList` / `styleFileList` 任意条目的 basename 命中原版模块名即失败（`--html` 存在时实时读取 canonical 索引，否则使用内置缓存集）；
7. `scriptFileList_earlyload` / `scriptFileList_preload` 从字节 0 起即为 `(() => {` 或 `(async () => {`，且包裹为 `(async () => {return <content>\n})()` 后 `node --check` 通过；
8. 零禁用 Addon（`TweePrefixPostfixAddon`、`ModuleCssReplacer`）；
9. `TweeReplacer` 规则中零 `replace: ""`（falsy 陷阱）条目；
10. **`TweeReplacer` `findRegex` 语法校验**：所有 `findRegex`（含 `regexFlag`）批量交由 Node `new RegExp` 校验，非法正则（如 `findRegex: "["`）或非法 flag 即失败。

#### Tier 2（runtime 单测，Node 22+，零安装）

`tests/test_tier2_runtime.mjs` 使用 `node:vm` 隔离上下文 + 完整 mock（`window`、`document`、`jQuery/$`、SugarCube `State`/`Story`/`Save`/`Config`、`setup`、`modUtils`、`modSC2DataManager`，如环境已有 `jsdom` 亦可选用），覆盖：

1. **WhoIsHere ASI 拼接压测**：在无尾分号的 `window.who_is_here = function () { return "x" }\n` 之后拼接目标 `scriptFileList` 脚本执行；
2. **双重加载幂等**：同上下文执行两遍，Hook 不重复包装、`Save.onLoad.add` 不重复注册；
3. **多 Mod 链式 Hook + `around:` + 默认/解构/`...rest` 形参**：保留 `this`、参数与返回值，`around` 返回值不被吞、`after` 不死代码；
4. **KittyPatcher Hook 语义**：`before` 直接访问原函数形参名（如 `a`）；`after` 仅修改 `_result` 而不 `return` 也生效（`_result = _result + b`）；`around` 的 `orig.apply(this, arguments)` 收到真实调用实参，并支持 `_result` 预求值写法（`return _result + 1`）；`IfModLoaded [X-1.0.0.mod.zip]` 可匹配已加载的 boot 名 `X`；
5. **`kpMergeMissing` 安全合并**：只补缺失键、不覆盖已有键、抵御 `__proto__` 污染；`Insert Into Object` 覆盖已有键，而 `Merge Into Object` 保留已有键；
6. **`Save.onLoad.add` 旧存档兜底**：仅补缺失的 `$` 变量、不覆盖已有值、永不触碰 `setup.saveStateFields`；
7. **`preload` 的 `SC2DataInfo` / `updatePassageDataMany` / `JsPreloader` 包裹**：`add_tag`、`remove_tag`、`rename_passage`、`move_passage`（重写 `<<goto>>` / `[[link]]`）、`wrap_passage`、`clone_passage`、`delete_passage`、`replace_in_all_passages`（仅精确 tag 匹配）、`inject_passage`（含 `:`/`[`/`]` 的段落名）、`IfVersionAtLeast`（`v0.8.5e >= 0.8.0` 为真、`>= 99999.0.0` 为假），且 `scriptFileItems`/`styleFileItems` 永不被修改。

通过 Python 调用 `kp2ml.runtime_gen` 生成运行期脚本进行测试；`--mod-dir <dir>` 时额外对目标包 `scriptFileList`/`earlyload`/`preload` 做 ASI 与脚本执行压测。`verify --tier 2` 自动传入 `--mod-dir`。

#### Tier 3（真实宿主冒烟）

通过 `cot_smoke_check.mjs`（零依赖 CDP）把目标 zip（+ 可选共存 zip）注入未修改的 CoT ModLoader HTML，等待 `#passages .passage` 渲染，断言 `--expect-mod` 与 `--assert`、零未捕获异常。若目标为目录，verify 会先用 `cot_pack.py` 生成临时 zip。

---

## 4. 路线 D：8 类黑名单与 5 条强制净化规程

### 4.1 8 类硬性禁入黑名单（命中任一即禁入路线 D）

| 编号 | 类别 | 禁入根因 |
| :---: | :--- | :--- |
| BL1 | `Replace In All Passages` | C# v1.0.0 未实现，静默 0 修改却谎报成功（exit 0） |
| BL2 | `Merge Into Object` | C# 原样插入 `{` 后，不补尾逗号、不去重 → JS `SyntaxError` / 重复键 → SafeMode |
| BL3 | 多 Mod 同锚点 `Replace:`/`~~` 或同函数多重 `Hook` | C# 去重 last-wins 丢前序 Mod 并报负数 `Failed: -2/-1`；多重 Hook 落入 `return` 后死代码 + `_result` 未定义 + 路径泄漏 |
| BL4 | `Hook around:` 或含默认/解构/`...rest` 形参的 `Hook` | 无参 IIFE 吞返回值；朴素逗号拆分破坏函数签名并生成非法 JS |
| BL5 | 动态守卫与版本守卫（`IfModLoaded`、`IfVersionAtLeast`、跨 Mod `IfPassageExists` 等） | C# `IfVersionAtLeast` 对 `99999.0.0` 仍恒真；动态守卫离线被静态冻结 |
| BL6 | `Add StoryVar` 与 JS 结构注入（`Append/Insert Into Array`、`Insert Into Object`、`Add Events`、`Append Function/Variable to Class`） | C# 仍写 CoT 无效的 `setup.saveStateFields`；JS 结构差分为静态 JS 文本补丁，易被 `ModI18N` 破坏 |
| BL7 | 触碰 `<script id="script-sugarcube">` 或 `<head>` | T3 硬边界，ModLoader 无法运行期静改引擎脚本 |
| BL8 | `KittyEncode` 闭源加密 `.mod` | 闭源密钥硬阻断，无法解密转换 |

### 4.2 5 条强制净化规程（凡调用 C# Oracle 差分必须全部执行）

1. **干净原版基准**：每次沙盒运行都基于只读校验后的原版基准 HTML，禁止复用脏中间态或开启 C# 缓存。
2. **闭合标准输入**：子进程重定向 `< /dev/null`，防止交互提示阻塞 CI。
3. **绝不信任退出码**：C# 失败退出码恒为 0；必须联合校验 AST 预检结果与 `FailsPatchLog.txt`（出现任意失败/负数统计立即判败）。
4. **字节与隐私净化**：剥离输出首部 3 字节 UTF-8 BOM（`EF BB BF`），正则清除一切宿主机绝对路径泄漏。
5. **范围审计**：逐字节断言 `<tw-storydata` 之前与 `<script id="script-sugarcube">` 之后零字节改动，否则中止并报错。

另外：差分提取器须剥离 C# 写入 `#75: "worldgen.js"` 尾部与 `#11: "style.css"` 尾部的 `Add Javascript` / `Add CSS` 追加块，还原为独立命名空间文件。

---

## 5. ModLoader 护栏（kp2ml 发射端强制遵守）

1. **`scriptFileList` 前导 `;`**：`WhoIsHere-1.0.0` 的 `wihscript.js` 末尾缺分号，无前导 `;` 的 IIFE 会被 ASI 解析成函数调用并拉响 SafeMode。kp2ml 生成脚本一律前导 `;` + IIFE。
2. **`earlyload` / `preload` 字节 0 起始、严禁前导 `;` 或注释**：`JsPreloader` 直接包裹为 `(async () => {return ${content}\n})()`。必须顶格 `(() => {` 或 `(async () => {`，末尾自调用 `()`。
3. **唯一命名空间前缀**：严禁使用与边界 75 JS / 11 CSS 精确同名的 `scriptFileList` / `styleFileList` 路径（同路径跨 Mod `concatMerge`，精确同名覆盖原版且 `id:0` 被移至末尾）。
4. **静态删除用核心 `replacePatchList`（`to: ""`）**：不要依赖 Addon `ReplacePatcher`（`c.js` 校验短路 Bug）；`TweeReplacer` 用空捕获组正则 `(?:pattern)()` → `"$1"` 绕开 `replace: ""` falsy 陷阱。禁用死代码 Addon `TweePrefixPostfixAddon` 与 `ModuleCssReplacer`。
5. **`.twee` 段落名红线**：`ModZipReader.Twee2Passage` 禁止段落名含 `: " \ / [ ]`；命中的 `Add Passage` 自动降级为运行期 `updatePassageDataMany`（earlyload/preload）注入。`.twee` 内容须精确执行一次 HTML 实体反转义并剥离 `<e>` 标签。
6. **绝不触碰 `<script id="script-sugarcube">` 与 `<head>`**：归为 T3，写入报告人工重构。
7. **`ModI18N` 30 字节铁律**：严禁在 `earlyload` 之前修改原版 JS/CSS（`ModI18N` 对 JS/CSS 无 `indexOf` 回退，仅 `[-10, +30]` 窗口）；JS 逻辑优先运行期 Hook（`scriptFileList`），必须静态改原版 JS 时只用步骤 ⑧ 的 `boot.json.replacePatchList`（执行在 `ModI18N` 之后，锚点避免被汉化的文本）。
8. **旧存档兜底**：`Add StoryVar` / `Add Variable` 编译为 `StoryInit` 初始化 + `Save.onLoad.add` 幂等兜底（`if (State.variables.x === undefined) State.variables.x = default`），SC2 自动序列化全部 `$` 变量；彻底废弃 `setup.saveStateFields`，不碰 `Config.saves.tryDraftOnAutoSave`。
9. **`dependenceInfo` 不重排**：仅作声明与日志；强顺序依赖通过多 `.mod` 合编为单一 `.mod.zip`（构建期 Phase 0 拓扑）或运行期事件阶段（`earlyload` → `preload` → `:storyinit` → `:storyready`）解耦。
10. **运行期 Hook 语义修复**：`Hook before/after/around` 一律编译为标准链式包装函数 `function (...args) { ... }`，完整透传 `this`/`args`/返回值，支持无限层叠加与默认/解构/`...rest` 形参；`Merge Into Object` 编译为 `kpMergeMissing(target, patch)` 安全合并（不覆盖已有键、防 `__proto__` 污染）。

---

## 6. 三层验证与测试命令

```bash
# Tier 1：所有 Python 单元测试 + E2E（含 analyze 全量 kitty-mods、合成全功能 convert、加密拒绝）
python3 -m unittest discover -s tests -t . -p 'test_*.py' -v

# Tier 2：runtime 单测（自动调用 runtime_gen 生成脚本；可加 --mod-dir 压测目标包）
node tests/test_tier2_runtime.mjs
node tests/test_tier2_runtime.mjs --mod-dir dist/<slug>-staging

# Tier 3：真实宿主 + WhoIsHere + ModI18N 共存冒烟
python3 -m kp2ml verify dist/MyMod-v1.0.0.mod.zip --tier 3 --with-coexistence \
  --expect-mod MyMod --assert "Boolean(window.MyMod)"

# 一键测试脚本
python3 tests/run_all_tests.py           # Tier 1 + Tier 2
python3 tests/run_all_tests.py --tier3   # 追加 Tier 3（合成全功能 mod + 真实 kitty-mods，WhoIsHere + ModI18N 共存）
```

退出码：`0` 全部通过；非零表示存在失败（`verify` 输出逐项 `[ok]` / `[FAIL]` 与各层汇总）。

---

## 7. 目录结构

```
tools/kp2ml/
├── kp2ml/
│   ├── models.py        # 共享 IR、指令/守卫/分级/黑名单常量与数据类
│   ├── paths.py         # 外部 CoT 资源路径解析（环境变量 + 自动探测）
│   ├── canonical.py     # 基准 HTML 只读索引（75 JS / 11 CSS / 5562 Passage）
│   ├── parser.py        # .mod/.kdiff/.patch 超集解析器 + KittyEncode 拒绝
│   ├── deps.py          # Phase 0 依赖拓扑与跨 mod inner replacement
│   ├── classifier.py    # T1/T2/T3/BLOCKED 分级、路线 D 白名单/黑名单、迁移报告
│   ├── emitter.py       # 语义修复发射器（静态资产 + kp-runtime + boot.json）
│   ├── runtime_gen.py   # 运行期脚本生成（preload / script）
│   ├── route_d.py       # 路线 D C# Oracle 局部差分（受控）
│   ├── packager.py      # staging 目录写入 + 确定性 .mod.zip + cot_pack 校验
│   ├── cli.py           # analyze / convert / verify
│   └── __main__.py      # python3 -m kp2ml 入口
└── tests/
    ├── test_*.py        # Python 单元 / E2E（test_e2e_cli.py）
    ├── test_tier2_runtime.mjs
    └── run_all_tests.py
```

---

## 8. 许可证

本项目采用 **MIT + No Capture License（MITNC-1.1）**，全文见 [LICENSE](./LICENSE)。

- SPDX 标识符：`LicenseRef-MITNC-1.1`
- `NC` 指 **No Capture**，不是 NonCommercial：非排除方的商业使用、fork 与转售均不受限。
- 该许可证属于 **source-available**，并非 OSI 开源许可；被排除的 AI 实验机构及其关联方不获得授权。
- 复制或分发本项目时请保留 `LICENSE`、版权声明与 SPDX 标识符。

