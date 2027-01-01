# kp2ml

[![License: MITNC-1.1](https://img.shields.io/badge/License-MITNC--1.1-red.svg)](./LICENSE)

将 **KittyPatcher / KittyEcosystem v1** 补丁（`.mod` / `.kdiff` / `.patch`）转换为 **Course of Temptation ModLoader** 模组包（`.mod.zip`）的混合编译器。

**TL;DR**：`export KP2ML_COT_HTML=/path/to/CourseOfTemptation-ModLoader-v0.8.5e-2.101.1.html && python3 -m kp2ml convert my.mod --out dist/`，即可在 `dist/` 生成 `.mod.zip` 与 `migration-report.md`（预检用 `analyze`，验证用 `verify`）。

`kp2ml` 不机械复刻 KittyPatcher Python / C# 双端的历史缺陷，而是按指令设计意图执行**语义修复式转换**，并在输出目录生成 `migration-report.md`，逐条记录分级结果、行为差异与人工迁移提示。

> 设计规范见 [KittyPatcher-to-ModLoader-Feasibility-Report.md](./docs/KittyPatcher-to-ModLoader-Feasibility-Report.md)（v2.0 SSOT）。

---

## 核心特性

- **语义修复式编译**：以静态资产为主，动态守卫与段落元操作编译为随包附带的轻量运行期脚本（`kp-runtime`，数 KB 级），不覆盖原版 JS/CSS。
- **多 Mod 拓扑合编**：支持依据 `cm_dependencies.json`、sidecar、`Priority` 与文件序自动排序，并处理跨 Mod 的 inner replacement。
- **三层验证体系**：内置静态规范检查（Tier 1）、Node 运行期单测（Tier 2）与真实游戏 HTML 无头 Chromium 共存冒烟测试（Tier 3）。
- **明确的安全边界**：遇到 `KittyEncode` 闭源加密 `.mod` 直接标为 `BLOCKED` 并拒绝转换，不做逆向或破解。

## 目录

- [快速开始](#快速开始)
- [环境要求与外部资源](#环境要求与外部资源)
- [CLI 命令参考](#cli-命令参考)
  - [`analyze`（只读预检）](#analyze)
  - [`convert`（编译与打包）](#convert)
  - [`verify`（三层验证）](#verify)
- [编译模型与架构](#编译模型与架构)
- [开发测试](#开发测试)
- [项目结构](#项目结构)
- [许可证](#许可证)

---

## 快速开始

### 1. 获取源码

无需 `pip install`，克隆后即可直接以模块形式运行：

```bash
git clone git@github.com:XLWZ/kp2ml.git
cd kp2ml
python3 -m kp2ml --help
```

> 若在其他工作目录调用，可设置 `PYTHONPATH=/path/to/kp2ml python3 -m kp2ml ...`。

### 2. 指定游戏基准资源

将仓库放在标准 CoT 目录内会自动探测资源；否则通过环境变量指定即可：

```bash
# 方式一：指定 CoT 资源根目录（含基准 HTML、kitty-mods、KittyEcosystem 等）
export KP2ML_GAME_DIR=/path/to/CoT

# 方式二：按需单独指定
export KP2ML_COT_HTML=/path/to/CourseOfTemptation-ModLoader-v0.8.5e-2.101.1.html
export KP2ML_COT_PACK=/path/to/cot_pack.py
```

### 3. 三步完成迁移

```bash
# ① 预检：查看分级、冲突、黑名单命中与版本漂移锚点
python3 -m kp2ml analyze my.mod

# ② 编译：输出 .mod.zip 与 migration-report.md
python3 -m kp2ml convert my.mod --out dist/

# ③ 验证：静态检查 + 运行期测试（加 --tier 3 可跑真实宿主冒烟）
python3 -m kp2ml verify dist/MyMod-v1.0.0.mod.zip --tier 1
python3 -m kp2ml verify dist/MyMod-v1.0.0.mod.zip --tier 2
```

---

## 环境要求与外部资源

### 运行依赖

| 组件 | 要求 | 用途 |
| :--- | :--- | :--- |
| **Python** | 3.10+（仅标准库） | 编译器主体、Tier 1 验证与单元测试 |
| **基准 HTML** | 默认 `CourseOfTemptation-ModLoader-v0.8.5e-2.101.1.html` | 只读构建原版索引（可用 `--html` 覆盖） |
| **Node.js** | 22+ | Tier 1 语法/正则检查、Tier 2 运行期测试、Tier 3 冒烟脚本 |
| **Chromium** | `chromium` / `google-chrome`（或 `CHROMIUM` 环境变量） | 仅 Tier 3 真实页面冒烟测试 |
| **KittyEcosystem** | `KittyEcosystem_Linux.v1.zip`（非 Linux 传对应平台 zip） | 仅开启 `--route-d` 时可选使用 |
| **共存测试包** | 基准 HTML 同目录下的 `WhoIsHere-1.0.0.mod.zip` 与 `ModI18N-0.8.5e-chs-1.0.0.mod.zip` | 仅 Tier 3 `--with-coexistence` |

### 外部资源路径解析

本仓库不内置游戏文件与外部校验脚本，也不硬编码宿主机绝对路径。路径按以下优先级自动解析（实现见 [`kp2ml/paths.py`](./kp2ml/paths.py)）：

1. **专用环境变量**（见下表）
2. **`KP2ML_GAME_DIR`**：指向包含 CoT 资源的根目录
3. **向上自动探测**：从项目根目录与当前工作目录逐级向上查找标准 CoT 目录布局
4. **回退默认路径**：回退至项目根目录同名相对路径（资源缺失时 CLI 会给出具体环境变量提示）

| 环境变量 | 对应外部资源 |
| :--- | :--- |
| `KP2ML_GAME_DIR` | CoT 资源根目录（统一覆盖以下各项的探测根） |
| `KP2ML_COT_HTML` | 基准 ModLoader HTML 文件 |
| `KP2ML_ECOSYSTEM_ZIP` | 路线 D 使用的 `KittyEcosystem` zip |
| `KP2ML_COT_PACK` | 外部校验脚本 `cot_pack.py` |
| `KP2ML_COT_SMOKE` | Tier 3 冒烟脚本 `cot_smoke_check.mjs` |
| `KP2ML_KITTY_MODS_DIR` | 测试用 `kitty-mods/` 目录 |

> 若未配置外部 `cot_pack.py`，`convert` 仍会正常产出 `.mod.zip` 并给出跳过 strict 校验的提示，`verify --tier 1` 也会将该项标记为跳过。配置 `KP2ML_COT_PACK` 或 `KP2ML_GAME_DIR` 即可启用。

---

## CLI 命令参考

通用参数：`python3 -m kp2ml --version` / `python3 -m kp2ml <subcommand> --help`。

### `analyze`

扫描单个或多个 `.mod` / `.kdiff` / `.patch` 文件（或目录），输出迁移可行性评估，不修改任何文件。

```bash
# 扫描整个目录
python3 -m kp2ml analyze path/to/mods/

# 多 Mod 联合预检并输出 JSON
python3 -m kp2ml analyze a.mod b.kdiff --deps cm_dependencies.json --json

# 导出 Markdown 报告 / 严格模式（CI 用）
python3 -m kp2ml analyze a.mod --out report.md
python3 -m kp2ml analyze batch/ --out summary.json --strict
```

| 参数 | 说明 |
| :--- | :--- |
| `inputs...` | 一个或多个 `.mod` / `.kdiff` / `.patch` 文件或目录（自动收集目录内三种后缀） |
| `--html PATH` | 指定基准 ModLoader HTML |
| `--deps PATH` | 指定 `cm_dependencies.json` 或 `[load_order]` 依赖配置 |
| `--out PATH` | 输出报告文件；传入目录时默认写入 `migration-report.md`（配合 `--json` 写 `summary.json`） |
| `--json` | 以 JSON 格式打印或写入汇总结果（`--out *.json` 会自动启用） |
| `--strict` | 任意输入出现 `BLOCKED` 或解析错误时返回非零退出码 |

**报告内容**：
- 各 Mod 的 `T1 / T2 / T3 / BLOCKED` 分级计数与指令总数；
- 路线 D 白名单可委派数（`routeD_eligible`）及黑名单命中明细（`blacklist_hits`）；
- 版本漂移未命中锚点（`unmatched_anchors`）；
- 多输入时额外输出**合并装载视图**（JSON 字段 `combined`），展示拓扑排序顺序与跨 Mod 冲突（BL3）；
- 加密 `.mod`：单文件请求返回非零；批量扫描时标记为 `BLOCKED` 并继续扫描其余文件。

---

### `convert`

将一个或多个 KittyPatcher 补丁编译为确定性的 `.mod.zip`，并生成 `migration-report.md`。

```bash
# 编译单个 Mod
python3 -m kp2ml convert my.mod --out dist/

# 多 Mod 拓扑合编（自动排序 + 跨 Mod inner replacement）
python3 -m kp2ml convert pack_a.mod pack_b.mod --out dist/ \
  --name "Combined Pack" --version 1.2.0

# 显式启用受控路线 D 协处理器
python3 -m kp2ml convert complex.mod --out dist/ \
  --route-d --ecosystem-zip path/to/KittyEcosystem_Linux.v1.zip
```

| 参数 | 说明 |
| :--- | :--- |
| `inputs...` | 一个或多个 `.mod` / `.kdiff` / `.patch` 文件或目录 |
| `--out DIR` | **必填**，产物输出目录 |
| `--html PATH` | 指定基准 ModLoader HTML |
| `--deps PATH` | 指定 `cm_dependencies.json` 或 `[load_order]` 依赖配置 |
| `--name NAME` | 覆盖 `boot.json` 中的 `name` |
| `--version VER` | 覆盖 `boot.json` 中的 `version` |
| `--route-d` | 启用受控路线 D 协处理器（若 C# Oracle 不可用则告警并自动回退纯路线 C） |
| `--ecosystem-zip PATH` | 指定 `KittyEcosystem` zip 路径 |
| `--no-strict` | 关闭打包后的 `cot_pack.py --check-only --strict` 校验 |
| `--keep-dir` | 在 `--out` 下保留解包形态的 `<slug>-staging/` 目录 |

**输出产物**：
- `<ModName>-v<Version>.mod.zip`：确定性 zip（固定时间戳、UTF-8 无 BOM、LF 换行，根目录直出 `boot.json`）。
- `migration-report.md`：逐条记录指令分级、语义修复差异与需要人工处理的 T3 项。
- 遇到加密文件、解析失败、依赖错误、emit 错误或 strict 打包校验失败时返回非零退出码。

---

### `verify`

对解包目录或 `.mod.zip`（安全解包到临时目录，拒绝路径穿越）执行分层验证，退出码 `0` 表示全部通过。

```bash
# Tier 1：静态规范、语法与正则检查
python3 -m kp2ml verify dist/MyMod-v1.0.0.mod.zip --tier 1

# Tier 2：运行期单元测试 + 目标包 ASI / 脚本压测
python3 -m kp2ml verify dist/MyMod-v1.0.0.mod.zip --tier 2

# Tier 3：真实 CoT HTML 无头 Chromium 冒烟 + 生态共存验证
python3 -m kp2ml verify dist/MyMod-v1.0.0.mod.zip --tier 3 --with-coexistence \
  --expect-mod MyMod --assert "Boolean(window.MyMod && window.MyMod.version)"

# 运行全部三层（默认 --tier all）
python3 -m kp2ml verify dist/MyMod-v1.0.0.mod.zip --with-coexistence --expect-mod MyMod
```

| 参数 | 说明 |
| :--- | :--- |
| `target` | 待验证的 Mod 目录或 `.mod.zip` 文件 |
| `--tier 1\|2\|3\|all` | 选择验证层（默认 `all`） |
| `--html PATH` | 基准 HTML（Tier 1 实时读取原版索引，Tier 3 透传给 `--game`） |
| `--with-coexistence` | Tier 3 依次注入 `WhoIsHere`、`ModI18N` 与目标包，验证生态共存与中文汉化正常 |
| `--expect-mod NAME` | Tier 3 期望加载的 Mod 名称（可重复；默认自动加入目标包的 `boot.json.name`） |
| `--assert EXPR` | Tier 3 在页面上下文求值的 JS 断言表达式（可重复） |
| `--smoke-timeout SEC` | Tier 3 超时秒数（默认 `180`） |

#### 三层验证概览

| 层级 | 验证目标 | 核心手段 |
| :--- | :--- | :--- |
| **Tier 1** | 打包规范、语法与护栏 | `cot_pack --strict`、UTF-8 无 BOM、无路径泄漏、前导 `;`、原版重名冲突、`earlyload/preload` IIFE、`findRegex` 校验等 10 项检查 |
| **Tier 2** | 运行期语义与 ASI 抗性 | Node 22+ `node:vm` 沙盒（`tests/test_tier2_runtime.mjs`），覆盖 ASI 拼接、幂等加载、链式 Hook、`kpMergeMissing`、旧存档兜底与 `preload` 元操作 |
| **Tier 3** | 真实宿主运行与共存 | `cot_smoke_check.mjs`（零依赖 CDP）启动无头 Chromium 注入真实 HTML，等待 `#passages .passage` 渲染并校验断言与零未捕获异常 |

<details>
<summary>展开查看：Tier 1 完整检查清单（10 项）</summary>

1. `cot_pack.py --check-only --strict` 校验通过（未配置脚本时跳过）。
2. 包内 `boot.json` 及声明文件**零 UTF-8 BOM**。
3. **零宿主机绝对路径泄漏**（如 `/home/`、`/Users/`、`/root/`、`C:\...`）。
4. `scriptFileList` 及 `scriptFileList_inject_early` 全部文件通过 `node --check`。
5. **`scriptFileList` 强制前导 `;`**：去除前导空白与注释后的首个代码 token 必须为 `;`（防范上游脚本缺尾分号触发 ASI 事故）。
6. **原版 75 JS / 11 CSS basename 零冲突**：`scriptFileList` / `styleFileList` 任一条目 basename 命中原版模块名即失败（`--html` 存在时实时读取 canonical 索引，否则使用内置缓存集）。
7. `scriptFileList_earlyload` / `scriptFileList_preload` 从字节 0 起为 `(() => {` 或 `(async () => {`，且包裹为 `(async () => {return <content>\n})()` 后通过 `node --check`。
8. 零禁用 Addon（`TweePrefixPostfixAddon`、`ModuleCssReplacer`）。
9. `TweeReplacer` 规则中零 `replace: ""`（falsy 陷阱）条目。
10. `TweeReplacer` 所有 `findRegex` 与 `regexFlag` 批量交由 Node `new RegExp` 校验合法性。

</details>

<details>
<summary>展开查看：Tier 2 运行期测试覆盖项与 Tier 3 共存断言</summary>

**Tier 2（`tests/test_tier2_runtime.mjs`，内置完整 SugarCube / ModLoader Mock，可选用 `jsdom`）**：
1. **WhoIsHere ASI 拼接压测**：在无尾分号的 `window.who_is_here = function () { return "x" }\n` 后直接拼接目标 `scriptFileList` 执行。
2. **双重加载幂等**：同上下文执行两遍，Hook 不重复包装、`Save.onLoad.add` 不重复注册。
3. **多 Mod 链式 Hook**：覆盖 `around:` 与默认/解构/`...rest` 形参，完整保留 `this`、参数与返回值，`after` 不产生死代码。
4. **KittyPatcher Hook 语义**：`before` 直接访问原形参名；`after` 仅修改 `_result` 不 `return` 同样生效；`around` 支持 `orig.apply(this, arguments)` 与 `_result` 预求值；`IfModLoaded [X-1.0.0.mod.zip]` 可匹配 boot 名 `X`。
5. **`kpMergeMissing` 安全合并**：只补缺失键、不覆盖已有键、抵御 `__proto__` 污染；区分 `Insert Into Object`（覆盖）与 `Merge Into Object`（保留）。
6. **`Save.onLoad.add` 旧存档兜底**：仅补缺失 `$` 变量、不覆盖已有值、永不触碰 `setup.saveStateFields`。
7. **`preload` 元操作**：覆盖 `add_tag`、`remove_tag`、`rename_passage`、`move_passage`（含 `<<goto>>`/`[[link]]` 重写）、`wrap_passage`、`clone_passage`、`delete_passage`、`replace_in_all_passages`（精确 tag 匹配）、`inject_passage`（含 `:`/`[`/`]` 段落名）、`IfVersionAtLeast`，且绝不修改 `scriptFileItems`/`styleFileItems`。

**Tier 3 `--with-coexistence` 额外断言**：
- `WhoIsHere`、`ModI18N` 与目标 Mod 均成功加载；
- `window.modI18N` 存在且 `window.modSC2DataManager.getLanguageManager().mainLanguage === 'zh'`（中文汉化未被破坏）；
- `window.modLoaderGui.modLoadSwitch.isSafeModeOn()` 为 `false`（未触发 SafeMode）；
- 所有 `--expect-mod`、`--assert` 通过且零未捕获页面异常。

</details>

---

## 编译模型与架构

### 编译流水线

```text
  .mod / .kdiff / .patch
            │
            ▼
   [1] parser          35 指令 + Legacy ~~/~ + 13 守卫超集解析（拦截 KittyEncode）
            │
            ▼
   [2] deps            Phase 0 拓扑排序（cm_dependencies / sidecar / Priority / 文件序）
                       + 跨 Mod inner replacement
            │
            ▼
   [3] classifier      基于基准 HTML 索引（75 JS / 11 CSS / 5562 Passage）分级
                       并判定路线 D 白名单 / 黑名单门禁
            │
            ├── T1 静态资产 ────► boot.json (script / style / twee / replacePatchList)
            ├── T2 动态/元操作 ──► 轻量 kp-runtime (earlyload / preload / scriptFileList)
            ├── T3 引擎高危项 ───► 写入 migration-report.md（人工重构）
            └── [可选 --route-d] ► 路线 D C# Oracle 局部差分 ──► 5 条强制净化规程
            │
            ▼
   [4] emitter & packager   生成 EmittedPackage ─► 确定性 .mod.zip ─► cot_pack --strict
```

### 指令分级（Tier）

| 分级 | 含义 | 处理方式 |
| :---: | :--- | :--- |
| **T1** | 静态可确定转换的资产与文本补丁 | 直接输出至 `boot.json` 对应清单（`scriptFileList` / `styleFileList` / `tweeFileList` / `replacePatchList`） |
| **T2** | 动态守卫（如 `IfModLoaded`、`IfPassageHasTag`）与段落元操作（如 `Add/Remove Tag`、`Rename`/`Move`/`Wrap`/`Clone`、`Replace In All Passages`） | 编译为随包附带的轻量运行期脚本（`kp-runtime`） |
| **T3** | 触碰引擎核心或高危边界（如 `<script id="script-sugarcube">`、`<head>`） | 不自动直译，详细记录于 `migration-report.md` 供人工重构 |
| **BLOCKED** | 无法转换的硬阻断项（如 `KittyEncode` 闭源加密 `.mod`） | 明确阻断并报错，绝不尝试逆向或破解 |

### 路线 C（主干）与路线 D（受控协处理器）

- **路线 C（默认主干）**：全程由 `kp2ml` 原生解析并做语义修复发射，覆盖绝大多数指令、全部动态守卫与多 Mod 合编，且零原版 JS/CSS 覆盖。
- **路线 D（可选受控协处理器）**：仅在显式传入 `--route-d` 且 C# `KittyEcosystem v1` 二进制可用时，针对**单 Mod、无动态守卫、无冲突**的白名单 Phase 1/2 复杂文本锚点执行局部差分；命中任意黑名单项一律禁入并由路线 C 接管。

> **重要**：路线 D 仅作为受控辅助差分器，**严禁**将其当作 100% 保真的主编译器或采用“D 主 C 辅”模式。

<details>
<summary>展开查看：路线 D 的 8 类硬性禁入黑名单（BL1–BL8）与 5 条强制净化规程</summary>

#### 8 类硬性禁入黑名单

| 编号 | 禁入类别 | 根因 |
| :---: | :--- | :--- |
| **BL1** | `Replace In All Passages` | C# v1.0.0 未实现，静默 0 修改却谎报成功（exit 0） |
| **BL2** | `Merge Into Object` | C# 原样插入 `{` 后，不补尾逗号、不去重 → JS `SyntaxError` / 重复键 → SafeMode |
| **BL3** | 多 Mod 同锚点 `Replace:`/`~~` 或同函数多重 `Hook` | C# 去重 last-wins 丢前序 Mod 并报负数 `Failed: -2/-1`；多重 Hook 落入 `return` 后死代码 + `_result` 未定义 + 路径泄漏 |
| **BL4** | `Hook around:` 或含默认/解构/`...rest` 形参的 `Hook` | 无参 IIFE 吞返回值；朴素逗号拆分破坏函数签名并生成非法 JS |
| **BL5** | 动态守卫与版本守卫（`IfModLoaded`、`IfVersionAtLeast`、跨 Mod `IfPassageExists` 等） | C# `IfVersionAtLeast` 对 `99999.0.0` 仍恒真；动态守卫离线会被静态冻结 |
| **BL6** | `Add StoryVar` 与 JS 结构注入（`Append/Insert Into Array`、`Insert Into Object`、`Add Events`、`Append Function/Variable to Class`） | C# 仍写 CoT 无效的 `setup.saveStateFields`；静态 JS 文本补丁易被 `ModI18N` 破坏 |
| **BL7** | 触碰 `<script id="script-sugarcube">` 或 `<head>` | T3 硬边界，ModLoader 无法运行期静改引擎脚本 |
| **BL8** | `KittyEncode` 闭源加密 `.mod` | 闭源密钥硬阻断，无法解密转换 |

#### 5 条强制净化规程（调用 C# Oracle 差分时全部执行）

1. **干净原版基准**：每次沙盒运行都基于只读校验后的原版 HTML，禁止复用脏中间态或开启 C# 缓存。
2. **闭合标准输入**：子进程重定向 `< /dev/null`，避免交互提示阻塞自动化流程。
3. **绝不信任退出码**：C# 失败退出码恒为 `0`，必须联合校验 AST 预检结果与 `FailsPatchLog.txt`（出现任意失败或负数统计立即判败）。
4. **字节与隐私净化**：剥离首部 3 字节 UTF-8 BOM（`EF BB BF`），正则清除一切宿主机绝对路径泄漏。
5. **范围审计**：逐字节断言 `<tw-storydata` 之前与 `<script id="script-sugarcube">` 之后零字节改动，否则中止报错。

此外，差分提取器会自动剥离 C# 追加至 `#75: "worldgen.js"` 与 `#11: "style.css"` 尾部的 `Add Javascript` / `Add CSS` 代码块，还原为独立命名空间文件。

</details>

<details>
<summary>展开查看：ModLoader 发射端安全护栏（10 项核心约束）</summary>

1. **`scriptFileList` 强制前导 `;`**：`WhoIsHere-1.0.0` 的 `wihscript.js` 末尾缺分号，无前导 `;` 的 IIFE 会被 ASI 解析成函数调用并触发 SafeMode；生成脚本一律前导 `;` + IIFE。
2. **`earlyload` / `preload` 字节 0 顶格起始**：`JsPreloader` 将内容直接包裹为 `(async () => {return ${content}\n})()`，因此严禁前导 `;` 或注释，必须以 `(() => {` 或 `(async () => {` 顶格开头并末尾自调用 `()`。
3. **唯一命名空间前缀**：严禁与原版 75 JS / 11 CSS 精确重名（跨 Mod 同路径会 `concatMerge`，与原版精确重名会覆盖原版并将 `id:0` 移至末尾）。
4. **静态删除走核心 `replacePatchList`**：静态删除使用核心 `replacePatchList`（`to: ""`），不依赖存在 `c.js` 校验短路缺陷的 Addon `ReplacePatcher`；`TweeReplacer` 用 `(?:pattern)()` → `"$1"` 规避 `replace: ""` falsy 陷阱；禁用死代码 Addon `TweePrefixPostfixAddon` 与 `ModuleCssReplacer`。
5. **`.twee` 段落名红线**：`ModZipReader.Twee2Passage` 禁止段落名包含 `: " \ / [ ]`；命中的 `Add Passage` 自动降级为运行期 `updatePassageDataMany` 注入；`.twee` 内容精确执行一次 HTML 实体反转义并剥离 `<e>` 标签。
6. **绝不触碰引擎核心**：`<script id="script-sugarcube">` 与 `<head>` 统一归入 T3 人工迁移报告。
7. **`ModI18N` 30 字节窗口铁律**：严禁在 `earlyload` 之前静态改动原版 JS/CSS（`ModI18N` 对 JS/CSS 无 `indexOf` 回退，仅匹配 `[-10, +30]` 窗口）；JS 逻辑优先使用运行期 Hook，必须静态改原版 JS 时仅用步骤 ⑧ 的 `boot.json.replacePatchList`（在 `ModI18N` 之后执行，且锚点避开汉化文本）。
8. **旧存档兜底**：`Add StoryVar` / `Add Variable` 编译为 `StoryInit` 初始化 + `Save.onLoad.add` 幂等兜底，依赖 SC2 自动序列化 `$` 变量；彻底废弃 `setup.saveStateFields`，不碰 `Config.saves.tryDraftOnAutoSave`。
9. **`dependenceInfo` 不保证重排**：仅作声明与日志；强顺序依赖通过多 `.mod` 合编（构建期 Phase 0 拓扑）或运行期事件阶段（`earlyload` → `preload` → `:storyinit` → `:storyready`）解耦。
10. **运行期 Hook 与对象合并语义修复**：`Hook before/after/around` 编译为标准链式包装函数 `function (...args) { ... }`，透传 `this`/`args`/返回值并兼容复杂形参；`Merge Into Object` 编译为 `kpMergeMissing(target, patch)`，不覆盖已有键并防御 `__proto__` 污染。

</details>

---

## 开发测试

运行仓库自带的测试套件（退出码 `0` 表示全部通过）：

```bash
# 一键运行 Tier 1 + Tier 2
python3 tests/run_all_tests.py

# 追加 Tier 3（合成全功能 Mod + 真实 kitty-mods，WhoIsHere + ModI18N 共存）
python3 tests/run_all_tests.py --tier3
```

也可按层单独运行：

```bash
# 仅 Python 单元测试与 CLI E2E
python3 -m unittest discover -s tests -t . -p 'test_*.py' -v

# 仅 Tier 2 Node 运行期测试（可加 --mod-dir 压测指定解包目录）
node tests/test_tier2_runtime.mjs
node tests/test_tier2_runtime.mjs --mod-dir dist/<slug>-staging
```

---

## 项目结构

```text
kp2ml/
├── docs/
│   └── KittyPatcher-to-ModLoader-Feasibility-Report.md  # 设计依据（v2.0 SSOT）
├── kp2ml/
│   ├── __main__.py      # python3 -m kp2ml 入口
│   ├── cli.py           # analyze / convert / verify 子命令
│   ├── models.py        # 共享 IR、指令/守卫/分级/黑名单常量与数据类
│   ├── paths.py         # 外部 CoT 资源路径解析（环境变量 + 自动探测）
│   ├── canonical.py     # 基准 HTML 只读索引（75 JS / 11 CSS / 5562 Passage）
│   ├── parser.py        # .mod/.kdiff/.patch 超集解析器 + KittyEncode 拒绝
│   ├── deps.py          # Phase 0 依赖拓扑与跨 Mod inner replacement
│   ├── classifier.py    # T1/T2/T3/BLOCKED 分级、路线 D 门禁与迁移报告生成
│   ├── emitter.py       # 语义修复发射器（静态资产 + kp-runtime + boot.json）
│   ├── runtime_gen.py   # 运行期脚本生成（preload / script）
│   ├── route_d.py       # 路线 D C# Oracle 局部差分（受控）
│   └── packager.py      # staging 写入 + 确定性 .mod.zip + cot_pack 校验
├── tests/
│   ├── test_*.py               # Python 单元与 CLI E2E 测试
│   ├── test_tier2_runtime.mjs  # Tier 2 运行期测试套件（Node 22+）
│   └── run_all_tests.py        # 一键分层测试入口
├── LICENSE
└── README.md
```

---

## 许可证

本项目采用 **MIT + No Capture License（MITNC-1.1）**，完整条款见 [LICENSE](./LICENSE)。

- **SPDX 标识符**：`LicenseRef-MITNC-1.1`
- **关于 `NC`**：指 **No Capture**（而非 NonCommercial）；非排除方的商业使用、fork 与转售均不受限。
- **许可性质**：属于 **source-available**（非 OSI 开源许可），被排除的 AI 实验机构及其关联方不获得授权。
- **分发要求**：复制或分发本项目时请保留 `LICENSE`、版权声明与 SPDX 标识符。
