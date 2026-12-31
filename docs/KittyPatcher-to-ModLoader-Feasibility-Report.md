# KittyPatcher / KittyEcosystem v1 转换至 CoT ModLoader 可行性技术研究报告

> **文档状态**：v2.0 定稿（SSOT，已通过源码级与 C# 沙盒双端独立验收）  
> **研究基准**：
> - **KittyPatcher (Python)**：`KittyPatcher v0.1.5c.py`（548 行）、`KittyPatcher_v0.7.1.py`（6,282 行）、`KittyPatcher_v0.7.6.py`（7,312 行）、`KittyToolingCommon.py`（v0.7.1 1,161 行 / v0.7.2，仅 3 行差异：L3 `v0.7.1 -> v0.7.2`、L16 `__version__ = "0.7.2"`、L603 `MAX_REGEX_CACHE = 4000`）
> - **KittyEcosystem v1 (C# v1.0.0)**：Linux / Windows / macOS 三平台跨平台原生 8 工具（`KittyPatcher`、`KittyToolbench`、`KittyValidate`、`KittyScaffold`、`KittyDiffAssist`、`KittyModConverter`、`KittyPort`、新增 `KittyTest`；Windows 包另附 `KittyPatcher_v0.7.6.py` 与 `KittyToolingCommon.py`）、`kittypatcher_complexity.html`、`README_for_Ecosystem.md`、`KittyPatcher_v0.7.6 Guide G/M.pdf`（实为 v0.7.4 正文套壳）
> - **CoT ModLoader**：`CourseOfTemptation-ModLoader-v0.8.5e-2.101.1.html`（31,058,527 字节）、`CoT-ModLoader-v0.8.5e-2.101.1.apk`（SugarCube `2.36.1`、ModLoader `v2.101.1`、游戏版本 `v0.8.5e`）
> - **生态实测样本**：`ModI18N-0.8.5e-chs-1.0.0.mod.zip`、`WhoIsHere-1.0.0.mod.zip`、`CoT-PregnancyCheat`、`CoT-PregnancyOverhaul`、`CoT-PRNG_Cheat`

---

## 第 1 章：执行摘要与核心结论

### 1.1 核心结论：`KittyEcosystem v1` 下的“是否可能”与相对 `v0.7.1` 的真实变化

将基于 **KittyPatcher（`v0.1.5c → v0.7.1 → v0.7.6`）** 及最新 **`KittyEcosystem v1`（C# v1.0.0）** 生态的 `.mod` / `.kdiff` / `.patch` 转换为 **CoT ModLoader（`.mod.zip`）** 标准包，**在技术上完全可行，但依然不存在 100% 纯静态无损的一一映射**。

针对社区最关心的核心问题——**“新的 `KittyEcosystem v1`（C# 原生重写）框架下，可行性边界相比 `v0.7.1` 发生了什么变化？”**——经源码级与 31 MB 真实宿主沙盒双端实证，必须清晰区分以下两个层面：

1. **0 改变的底层范式与硬阻断边界**：
   - `KittyEcosystem v1` 虽以 C# 重写全部工具，但**并未改变“离线整包 HTML 静态重写”的底层范式**；指令集仍严格停留在 **35 条指令 + Legacy `~~/~` + 13 种条件守卫**（无新增指令、守卫或修饰符）。
   - 因此，**T1 / T2 / T3 可行性分级边界、`<script id="script-sugarcube">` 引擎核心不可静改限制，以及 `KittyEncode` 闭源加密 `.mod` 的硬阻断边界均 0 改变**。
2. **实质性降低的工程摩擦与新暴露的双端隐患**：
   - **正面工程收益**：三平台原生 C# 工具链彻底消除了 Python / BeautifulSoup4（BS4）运行环境依赖，单 `StringBuilder` 管线将峰值内存由 Python 的 4–5x 降至 ~2x，31 MB 基准 HTML 冷跑仅 `1.54s~1.73s`，且摆脱了 BS4 全量重序列化引发的 HTML 实体改写污染（未触碰模块与段落 100% 逐字节原样）；同时官方终于补齐了 `KittyTest` 原生二进制。这使**局部文本差分提取与辅助验证的工程摩擦显著降低**。
   - **反面实测隐患**：`v0.7.6 (Python)` 与 `C# v1.0.0` 不仅未根治多处高危缺陷，反而引入了严重的**静默吞失败与 Python / C# / 文档三方行为分裂**（如 `mod_list` 同锚点双端失效且 C# 报负数 `Failed: -2/-1`、多 Mod `Hook` `return` 后死代码、`Replace In All Passages` C# 未实现却静默报 `Failed: 0` 而 Python 截断破坏 HTML、`Clone Passage` 三方语法互不兼容、`Merge Into Object` C# 不补逗号不去重、`IfVersionAtLeast` 双端恒真、C# 失败退出码恒为 `0` 且泄漏宿主机绝对路径）。

综合上述实证，不同源 Mod 场景的分层定性结论如下：

| 场景类别 | 可行性结论 | 转换方式与工程成本 | 核心前提 / 阻断因素 |
| :--- | :---: | :--- | :--- |
| **明文常规 / 独立 `.mod`**（新增段落、JS/CSS/事件、常规文本/正则替换、函数 Hook） | **完全可行（T1）** | 自动化静态编译（路线 C 静态子集 / 路线 A）直出 `.mod.zip`，零运行时桥接依赖 | 需提供原始明文 `.mod` 及目标版本基准 HTML |
| **明文复杂 / 生态联动 `.mod`**（含跨 Mod 守卫 `IfModLoaded`、批量段落重写、结构级 JS 注入、类/数组/对象深改、复杂 Phase 1/2 文本锚点） | **有条件可行（T2）** | **混合编译（路线 C 主干 + 路线 D 受控差分协处理器）**：静态为主 + 轻量 `earlyload` / 运行时 Hook 承载动态逻辑 | 须规避 `ModI18N` 的 JS 30 字节偏移陷阱、ModLoader 依赖无排序缺陷及路线 D 的 8 类黑名单 |
| **触碰引擎核心或结构级重写 `.mod`**（修改 `<script id="script-sugarcube">` 或 `<head>`、依赖全量 DOM 重排） | **需人工重构（T3）** | 不可自动直译，须改写为 SugarCube 运行时 API / 事件监听范式 | `<script id="script-sugarcube">` 在 ModLoader 初始化前已解析执行 |
| **`KittyEncode` 闭源加密 `.mod`**（Embedded-key / Patcher-keyed） | **硬阻断（不可行）** | **无法转换** | 依赖未随公开源码分发的 `kitty_encode.py`（见第 6.1 节） |

### 1.2 首选推荐架构

综合性能、移动端（APK WebView）内存安全、`ModI18N` 汉化兼容性、双端缺陷免疫与长期可维护性，本报告确立以下架构选型：

1. **唯一推荐主干编译器 —「路线 C（离线静态编译为主 + 轻量运行时桥接混合架构）」**：
   - 对 85%+ 的常规/独立指令（新增段落/JS/CSS/事件、JS 运行期 Hook、数组/对象注入、静态删改）走零运行时依赖的静态编译路径（即路线 A 子集），确保 `ModI18N` 汉化完好与低内存开销；
   - 仅将动态守卫（`IfModLoaded`、`IfPassageHasTag` 等）与跨 Mod 段落结构操作（`Add/Remove Tag`、`Rename`/`Move`/`Wrap`）下沉至轻量 `earlyload` / `scriptFileList` 脚本执行。
2. **受控协处理器 —「路线 D（C# 原生二进制 Oracle 局部差分协处理器）」**：
   - **严禁将路线 D 定位为“100% 保真主编译器”或“D 主 C 辅”**！因 C# v1.0.0 存在 `Replace In All Passages` 静默失灵、`Merge Into Object` 语法破坏、多 Mod 冲突丢补丁、多重 `Hook` 死代码、绝对路径泄漏与恒 `0` 退出码等硬伤，直接以其产出作为主编译器必将把破坏性 Bug 烤入 `.mod.zip`。
   - 路线 D 必须严格降级为**路线 C 内部受 AST 白名单门禁管控的 Phase 1/2 复杂文本锚点差分协处理器与交叉验证器（C 为主干、D 为受控子程序）**，命中 8 类硬性黑名单时一律禁入，输出必须经强制净化规程（去 BOM、去路径、剥离尾部追加块、范围审计）。
3. **不推荐「路线 B（纯浏览器端 KittyBridge 运行时解释器）」作为默认通用方案**：虽能在浏览器内动态解释 `.mod`，但存在 `ModI18N` JS 偏移雪崩（插入 >30 字节即摧毁该文件后续全部汉化）、移动端 31 MB 字符串反复拷贝 OOM、缺乏依赖拓扑排序、无法处理加密 `.mod` 四大结构性硬伤。

> **关键工程提醒（双端语义修复式转换）**：不仅 `KittyPatcher v0.7.1`，后续的 **`v0.7.6 (Python)` 与 `KittyEcosystem v1 (C# v1.0.0)` 均存在大量未修复崩溃、静默吞失败、死代码与三方语法分裂**（详见第 2.4 节）。转换器**绝不可盲目复刻任一版本的 Bug**，必须以指令设计意图为准执行「语义修复式转换」，并在转换报告中逐条标注行为差异。

---

## 第 2 章：KittyPatcher / KittyEcosystem v1 框架全貌与演进剖析

### 2.1 版本演进脉络（`v0.1.5c → v0.7.1 → v0.7.6 (Python) → KittyEcosystem v1 (C# v1.0.0)`）

KittyPatcher 及其演进形态 `KittyEcosystem v1` 的本质始终是**离线、面向单一编译后 HTML 文件（~31 MB）的多阶段静态重写工具**。其完整演进历程如下：

| 版本阶段 | 代表文件与规模 | 核心机制与能力演进 |
| :--- | :--- | :--- |
| **v0.1.5c** | `KittyPatcher v0.1.5c.py`（548 行） | 原地覆写 `CourseOfTemptation.html`（首次复制至 `mods/logs/backup/`，后续先恢复再打补丁）；仅支持 legacy `~~`/`~`、`Replace:`/`With:`；`Add Passage:` 与 `Add Javascript:` 通过 `pre_proc` 改写为针对 `</tw-storydata>` 和 `</script><tw-passagedata` 的特殊替换；支持 `<e>`/`</e>` 块转义与 `[to]` 通配；按文件名小写排序；无 Guard、依赖图、冲突检测与加密。 |
| **v0.5.3 ~ v0.6.0** | 历史演进版（据源码注释与 Guide M） | `v0.5.3` 引入基础守卫（`IfModLoaded`、`IfPassageExists`、`IfFunctionExists`）、`pid="auto"`、`Add Passage` 自动转义；`v0.6.0` 将 `Add Passage`/`Add Javascript`/`Add CSS`/`Add Events` 升级为 Phase 7 注册表一等指令，引入多 Guard、inner replacement 优化、`Delete Block` 早注入与 `kitty_config.ini`。 |
| **v0.7.0** | 结构化重构版 | 引入 Phase 0 依赖图（`cm_dependencies.json` + Kahn 拓扑排序 + `Priority:` 平局仲裁）、`Hook around:`、`IfPassageContains`/`IfPassageHasTag`、`With:` 自动转义、结构化头部、TOML 配置、`KittyHTMLLayer`（BS4 DOM 层）；改为单向输出 `.patched.html`，不再修改原 HTML。 |
| **v0.7.1** | `KittyPatcher_v0.7.1.py`（6,282 行）+ `KittyToolingCommon.py`（1,161 行） | 新增 5 条指令（`Merge Into Object`、`Clone Passage`、`Wrap Passage`、`Replace In All Passages`、`Add StoryVar`）、`Insert Before/After` 修饰符（`[ONCE]`/`[soft]`/`[typeof:funcName]`）、`IfVersionAtLeast`、`--dry-run`、`--watch`、8 线程并行解析、`ConflictMap.json`、`Modifies:` 预检、`data-kittypatcher="v0.7.1"` 水印、`[Mod]` 头区、sidecar `<basename>.json`、`?` 可选依赖、`.kdiff`/`.patch` 扩展名与 `KittyEncode` 加密加载。 |
| **v0.7.2 ~ v0.7.4 (Python)** | `KittyToolingCommon.py`（v0.7.2，与 v0.7.1 仅 3 行差异） | `v0.7.2` 仅在 `KittyToolingCommon.py` 调整版本号并将 `MAX_REGEX_CACHE` 设为 `4000`（L3/L16/L603）；`v0.7.3` 尝试支持多 Mod 叠加 `Hook`（实测插入 `return` 后成为死代码）；`v0.7.4` 新增 `Hook` 参数解构 `const [p1, p2] = arguments;` 与局部变量正则告警（存在朴素 `split(',')` 缺陷）。 |
| **v0.7.5 ~ v0.7.6 (Python)** | `KittyPatcher_v0.7.6.py`（7,312 行） | `v0.7.5` 引入 `_is_in_script_block` 精确脚本区判定、脚本区双引号回退匹配、全 35 token 词法终止规则；`v0.7.6` 主打 `mod_list` 同锚点修复（实测失效）与 SHA-256 缓存（漏依赖配置与 `[load_order]`）；但 `_reassemble_html` 为 0 调用死代码导致批量段落修改截断 HTML，`backup/` 仍为空壳，BS4 水印仍硬编码 `"v0.7.1"`。 |
| **KittyEcosystem v1 (C# v1.0.0)** | Linux / Windows / macOS 三平台原生 8 工具 + `kittypatcher_complexity.html` | 全生态 C# .NET 原生跨平台重写，零 Python/BS4 依赖；正式补齐 `KittyTest`（共 8 个原生二进制：`KittyPatcher`、`KittyToolbench`、`KittyValidate`、`KittyScaffold`、`KittyDiffAssist`、`KittyModConverter`、`KittyPort`、`KittyTest`）；放弃 BS4 DOM 重序列化改用单 `StringBuilder` 管线；实写 `backup/` 与 `cache/`；输出带 UTF-8 BOM (`EF BB BF`)、全局 CRLF→LF、水印 `data-kittypatcher="1.0.0"`。三平台 ZIP 均漏装 README 宣称的 PDF 与 `mods/cm_dependencies.json`（仅 Windows 包另附 `KittyPatcher_v0.7.6.py` 与 `KittyToolingCommon.py`）。 |

> **`kittypatcher_complexity.html` 架构性能对比要点**：该官方复杂度报告仅包含 `v0.5.3 / v0.6.0 / v0.7.1 / v0.7.4 / v0.7.6 (C#)` 五列对比。**C# 原生版的时间复杂度大 O 与 Python 版完全相同**，其核心性能跃升源于常数因子优化：**单 `StringBuilder` 架构将峰值内存占用从 Python 版的 4–5x 降至 ~2x**，叠加编译正则与零 Python 解释器/BS4 解析开销（31 MB 基准 CoT HTML 实测冷跑仅 `1.54s~1.73s`），并彻底消除了 BS4 全量重序列化对未触碰区域的实体改写污染。

### 2.2 `.mod` 语法体系、35 条指令与 13 种守卫

从 `v0.7.1` 到 `v0.7.6` 再到 `KittyEcosystem v1 (C# v1.0.0)`，核心语法表**零新增指令、零新增守卫、零新增修饰符**，依然由 **35 个指令 token**（`KittyPatcher_v0.7.1.py:1253-1270`）+ legacy `~~`/`~`（`:960-1030`）及 **13 种条件守卫**（`:1037-1080`）构成：

- **文本/正则替换类（2 + Legacy）**：`Replace:`/`With:`（含 legacy `~~`/`~`、`[to]` 通配、换行容错 `\s*\n\s*`、`pid="auto"` 回退；`v0.7.5+` 增加 `_is_in_script_block` 与脚本区双引号回退）、`ReplaceReg [pattern]:` + `With{N}:`（Python `re`/`regex` 或 C# Regex，全局 `DOTALL`，仅首个匹配，捕获组 span 从右到左替换）。
- **JS 结构注入类（6，依赖自研括号扫描器 `_bracket_match`）**：`Append Array`、`Append Variable to Class`、`Append Function to Class`、`Insert Into Array`、`Insert Into Object`、`Merge Into Object`。
- **函数与代码锚点类（9）**：`Add Function`、`Insert Before`、`Insert After`（支持 `[ONCE]`/`[soft]`/`[typeof:fn]`）、`Delete Block`、`Delete Span`、`Replace Function Signature`、`Insert Into Function`、`Replace Function`、`Replace In Function`。
- **函数 Hook 类（1）**：`Hook [name]:`（`before:` / `after:` / `around:`）。
- **段落与变量操控类（13）**：`Delete In Passage`、`Replace In Passage`、`Prepend To Passage`、`Append To Passage`、`Add Tag To Passage`、`Remove Tag From Passage`、`Rename Passage`、`Move Passage`、`Clone Passage`、`Wrap Passage`、`Replace In All Passages`、`Add Variable`、`Add StoryVar`。
- **注册表批量新增类（4）**：`Add Javascript`、`Add CSS`、`Add Events`、`Add Passage`（支持完整 HTML 与 shorthand 写法，先到先得去重）。
- **13 种条件守卫**：
  - 文本/正则类：`IfExists`、`IfNotExists`、`IfRegExists`、`IfRegNotExists`
  - Mod 加载类：`IfModLoaded`（须匹配完整 basename 含扩展名）、`IfModNotLoaded`
  - 段落状态类：`IfPassageExists`、`IfPassageNotExists`、`IfPassageContains`、`IfPassageHasTag`
  - 函数与版本类：`IfFunctionExists`（仅识别传统 `function` 声明/赋值，不识别 ES6 类方法与箭头函数）、`IfFunctionNotExists`、`IfVersionAtLeast`

### 2.3 Phase 0 – Phase 7 完整执行管线

KittyPatcher（Python 与 C# 双端）的补丁应用高度依赖固定阶段顺序与中间态共享，其真实管线如下：

```mermaid
flowchart TD
    P0["Phase 0: 加载、拓扑排序与并行解析"] --> P1["Phase 1: Replace / With 与 Legacy ~~/~"]
    P1 --> P2["Phase 2: ReplaceReg / With{N}"]
    P2 --> P3["Phase 3: 6 类 JS 结构指令 (_bracket_match)"]
    P3 --> P4["Phase 4: mod_func_list 按 _KIND_ORDER(0->1->2->3) 稳定执行"]
    P4 --> P5["Phase 5: Hook [name] (before/after/around)"]
    P5 --> P6["Phase 6: 失败 Replace 与 Insert Before/After 扫尾 passage_registry"]
    P6 --> P7["Phase 7: Registry 批量注入 -> 冲突报告 -> PID 重编号与写出"]
```

各阶段关键细节（按源码与 C# 实测核实）：

1. **Phase 0（加载与排序）**：`resolve_mod_load_order` 遵循四级优先级：`[load_order]` 配置 > 依赖图 Kahn 拓扑序（sidecar `<basename>.json` > 全局 `cm_dependencies.json`，支持 `?` 可选依赖，环依赖追加至末尾）> `# Priority: N`（默认 `1000`，仅扫描前 50 行 `#` 注释头）> 文件 stem 字母序。`Requires:` 在无 JSON 覆盖时仅输出告警，不参与拓扑排序。随后并行解析 `.mod`，按加载序合并，并执行跨 Mod inner replacement（最多 20 轮）。
2. **Phase 1 & 2**：`Replace:` 在脚本区内执行 `count=0` 全量替换（v0.7.1 边界判定误含 `script-sugarcube` 与 `<head>`，v0.7.5+ 引入 `_is_in_script_block` 与脚本区双引号回退，但仍须防范跨区误伤）；`ReplaceReg` 仅替换全文首个匹配。
3. **Phase 3**：`_bracket_match` 对原版 JS 执行字符级括号配对，直接向数组、类、对象源码文本中插入片段。
4. **Phase 4（`mod_func_list` 优先级队列）**：
   - **优先级 0**：`Add Function`（原地写入 `</script><tw-passagedata` 前）、`Insert Before/After`、`Delete Block`（含同名 `Add Passage` 早注入）、`Delete Span`、`Delete In Passage`、`Replace In Passage`（失败回退全文/registry）、`Prepend/Append To Passage`、`Add/Remove Tag From Passage`、`Rename Passage`、`Move Passage`（同步改写 `goto/link/display/include/passage:`）、`Clone Passage`、`Add Variable`（向 `StoryInit` 开头注入 `<<set>>`）、`Replace Function Signature`。
   - **优先级 1**：`Insert Into Function`。
   - **优先级 2**：`Replace Function`、`Replace In Function`。
   - **优先级 3**：`Wrap Passage`、`Replace In All Passages`、`Add StoryVar`。
5. **Phase 5**：`Hook [name]:` 将原函数重命名为 `name__orig` 并生成包装函数（多 Mod 同函数叠加在 v0.7.1 被跳过，在 v0.7.6 与 C# v1.0.0 均为 `return` 后死代码）。
6. **Phase 6 & 7**：扫尾失败补丁后，依次将 `js_registry`（`Add Javascript`，C# 实测追加在 `#75: "worldgen.js"` 尾部）、`css_registry`（`Add CSS`，追加在 `#11: "style.css"` 尾部）、`events_registry`（`Add Events`，插入 `setup.Events.db =\n[` 后）、`passage_registry`（`Add Passage`）写入 HTML；输出冲突报告与 `ConflictMap.json`；最后对段落重编号 PID、重映射 `startnode`、写入水印后写出 `.patched.html`：
   - **Python 版（v0.7.1 / v0.7.6）**：调用 BS4 触发 30 MB HTML 全量 `str(soup)` 重序列化，改变 `&quot;`/`&#39;`/`&nbsp;` 等实体形式，水印均硬编码为 `data-kittypatcher="v0.7.1"`；
   - **C# v1.0.0 版**：单 `StringBuilder` 直接写出，无 BS4 实体改写污染，水印为 `data-kittypatcher="1.0.0"`，但强制附加 3B UTF-8 BOM (`EF BB BF`) 并做全局 CRLF→LF 转换。

> **转义体系不一致性**：原版 HTML 中 `<tw-passagedata>` 正文为 HTML 实体转义态（`&lt;&lt;...&gt;&gt;`），而 JS/CSS 为 raw 态。KittyPatcher 不同指令的转义链不统一（`escape_html_between_tags` → `escape_twine_tags` → `auto_escape_passage_bodies`，保留 `<<script>>` 内部原样），这是跨框架静态转换时必须显式对齐的重点。

### 2.4 全景缺陷与行为分裂矩阵（`v0.7.1 (Python)` vs `v0.7.6 (Python)` vs `KittyEcosystem v1 (C# v1.0.0)`）

经逐行源码核验与 31 MB CoT 真实宿主沙盒实测，三版本间存在以下 **10 组高影响真实缺陷与行为分裂**（完整涵盖原 B1–B10 与最新 KE-2 至 KE-10 实证项），转换器设计必须纳入系统性防御与语义修复：

| 编号 | 缺陷 / 分裂维度 | `v0.7.1 (Python)` | `v0.7.6 (Python)` | `KittyEcosystem v1 (C# v1.0.0)` | 工程影响与 `kp2ml` 对策 |
| :---: | :--- | :--- | :--- | :--- | :--- |
| **D1** | **`mod_list` 同锚点多 Mod `Replace:`/`~~`**（KE-2） | `mod_dict` 后加载 Mod 覆盖前者，F1 丢失。 | **头号特性失效**（`:3235-3250, 3998-4005`）：`mod_dict.update()` 仍覆写前值，Phase 1 遍历 `mod_list` 反复查 `mod_dict[_ml_old_key]`，导致 F1 丢失；保留锚点时 F2 被重复应用两次（`[F2] [F2]`），消耗锚点时第二次失配反把 F1/F2 双双判入 `Failed Mods`。 | 去重为 last-wins（F1 静默丢失），触发**负数失败计数 Bug**（**`Failed: -2`**；31 MB 单冲突实测 **`Failed: -1`**），却仍报 `2 mods OK`。 | 禁止将多 Mod 同锚点冲突委派给路线 D；由 `kp2ml` 在 AST 层按拓扑序合并生成无冲突补丁。 |
| **D2** | **多 Mod 同函数 `Hook` 叠加**（KE-3） | 因 `name__orig` 已存在，第 2 个 Hook 直接跳过。 | **v0.7.3 修复实为死代码**（`:6377-6392`）：第 2+ 个 Mod 的 hook body 被插在已有 wrapper 函数体 `return ...;` 之后、`}` 之前，100% 永不可达；在 `before` wrapper 追加 `after` hook 时 `_result` 未定义。 | **同为 `return` 后不可达死代码** + `_result` 未定义；且在生成的 Hook 注释中泄漏宿主机绝对路径。 | 彻底放弃源码重写式 Hook；统一编译为标准运行期链式包装函数，支持无限层叠加。 |
| **D3** | **`Hook` 参数解构与 `around:` 机制**（KE-4 / 原 B4） | `around:`（`:5408-5419`）包在无参 IIFE `(function(){...}).call(this)` 内，触发**丢参、遮蔽外层变量、吞返回值**三重事故；无参数解构。 | `v0.7.4` 新增 `const [p1, p2] = arguments;`（`:6307-6343`），但朴素 `params.split(',')` 遇默认参数含逗号/括号或解构形参生成非法 JS、剥离默认值、`lstrip('...')` 破坏 `...rest`；`around:`（`:6366-6374`）仍包在无参 IIFE 丢弃 `return`。 | 复现**相同参数解构缺陷**与 `around:` 无参 IIFE 丢弃 `return` 缺陷。 | 运行期包装函数采用 `function(...args)` + 完整 `this`/`args`/返回值透传，严禁走路线 D。 |
| **D4** | **`Clone Passage` 崩溃与三方语法分裂**（KE-5 / 原 B1） | `guards={}`（`:5218-5229, 1118`），Phase 7 读 `guards['if_exists']` 必抛 `KeyError` 崩溃。 | 仍写 `'guards': {}`（`:6098, 1394, 6661, 6806`）必抛 `KeyError` 崩溃；语法仅认 `Clone Passage [Src]: As [Dst]`（`:2751-2760`）。 | **不崩溃**，正常克隆段落（保留 tags，`position`/`size` 固定 `100,100`）；但语法仅认 `Clone Passage [Src]: Dst`。`README_for_Ecosystem.md:181` 写的 `Clone Passage [Src] As [Dst]:` 两端都不认！ | `kp2ml` 解析器实现**三方超集语法兼容**，静态克隆直出 `.twee` 或动态拷贝 `passageDataItem`。 |
| **D5** | **`Add StoryVar` 与 `setup.saveStateFields`**（KE-5 / 原 B1, B8） | `guards={}`（`:5365, 1118`）必抛 `KeyError`；且向 CoT 0 引用的 `setup.saveStateFields` 注册字段。 | 仍写 `'guards': {}`（`:6254, 1394, 6661, 6806`）必抛 `KeyError`；仍写无效 `setup.saveStateFields`。 | 不崩溃，但二进制字符串表实查 `saveStateFields=True`、`tryDraftOnAutoSave=False`，**推翻 `README_for_Ecosystem.md:189`**，仍写无效 `setup.saveStateFields`。 | 彻底废弃 `setup.saveStateFields`；编译为 `StoryInit` + `Save.onLoad.add` 幂等兜底，利用 SC2 自动序列化 `$` 变量。 |
| **D6** | **`Replace In All Passages` 与陈旧偏移截断**（KE-6 / 原 B2） | 正则硬要求 `tags` 在 `name` 之前（`:5289-5291`），CoT 5,562 段落 100% 0 匹配。 | 改扫整个 `open_tag`（`:6179-6209`，过宽易误匹配 `pid/name/position`），且不重算后续绝对偏移（`_reassemble_html` `:3787` 为 0 调用死代码；同类陈旧 `_passage_meta` 偏移亦影响 `move_passage` `:6027`、`wrap_passage` `:6122`、`add_storyvar` `:6238`），命中 ≥2 个段落时从第 2 个起**截断破坏 `<tw-passagedata>` 开标签 HTML**。 | **完全未实现**：`KittyValidate` 报 `unhandled kind replace_in_all_passages (invalid, exit 1)`，但 `KittyPatcher` **静默 0 修改却谎报** `Replacements made: 1  Failed: 0, 1 mods OK, exit 0`。 | 列入路线 D 硬黑名单；由 `kp2ml` 按 tag 精确展开为定向 `TweeReplacer` 或路线 C `earlyload` 遍历。 |
| **D7** | **`Merge Into Object` 语法破坏**（KE-7 / 原 B5） | 按行正则扁平追加（`:1971-2013, 4181-4242`），绝非递归深合并；外层 `{}` 或多行嵌套破 JS 语法。 | 仍为按行正则扁平追加（`:4810-4828`）；外层 `{}`、多行嵌套及原对象末属性无尾逗号均破 JS 语法。 | 原样插在 `{` 之后，**既不补末尾逗号也不查重跳过已有键**，连扁平多行输入都产生 JS `SyntaxError` 与重复键。 | 列入路线 D 硬黑名单；编译为运行期 `kpMergeMissing(targetObj, patchObj)` 安全合并。 |
| **D8** | **`IfVersionAtLeast` 与缺 `KittyDiffAssist.py` 回退**（KE-8 / 原 B3, B7） | 读 Tweego `creator-version="2.1.1+81d1d71"`（`:1188-1203`）清洗为 `(2,1,181171)` 恒真；缺 `KittyDiffAssist.py` 回退旧 30 项表且漏 `IfVersionAtLeast`（`:1275-1315`）。 | 仍读 Tweego 版本恒真（`:1492-1503`）；缺 `KittyDiffAssist.py` 仍触发 fallback（`:1588-1621`）覆写回旧 30 项指令表、`_GUARD_LINE_RE` 漏 `IfVersionAtLeast`（单条静默丢弃、多条错配前块）。 | 设 `IfVersionAtLeast [99999.0.0]` 仍**恒真放行**（版本校验实际未生效）。 | 映射为 `CheckGameVersionCot` 插件声明或运行期校验真实 CoT 版本号（`v0.8.5e`）。 |
| **D9** | **缓存、备份、日志丢失、BOM、路径泄漏与退出码**（KE-9 / 原 B9） | `cache/` 与 `backup/` 仅 `os.makedirs` 空壳。 | 实现 SHA-256 缓存（`:379-460, 7098-7158`）但**漏哈希 `cm_dependencies.json`、sidecar `.json` 与 `[load_order]`**；`patch_html_file` 开头（`:3880-3883`）未 flush 即清空 `_log_buffer` 致 `load_mods` 告警全丢；`backup/` 仍空壳（`:483-484`）；BS4 水印硬编码 `"v0.7.1"`（`:6962`）。 | 实写 `backup/` 与 `cache/`；输出 HTML/日志带 **UTF-8 BOM (`EF BB BF`)**、全局 CRLF→LF、水印 `"1.0.0"`；向 `.patched.html` Hook 注释及 `ConflictMap.json` **泄漏宿主机绝对路径**；**失败时退出码恒为 `0`**。 | 路线 D 强制执行净化规程：绝不信任退出码，强制校验 `FailsPatchLog.txt`、剔除 BOM 与绝对路径。 |
| **D10** | **文档回退、阶段误记与打包漂移**（KE-10 / 原 B6, B10） | Guide M 误记 `Add Function` 在 Phase 7（实为 Phase 4 优先级 0 原地写入）；`ConflictMap.json`/`cm_dependencies.json`/`[browser]`/`ModPatchLog.txt` 路径字段漂移；缺 `KittyTest`/`KittyReleaseMod`。 | `KittyPatcher_v0.7.6 Guide G/M.pdf` **实为 `v0.7.4` 正文套 `v0.7.6` 封面**，无 v0.7.5/v0.7.6 内容，且逆向删去 v0.7.1 的 5 新指令、3 修饰符、`IfVersionAtLeast`、`KittyTest` 与 `KittyReleaseMod`/`kitty_encode.py` 章节。 | 三平台 ZIP 均**漏装** README 宣称的 PDF 与 `mods/cm_dependencies.json`（仅 8 原生二进制 + 图形库，Win 版另附 Python 源码）；`KittyValidate` 遇重复 Replace 块抛未捕获 `ArgumentOutOfRangeException`。 | 严禁以 PDF/README 为规范依据，一切以源码与沙盒实证为准；调用 `KittyValidate` 须做好异常捕获。 |

---

## 第 3 章：CoT ModLoader (`v2.101.1`) 真实架构与能力边界

### 3.1 宿主 HTML 与 APK 同构基准

CoT ModLoader 将原版 SugarCube 2.36.1 游戏封装为单文件 HTML 宿主，并在游戏启动前拦截 DOM、解析并合并多个 `.mod.zip` 后再移交 SugarCube 引擎。实测基准如下：

| 宿主属性 | 实测精确值（`CourseOfTemptation-ModLoader-v0.8.5e-2.101.1.html`） | 工程意义 |
| :--- | :--- | :--- |
| **文件总大小与换行符** | `31,058,527` 字节，全 CRLF（`\r\n`） | 桌面版与 APK 版完全同长度 |
| **APK 同构度** | `CoT-ModLoader-v0.8.5e-2.101.1.apk` 内 `assets/www/index.html` 同为 `31,058,527` 字节，仅偏移 `31,046,466` 处时间戳相差 9 字节 | 桌面与 Android WebView + IndexedDB 侧载行为 100% 同构 |
| **Story 元数据** | `<tw-storydata startnode="363" creator="Tweego" creator-version="2.1.1+81d1d71" format-version="2.36.1">` | 解释了 KittyPatcher `IfVersionAtLeast` 误读 `2.1.1+81d1d71` 的根源 |
| **CSS 模块** | 1 个 `<style id="twine-user-stylesheet">`，按 `/* twine-user-stylesheet #N: "name.css" */` 分为 **11 个模块**（110,798 字符） | 可按精确模块名定向补丁 |
| **JS 模块** | 1 个 `<script id="twine-user-script">`，按 `/* twine-user-script #N: "name.js" */` 分为 **75 个模块**（5,977,596 字符） | 跨 Mod 拼接与同名覆盖的关键边界（见 3.3 节） |
| **真实段落数** | 精确 **5,562 个** `<tw-passagedata>`（解码后正文约 7.98M 字符；DOM `innerText` 自动完成实体解码与 CRLF→LF 归一化） | 注意：并非 5,563 个（多出的 1 个是 `SC2DataInfoCache.ts:212` 注释中的示例标签） |
| **SugarCube 引擎脚本** | `<script id="script-sugarcube">` 位于 `</tw-storydata>` 之后（偏移 `30,248,643`，738,524 字符） | 由其主动触发 `modSC2DataManager.startInit()`，早已解析执行，**无法通过 `SC2DataInfo` 修改其源码** |

### 3.2 完整启动生命周期与执行序

ModLoader 的 `loadMod([Local, Remote, LocalStorage, IndexDB])` 会先将全部来源的 Mod 聚合进入 `modReadCache`，再严格按以下 **10 步全局阶段**统一推进（而非逐 Mod 串行执行）：

```mermaid
sequenceDiagram
    participant Engine as "script-sugarcube (已执行)"
    participant ML as "ModLoader / SC2DataManager"
    participant Mod as "各 Mod 脚本与插件"
    participant I18N as "ModI18N (earlyload)"
    participant DOM as "tw-storydata DOM"

    Engine->>ML: "startInit() -> loadMod([Local, Remote, LS, IDB])"
    ML->>Mod: "1. 全部 Mod inject_early 执行"
    ML->>Mod: "2. afterInjectEarlyLoad 钩子"
    ML->>Mod: "3. ModLoadController.afterModLoad + AddonPluginManager.afterModLoad"
    ML->>I18N: "4. 全部 Mod earlyload 执行 (ModI18N 流式读 12.29MB i18n.json -> startReplace)"
    I18N->>DOM: "按偏移窗口替换 Passage/JS/CSS 并设 mainLanguage='zh'"
    ML->>Mod: "5. afterEarlyLoad 钩子"
    ML->>Mod: "6. registerMod2Addon() (调用各 Addon 的 registerMod)"
    ML->>Mod: "7. beforePatchModToGame 钩子"
    ML->>DOM: "8. patchModToGame() (normalMerge -> replaceMerge -> 核心 applyReplacePatcher)"
    ML->>Mod: "9. afterPatchModToGame (TweeReplacerLinker -> ReplacePatcher Addon)"
    ML->>Mod: "10. 全部 Mod preload 执行 -> mainStart() -> SugarCube :storyready"
```

> **SafeMode 熔断机制**：若连续 **3 次**启动未能抵达 SugarCube `:storyready` 事件，ModLoader 将自动进入 SafeMode，仅放行 `ConflictChecker` 与 `ModSubUiAngularJs`。任意 Mod 的 `scriptFileList` 语法错误或 ASI 拼接崩溃都会炸毁整段用户脚本，直接触发 SafeMode。

### 3.3 `scriptFileList` 同名合并与原版覆盖语义

源码核验（`SC2DataManager.ts:288-314`、`MergeSC2DataInfoCache.ts:8-26, 54-65`、`SC2DataInfoCache.ts:45-50, 90-122`、`ModZipReader.ts:602-618`）表明，ModLoader 在步骤 ⑧ `patchModToGame()` 执行两阶段截然不同的合并策略：

- **阶段 A（跨 Mod 合并，`normalMergeSC2DataInfoCache`）**：相同 `scPath` 的 `scriptFileItems` / `styleFileItems` 执行 `concatMerge`（以 `\n` 拼接）；相同名称的 `passageDataItems` 执行 `replaceMerge`（后者覆盖前者）。
- **阶段 B（合入原版游戏，`replaceMergeSC2DataInfoCache`）**：对 JS、CSS、Passage **全部执行 `replaceMerge`**（按 `item.name` 精确查表替换）。

由此产生三种截然不同的工程后果，编写 `boot.json` 时必须严格区分：

1. **Mod 使用与原版完全同名的路径（如 `"pregnancy.js"`）**：在阶段 B **整文件覆盖原版 `pregnancy.js`**；且由于新注入项 `id: 0`，在 `makeScriptNode` 排序时会被移至全部 75 个原版脚本之后执行，**极易破坏全局初始化顺序**。
2. **Mod 使用带子目录前缀的同名文件（如 `"src/pregnancy.js"`）**：既不覆盖也不拼接原版 `pregnancy.js`，作为末尾独立脚本运行；但会触发 `buildNoPathCache()` 重名告警，并干扰 `ReplacePatcher` / `ModI18N` 基于 basename 的模块查找。
3. **两个不同 Mod 使用完全相同路径（如均使用 `"src/common.js"`）**：在阶段 A 触发 `concatMerge` 拼接为一个文件；若前一个文件末尾缺少分号，将直接引发 ASI 语法事故。

> **命名最佳实践**：所有 Mod 新增脚本与样式文件均应采用全局唯一前缀（如 `"<modId>/main.js"`、`"kp_<modSlug>_patch.js"`），彻底避开原版 75 个 JS / 11 个 CSS 的 basename 与跨 Mod 路径碰撞。

### 3.4 16 个内置 Addon 真实能力矩阵

CoT ModLoader `v2.101.1` 按注册顺序 `0..15` 内置了 16 个 Addon，经源码审查其真实可用性如下：

| 序号 | Addon 名称与版本 | 核心职责与真实能力评估 | 转换可用性 |
| :---: | :--- | :--- | :---: |
| 0 | `ModLoaderGui` (`1.9.1`) | Mod 管理 UI、加载/卸载/导出界面 | 基础设施 |
| 1 | `ConflictChecker` (`1.3.0`) | 检测同名文件冲突；**仅记录日志，零重排、零阻断** | 仅诊断 |
| 2 | `ImageLoaderHookCore` (`2.101.0`) | 图片资源加载钩子核心 | 资源类可用 |
| 3 | `ModSubUiAngularJs` (`1.2.0`) | 子面板 AngularJS 容器（SafeMode 下保留） | UI 扩展 |
| 4 | `BeautySelectorAddon` (`2.9.0`) | 美化选择器面板 | UI 扩展 |
| 5 | `CheckGameVersionCot` (`2.2.3`) | 校验 `boot.json` 中的 CoT 游戏版本约束 | **推荐使用**（替代双端恒真的 `IfVersionAtLeast`） |
| 6 | `ImageLoaderHook2BeautySelectorAddon` (`1.1.0`) | 图片钩子与美化面板桥接 | 资源类可用 |
| 7 | `TweeReplacerLinker` (`1.0.0`) | 在步骤 ⑨ 桥接执行 `TweeReplacer` 规则 | 内部联动 |
| 8 | `TweeReplacer` (`1.7.0`) | 段落级文本/正则替换；支持 `paramsFiles`（JSON5）、`findRegex`、`regexFlag`、`all`；**`replace: ""` 存在 falsy 陷阱** | **核心可用**（需绕过空串陷阱） |
| 9 | `I18nTweeReplacer` (`1.1.0`) | 国际化段落替换支持 | I18N 专用 |
| 10 | `I18nTweeList` (`1.0.0`) | 国际化段落列表管理 | I18N 专用 |
| 11 | `I18nScriptList` (`1.0.0`) | 国际化脚本列表管理 | I18N 专用 |
| 12 | `ReplacePatcher` (`1.3.0`) | Addon 版补丁器；存在 `c.js` 校验短路 Bug（见 3.5 节） | **不推荐依赖其 Bug** |
| 13 | `ModuleCssReplacer` (`1.0.1`) | **已弃用**，硬编码仅替换 6 个字体 `style-module-*` | 不可用于通用 CSS |
| 14 | `TweePrefixPostfixAddon` (`1.0.1`) | **三重死代码**：`registerMod` 为 `// TODO` 空实现；`WikifyTracer` 在 CoT 引擎中 0 调用点；`before*` 回调丢弃返回值直接 `return text` | **完全不可用**（严禁映射 `Prepend`/`Append`/`Wrap Passage` 至此） |
| 15 | `SweetAlert2Mod` (`1.1.0`) | 弹窗组件封装 | UI 扩展 |

### 3.5 核心 `replacePatchList` vs Addon `ReplacePatcher` vs `TweeReplacer`

在静态文本替换与静态删除场景下，三套机制的源码级对比至关重要：

| 对比维度 | 核心原生 `boot.json.replacePatchList` (`./src/BeforeSC2/ReplacePatcher.ts:9-36`) | Addon `ReplacePatcher` v1.3.0 (`ReplacePatcher.ts:72-106`) | Addon `TweeReplacer` v1.7.0 |
| :--- | :--- | :--- | :--- |
| **执行时机** | 步骤 ⑧ `patchModToGame()` 末尾（在 `ModI18N` 之后） | 步骤 ⑨ `afterPatchModToGame` | 步骤 ⑨ `afterPatchModToGame`（经 `TweeReplacerLinker`） |
| **作用范围** | JS / CSS / Passage（JS/CSS 需精确模块名） | JS / CSS / Passage | 仅 Passage（`.twee`） |
| **静态删除（替换为 `""`）** | **官方正道**：明确以 `lodash.isString(o.to)` 校验，合法放行 `""` | **危险误区**：因 `let c = p && typeof p === 'object'; if (c && c.js)` 笔误（`true.js === undefined`），短路跳过了全部元素校验，仅偶然放行 `to: ""`，绝不可依赖 | **falsy 陷阱**：`if (!replaceString)` 为真时转去读 `replaceFile`（0 字节文件亦拒绝）；需用正则空捕获组绕过：`findRegex: "(?:pattern)()", replace: "$1"` |
| **`$&` / `$'` 替换符污染** | **天然免疫**：底层使用回调 `s.replace(from, () => to)` | 视正则/字符串实现而定 | 正则模式下 `$1`/`$&` 会被解析，静态文本需转义 `$$` |
| **正则与全量匹配** | 仅字面量首次匹配 | 支持自定义补丁 | 支持 `findRegex`、`regexFlag`、`all: true`、`paramsFiles`（JSON5） |

### 3.6 `ModI18N` 与 `WhoIsHere` 生态实测机制

1. **`ModI18N-0.8.5e-chs-1.0.0.mod.zip`**：在步骤 ④ `earlyload` 阶段流式读取 12.29 MB `i18n.json`（含 `TypeBOutputText` 16,826 条、`TypeBInputStoryScript` 37,810 条），按原版位置偏移修改 Passage/JS/CSS 并设置 `LanguageManager.mainLanguage = 'zh'`。其内嵌 `src/TypeB.ts` 存在关键的**不对称模糊匹配算法**（详见第 6.2 节）。
2. **`WhoIsHere-1.0.0.mod.zip`**：其 `wihscript.js` 末尾缺少分号，导致紧随其后加载的 Mod 若未以分号开头，会在合并输出时触发 JS 自动分号插入（ASI）灾难（如 `(function(){...})()` 被解析为对前一行值的函数调用）。
3. **现网 CoT 原生 Mod 范式**：`CoT-PregnancyCheat`、`CoT-PregnancyOverhaul`、`CoT-PRNG_Cheat` 均采用纯 `scriptFileList` + `styleFileList`（前导 `;` + IIFE + 全局幂等守卫 + 运行期 Hook `setup.*` + `ModI18N` 双语探测），零 `addonPlugin` 依赖。这实证了**“运行期 Hook 优先于静态源码篡改”**是 CoT ModLoader 生态最稳健、抗汉化冲突最强的工程范式。

---

## 第 4 章：指令级跨框架映射与 T1 / T2 / T3 可行性分级矩阵

本章覆盖 KittyPatcher / `KittyEcosystem v1` **全部 35 条指令 + Legacy `~~/~`、13 种条件守卫及元数据**，并吸收了 `v0.7.5` 词法规则与 `v0.7.6`/C# 双端语义修复口径。分级定义如下：
- **T1（直接映射）**：可完全自动化编译为 ModLoader 原生能力，语义等价或修复后等价。
- **T2（策略转换 / 混合映射）**：需结合目标上下文自动降级为运行时 Hook、AST 重构、受控路线 D 局部差分或轻量 `earlyload` 脚本。
- **T3（人工介入 / 不可直译）**：涉及引擎底层、全局模糊匹配或无等价机制，需人工审查重写。

> **词法与解析层统一吸收规则（对齐 `v0.7.5+` 与双端超集）**：`kp2ml` 解析器须完整覆盖 35 个指令 token 终止边界（不因缺失 `KittyDiffAssist.py` 回退至 30 项旧表），并吸收 `v0.7.5` 的 `_is_in_script_block` 精确脚本区判定与脚本区双引号回退匹配规则。

### 4.1 35 条指令 + Legacy `~~/~` 完整映射表

| # | KittyPatcher 指令 | 阶段 | 目标区域 | 分级 | ModLoader 推荐映射方案与双端语义修复策略 |
| :-: | :--- | :-: | :--- | :-: | :--- |
| 1 | `Replace:` / `With:`（含 Legacy `~~`/`~`） | P1 | Passage / JS / CSS | **T1 / T2** | 定位所属模块后：Passage 映射为 `replacePatchList` 或 `TweeReplacer`（含 `[to]` 转正则、`pid="auto"`、吸收 v0.7.5 `_is_in_script_block` 与脚本区双引号回退规则）；单 Mod 复杂锚点可经 AST 白名单委派路线 D 提取局部补丁；**多 Mod 同锚点冲突严禁委托 C#/Python `mod_list`（双端均失效）**，须由 `kp2ml` 按拓扑序合并。JS 优先提炼为运行期 Hook，次选精确模块名 `replacePatchList`；严禁匹配 `script-sugarcube` 或 `<head>`。 |
| 2 | `ReplaceReg` / `With{N}:` | P2 | Passage / JS / CSS | **T1 / T2** | Passage 映射为 `TweeReplacer`（`findRegex` + `regexFlag: "s"` + 捕获组重写为 `$1`）；跨模块或 JS 侧转为构建期定位后的单模块补丁或运行期 Hook。 |
| 3 | `Append Array` | P3 | JS | **T1** | **优先运行期化**：编译为 `scriptFileList` 中的 `targetArray.push(...items)`（在 `:storyinit` 或顶层执行），免改原版 JS、彻底免疫 `ModI18N` 30B 偏移陷阱（禁入路线 D）。 |
| 4 | `Append Variable to Class` | P3 | JS | **T1 / T2** | 若为原型属性，运行期 `Object.defineProperty(Cls.prototype, ...)`；若为实例字段，Hook 构造函数或 `Object.assign`；仅在强依赖类字面量静态初始化时回退 `replacePatchList`（禁入路线 D）。 |
| 5 | `Append Function to Class` | P3 | JS | **T1** | 运行期挂载 `Cls.prototype.methodName = function(...) { ... }`（或静态方法 `Cls.methodName = ...`），天然支持多 Mod 叠加（禁入路线 D）。 |
| 6 | `Insert Into Array` | P3 | JS | **T1** | 运行期查索引 `idx = arr.indexOf(...)` 后 `arr.splice(idx, 0, ...)`（或锚点查找回调；禁入路线 D）。 |
| 7 | `Insert Into Object` | P3 | JS | **T1** | 运行期属性赋值 `targetObj[key] = val` 或 `Object.assign(targetObj, { ... })`（禁入路线 D）。 |
| 8 | `Merge Into Object` | P3 | JS | **T1（双端修复）** | **双端语义修复（绕过 Python 扁平正则破语法与 C# 不补逗号不去重引发的 `SyntaxError`/重复键）**：解析原指令（兼容无引号键、剥离外层 `{}`、支持多行嵌套），编译为运行期不覆盖已有键的浅/深合并辅助函数 `kpMergeMissing(targetObj, patchObj)`，**严禁走路线 D**。 |
| 9 | `Add Function` | P4(0) | JS | **T1** | 独立输出至 `scriptFileList`（挂载 `window.fn` 或 `setup.fn`）；若同 Mod 后续对其执行 `Replace/Insert/Hook`，在编译期直接合并后再输出（修正 Guide M 误记为 Phase 7 的错误）。 |
| 10 | `Insert Before`（含 `[ONCE]`/`[soft]`/`[typeof:fn]`） | P4(0) | Passage / JS | **T1 / T2** | Passage：`TweeReplacer`（`find: anchor`, `replace: payload + anchor`）；`[ONCE]` 通过幂等标记或运行期去重实现；`[soft]` 缺失不报错；`[typeof:fn]` 编译为运行期 `if (typeof fn === 'function')` 守卫（无跨 Mod 修饰符的单 Mod 文本锚点可进路线 D 白名单）。 |
| 11 | `Insert After`（含 `[ONCE]`/`[soft]`/`[typeof:fn]`） | P4(0) | Passage / JS | **T1 / T2** | 同 `Insert Before`（`replace: anchor + payload`）。 |
| 12 | `Delete Block` | P4(0) | Passage / JS | **T1** | **核心原生 `boot.json.replacePatchList`**（`to: ""`），绝不依赖 Addon `ReplacePatcher` 的 `c.js` Bug；若需正则删除则用 `TweeReplacer` 空捕获组 `(?:...)()` → `"$1"`。 |
| 13 | `Delete Span` | P4(0) | Passage / JS | **T1** | 构建期将起止锚点展开为精确片段或非贪婪正则，映射至 `replacePatchList`（`to: ""`）或 `TweeReplacer` 空捕获组删除。 |
| 14 | `Delete In Passage` | P4(0) | Passage | **T1** | 定向该段落的 `replacePatchList`（`to: ""`）或 `TweeReplacer` 空捕获组删除。 |
| 15 | `Replace In Passage` | P4(0) | Passage | **T1** | 定向该段落的 `replacePatchList` 或 `TweeReplacer`。 |
| 16 | `Prepend To Passage` | P4(0) | Passage | **T1** | `TweeReplacer` 正则 `findRegex: "^"`, `replace: payload`（**严禁使用已死代码的 `TweePrefixPostfixAddon`**）；或在 `earlyload` 中对 `SC2DataInfo` 段落内容前置拼接。 |
| 17 | `Append To Passage` | P4(0) | Passage | **T1** | `TweeReplacer` 正则 `findRegex: "$"`, `replace: payload`；或在 `earlyload` 中尾部拼接。 |
| 18 | `Add Tag To Passage` | P4(0) | Passage | **T2** | `TweeReplacer` 无法改写 `<tw-passagedata tags="...">` 属性；须通过路线 C 轻量 `earlyload` / `beforePatchModToGame` 钩子修改 `SC2DataInfo.passageDataItems` 的 `tags` 数组。 |
| 19 | `Remove Tag From Passage` | P4(0) | Passage | **T2** | 同 `Add Tag To Passage`，在 `SC2DataInfo.passageDataItems` 上过滤移除指定 tag。 |
| 20 | `Rename Passage` | P4(0) | Passage | **T2** | 在 `SC2DataInfo.passageDataItems` 修改 `name` 属性（若涉及新旧名碰撞需去重）。 |
| 21 | `Move Passage` | P4(0) | Passage | **T2** | 组合操作：执行 `Rename Passage` + 扫描并替换全段落中的 `goto`/`link`/`display`/`include`/`passage:` 引用（可在构建期静态生成定向 `TweeReplacer` 集合，或在 `earlyload` 遍历段落集；避开 Python v0.7.6 陈旧 `_passage_meta` 偏移截断 Bug）。 |
| 22 | `Clone Passage` | P4(0) | Passage | **T1 / T2（超集兼容+修复）** | **三方超集语法兼容 + 语义修复**：`kp2ml` 解析器同时兼容三种分裂写法——`Clone Passage [Src]: Dst`（C#）、`Clone Passage [Src]: As [Dst]`（Python）与 `Clone Passage [Src] As [Dst]:`（README）；绕过 Python `v0.7.1/v0.7.6` `KeyError` 崩溃，静态克隆原版段落时直接复制为新 `.twee` 放入 `tweeFileList`（若委派路线 D 须先归一化为 `[Src]: Dst`），克隆他 Mod 段落时由 `earlyload` 动态拷贝 `passageDataItem`。 |
| 23 | `Add Variable` | P4(0) | Passage (`StoryInit`) | **T1** | 编译为 `TweeReplacer` 向 `StoryInit` 头部注入 `<<set>>`，或直接通过 `scriptFileList` 监听 `:storyinit` / `Save.onLoad.add` 修改 `State.variables`（支持旧存档安全初始化）。 |
| 24 | `Replace Function Signature` | P4(0) | JS | **T2** | 优先转为运行期包装函数（处理参数默认值/重排）；若无法包装则对精确 JS 模块使用 `replacePatchList`（在 `ModI18N` 之后执行，不破坏汉化）。 |
| 25 | `Insert Into Function` | P4(1) | JS | **T2** | 若插入点在函数头/尾，降级为运行期 `Hook before/after`；若在函数体中间，优先 AST 提炼或使用 `replacePatchList`（步骤 ⑧ 执行，避开 `ModI18N` 30B 陷阱）。 |
| 26 | `Replace Function` | P4(2) | JS | **T1 / T2** | 若为全局/挂载在 `setup`/`window`/类原型上的函数，直接输出至 `scriptFileList` 运行期覆写；若为闭包内局部函数，则用精确 JS 模块 `replacePatchList`。 |
| 27 | `Replace In Function` | P4(2) | JS | **T2** | 构建期在基准 JS 模块内定位函数体与子串，生成精确上下文 `replacePatchList`（步骤 ⑧ 执行，零汉化破坏）。 |
| 28 | `Wrap Passage` | P4(3) | Passage | **T1 / T2** | `before:` + `after:` 合并为单条 `TweeReplacer`（`findRegex: "^([\\s\\S]*)$"`, `replace: before + "$1" + after`），或由路线 C 轻量 `earlyload` 统一包裹（避开 Python v0.7.6 陈旧偏移问题）。 |
| 29 | `Replace In All Passages` | P4(3) | Passage | **T2（双端修复）** | **双端语义修复（绕过 Python v0.7.1 0 匹配、v0.7.6 过宽 `open_tag` + 陈旧偏移截断 `<tw-passagedata>` 开标签 HTML、以及 C# v1.0.0 完全未实现却静默报 `Failed: 0`）**：按设计意图（按 tag 过滤全部段落执行替换），静态构建期展开为命中的定向 `TweeReplacer` 规则列表，或在路线 C `earlyload` 遍历 `passageDataItems`，**严禁走路线 D**。 |
| 30 | `Add StoryVar` | P4(3) | JS / Passage | **T1（双端修复）** | **双端语义修复（绕过 Python `KeyError` 崩溃并彻底废弃双端仍写入的无效 `setup.saveStateFields`，同时推翻 README `tryDraftOnAutoSave` 误述）**：编译为 `StoryInit` 初始化 + `:storyready`/`Save.onLoad.add` 旧档兜底（`if (State.variables.x === undefined) State.variables.x = defaultVal;`），SC2 自动序列化全部 `$` 变量，**严禁走路线 D**。 |
| 31 | `Hook [name]:` (`before`/`after`/`around`) | P5 | JS | **T1（双端修复）** | **双端语义修复（修复双端多重 Hook `return` 后死代码 + `_result` 未定义、`around:` 无参 IIFE 吞返回值、以及 `v0.7.4+`/C# 朴素 `params.split(',')` 破坏默认/解构/`...rest` 形参）**：编译为标准运行期链式包装函数 `const __orig = target.fn; target.fn = function(...args) { ... };`，天然支持无限层叠加与完整 `this`/`args`/返回值透传，零路径泄漏，**严禁走路线 D**。 |
| 32 | `Add Javascript` | P7 | JS | **T1** | 直接输出为独立命名空间文件并加入 `boot.json.scriptFileList`（强制前导 `;` + IIFE 封装；若经路线 D 差分须从 `#75: "worldgen.js"` 尾部剥离还原）。 |
| 33 | `Add CSS` | P7 | CSS | **T1** | 直接输出为独立命名空间文件并加入 `boot.json.styleFileList`（若经路线 D 差分须从 `#11: "style.css"` 尾部剥离还原）。 |
| 34 | `Add Events` | P7 | JS (`setup.Events.db`) | **T1** | 编译为 `scriptFileList` 顶层/初始化脚本，运行期调用 `setup.Events.db.unshift(...)` 或 `push(...)`，完全无需静态修改 `setup.Events.db = [` 源码（禁入路线 D）。 |
| 35 | `Add Passage` | P7 | Passage | **T1 / T2** | 反转义 HTML 实体（`&lt;`→`<` 等），输出标准 Twee 3 格式 `:: PassageName [tags]` 文件并加入 `boot.json.tweeFileList`。**注意**：`BeforeSC2/ModZipReader.ts` 的 `.twee` 解析正则禁止段落名含 `: " \ / [ ]`，若源段落名含上述字符须自动降级为 `earlyload`/`preload` 中调用 `updatePassageDataMany` 动态注入。 |

### 4.2 13 种条件守卫与元数据映射表

| 类别 | KittyPatcher 守卫 / 元数据 | 分级 | ModLoader 映射方案 |
| :--- | :--- | :-: | :--- |
| **静态内容守卫** | `IfExists` / `IfNotExists` / `IfRegExists` / `IfRegNotExists` | **T1 / T2** | 针对原版内容可在构建期预求值裁剪；若需兼容他 Mod 改动，下沉至路线 C 运行时检查对应 `SC2DataInfo` 模块。 |
| **Mod 联动守卫** | `IfModLoaded` / `IfModNotLoaded` | **T2** | 映射至运行时查询 `window.modSC2DataManager.getModLoader().getModZip(modName)` 或自定义全局标记（需建立 KittyPatcher 文件名到 ModLoader `boot.json.name` 的映射表；**禁入路线 D**）。 |
| **段落状态守卫** | `IfPassageExists` / `IfPassageNotExists` / `IfPassageContains` / `IfPassageHasTag` | **T2** | 运行期使用 SugarCube API `Story.has(name)`、`Story.get(name).text`、`Story.get(name).tags`，或在 `beforePatchModToGame` 检查 `SC2DataInfo.passageDataItems`（跨 Mod 判定**禁入路线 D**）。 |
| **函数存在守卫** | `IfFunctionExists` / `IfFunctionNotExists` | **T1（增强）** | 运行期 `typeof fn === 'function'`（天然修复 KittyPatcher 仅认传统 `function` 声明而不认 ES6 方法/箭头函数的局限）。 |
| **版本守卫** | `IfVersionAtLeast` | **T1（双端修复）** | 废弃 Python 误读 Tweego 版本及 30 项 fallback 丢弃守卫的逻辑，并绕过 C# `99999.0.0` 仍恒真放行的失效逻辑，映射为 `CheckGameVersionCot` 插件声明或运行时校验 CoT 真实游戏版本字符串（`v0.8.5e`；**禁入路线 D**）。 |
| **依赖与优先级** | `cm_dependencies.json` / `<basename>.json` / `Priority:` / `Requires:` | **T2 / T3** | 写入 `boot.json.dependenceInfo`（仅作声明与日志提示，**ModLoader 不会据此重排**）；强顺序依赖须通过运行期事件分阶段（`earlyload` → `preload` → `:storyinit` → `:storyready`）或合并发布包保障。 |
| **元信息头** | `[Mod]` / `Modifies:` / 注释头 | **T1** | 映射至 `boot.json` 的 `name`、`version`、`styleFileList`、`scriptFileList`、`tweeFileList` 及转换诊断清单。 |

---

## 第 5 章：四大转换架构路线深度对比与路线 D 受控集成规范

### 5.1 四大路线架构定义

- **路线 A（离线静态 / AST 编译转换器，`kp2ml` CLI 静态子集）**：在开发者本机或 CI 环境运行编译器，读取 `.mod` 文件与基准 `CourseOfTemptation-ModLoader-*.html`，完成指令解析、语义修复、目标模块定位与代码生成，产出纯标准 `.mod.zip`。
- **路线 B（浏览器端 `KittyBridge` 运行时解释器）**：制作一个常驻 ModLoader 的桥接 Mod（`KittyBridge.mod.zip`），在启动早期读取用户导入的原始 `.mod` 文本，于浏览器内存中动态模拟 KittyPatcher 的 Phase 0–7 管线并直接改写 `SC2DataInfo` DOM。
- **路线 C（A 静态为主 + 轻量运行时桥接混合架构 — 唯一推荐主干）**：以路线 A 为编译核心，对 85%+ 的常规指令产出零依赖原生配置；将动态守卫（`IfModLoaded`、`IfPassageHasTag` 等）与段落元操作（Tag 增删、`Rename`/`Move`/`Wrap`）编译为随包附带的轻量 `kp-runtime.js`（数 KB 级，置于 `earlyload` 或 `scriptFileList`），并在内部按白名单按需调用路线 D 协处理器。
- **路线 D（C# 原生二进制 Oracle 局部差分协处理器 — 仅作 C 的受控子程序）**：利用 `KittyEcosystem v1` C# 原生二进制（零 BS4 实体污染、1.5s 级冷跑）在沙盒中对干净基准 HTML 执行单个 `.mod`，再通过逐字节差分提取局部文本补丁。**严禁将其作为“100% 保真主编译器”或“D 主 C 辅”方案**，仅允许作为路线 C 内部受 AST 白名单门禁管控的 Phase 1/2 复杂文本锚点差分协处理器与交叉验证器。

### 5.2 四路线多维度工程对比矩阵

| 评估维度 | 路线 A：离线静态编译器 | 路线 B：浏览器端 KittyBridge | 路线 C：混合编译架构（唯一推荐主干） | 路线 D：C# Oracle 局部差分（仅作 C 的受控协处理器） |
| :--- | :--- | :--- | :--- | :--- |
| **架构定位** | 常规/独立 Mod 静态编译基座 | 反面参照（不推荐） | **唯一推荐主干编译器**（涵盖路线 A 子集） | **路线 C 内部受 AST 白名单管控的 Phase 1/2 协处理器** |
| **运行时性能与启动耗时** | **极佳**（零解析开销，原生速度） | **差**（每次启动在浏览器端解析正则、扫描多 MB 字符串） | **极佳**（仅少量动态指令在运行时执行毫秒级操作） | **极佳**（构建期耗时 ~1.6s，运行期零额外开销） |
| **移动端 APK 内存安全** | **极高** | **高危**（Android WebView 反复拷贝 31 MB 级文本极易 OOM 闪退） | **高**（不构造整包 HTML 字符串，仅按模块/段落粒度操作） | **高**（仅在构建期离线差分，不增加 APK 运行期内存） |
| **`ModI18N` 汉化兼容性** | **极佳**（`replacePatchList` 与 `scriptFileList` 均在 `ModI18N` 之后运行，0 偏移破坏） | **极差**（若在 `afterModLoad` 抢跑修改原版 JS >30 字节，直接导致该 JS 后续汉化雪崩失效） | **极佳**（严禁在 `afterModLoad` 修改原版 JS，JS 改动走运行期 Hook 或步骤 ⑧ `replacePatchList`） | **受限**（若放任其改原版 JS 会退化为易与汉化冲突的静态 JS hunk；须通过白名单禁止 JS 结构指令进入） |
| **跨 Mod 动态守卫能力** | **弱**（无法感知用户侧动态安装的其他 Mod） | **强**（可实时遍历内存态） | **强**（动态守卫按需编译为运行期检查） | **无**（离线执行会将动态守卫静态冻结，且 `IfVersionAtLeast` 恒真） |
| **C# 原生缺陷免疫力** | **高**（完全由 `kp2ml` 语义修复发射） | **中**（取决于解释器实现） | **极高**（AST 层全面拦截并语义修复双端 10 组缺陷） | **极低（独立使用时高危）**：若无门禁直出，会烤入 `Merge Into Object` 语法错误、多重 Hook 死代码、静默丢失补丁与路径泄漏 |
| **SafeMode 抗崩溃能力** | **高**（构建期可做三层验证） | **低**（运行时失误触发 3 次熔断进 SafeMode） | **高**（生成代码可完整走静态检查与自动化测试） | **仅在白名单 + 净化规程下安全** |
| **可调试性与可维护性** | **极高**（产出可读 `.js`/`.twee`/`boot.json`） | **低**（黑盒动态重写，出错难定位行号） | **极高**（产物透明、职责分层清晰） | **中**（需经净化规程剥离 BOM、路径与尾部追加块后才可读） |
| **对 `KittyEncode` 加密支持** | 不支持（硬阻断） | 不支持（硬阻断） | 不支持（硬阻断） | 不支持（硬阻断） |

### 5.3 推荐架构（C 为主干、D 为受控子程序）数据流与生命周期落点

```mermaid
flowchart LR
    subgraph BuildTime["构建期离线编译器 (路线 C 主干: kp2ml)"]
        InMod["明文 .mod / .kdiff + 依赖 JSON"] --> Parser["超集词法/AST 解析与双端语义修复器"]
        BaseHTML["基准 CoT ModLoader HTML (31MB)"] --> Locator["模块定位器 (75 JS / 11 CSS / 5562 Passage)"]
        Parser --> Classifier["T1 / T2 / T3 与黑名单门禁分类器"]
        Locator --> Classifier

        Classifier -->|"命中 8 类黑名单: 禁入 D"| SafeEmit["主干语义修复发射器 (Hook / Merge / AllPassages / StoryVar)"]
        Classifier -->|"仅单 Mod 复杂 Phase 1/2 白名单"| RouteD["路线 D: C# Oracle 局部差分协处理器"]
        BaseHTML --> RouteD
        RouteD --> Sanitizer["强制净化与范围审计 (去 BOM/路径, 验 FailsPatchLog, 剥尾部追加)"]

        Classifier -->|"静态资产 (T1)"| OutAssets["tweeFileList / styleFileList / scriptFileList"]
        Sanitizer --> OutAssets
        Sanitizer --> OutPatch["boot.json.replacePatchList + TweeReplacer"]
        SafeEmit --> OutPatch
        SafeEmit --> OutHook["运行期 Hook 脚本 (前导 ';' + IIFE)"]
        Classifier -->|"动态守卫与段落元操作 (T2)"| OutRT["轻量 kp-runtime.js (earlyload/scriptFileList)"]
        Classifier -->|"引擎核心/高危项 (T3)"| OutReport["人工迁移诊断报告 (migration-report.md)"]
    end

    subgraph Runtime["CoT ModLoader 运行期生命周期"]
        Step4["步骤 4: ModI18N earlyload (完成全部原版汉化)"]
        Step8["步骤 8: patchModToGame (合入资产 + 核心 replacePatchList)"]
        Step9["步骤 9: afterPatchModToGame (TweeReplacer)"]
        Step10["步骤 10: SugarCube 启动与 :storyready (运行期 Hook + 动态守卫)"]
        Step4 --> Step8 --> Step9 --> Step10
    end

    OutAssets --> Step8
    OutPatch --> Step8
    OutPatch --> Step9
    OutHook --> Step10
    OutRT --> Step8
    OutRT --> Step10
```

### 5.4 路线 D（C# 差分协处理器）实测保真度、白名单、8 类黑名单与强制净化规程

#### 1. 31 MB 真实宿主局部保真度实测（KE-11）

在真实 `CourseOfTemptation-ModLoader-v0.8.5e-2.101.1.html`（`31,058,527` B）上运行 `KittyEcosystem v1` Linux 原生 `KittyPatcher` 二进制进行端到端沙盒基准实测：
- **执行耗时**：冷跑 `1.54s ~ 1.73s`（7 条测试指令全部命中）；
- **无 BS4 污染的逐字节保真度**：对输出 `.patched.html` 执行 CRLF→LF 归一化并剔除头部 3 字节 UTF-8 BOM（`EF BB BF`）后，**`<tw-storydata` 之前全部 `12,873,196` 字节（含 7.43 MB 的 16-Addon base64 zip 载荷）、`<script id="script-sugarcube">` 起尾部全部 `740,219` 字节、未触碰的 73/75 个 JS 模块、10/11 个 CSS 模块以及 5,561/5,562 个段落均 100% 逐字节原样保留**，彻底告别 Python 版 BS4 全量重序列化带来的 HTML 实体噪声。

#### 2. 严格白名单（仅此子集可委派路线 D 提取局部文本补丁）

经 `kp2ml` AST 预检确认**无动态跨 Mod 守卫**、且**仅含单 Mod 无冲突文本锚点操作**的以下指令子集，可交由路线 D 处理以降低复杂文本匹配开发成本：
- `Replace:` / `With:`、Legacy `~~` / `~`（含 `[to]` 通配、`pid="auto"` 回退、脚本区引号回退、同 Mod 多轮 inner replacement）；
- `Replace In Passage`、`Delete In Passage`、`Prepend To Passage`、`Append To Passage`；
- `Insert Before` / `Insert After`（仅限无跨 Mod `[ONCE]` / `[typeof:fn]` 修饰符）；
- `Add Passage`，以及经 `kp2ml` 预先归一化为 `Clone Passage [Src]: Dst` 格式的静态 `Clone Passage`。
- **追加块剥离义务**：差分提取器必须识别并剥离 C# 写入 `#75: "worldgen.js"` 尾部与 `#11: "style.css"` 尾部的 `Add Javascript` / `Add CSS` 追加块，将其还原为独立命名空间文件放入 `scriptFileList` / `styleFileList`，绝不可直接作为修改原版 `worldgen.js` / `style.css` 的补丁输出。

#### 3. 8 类硬性禁入黑名单（命中任一即禁止路线 D 直出，强制由路线 C 主干接管）

| 序号 | 黑名单类别 | 禁入根因（沙盒实测） |
| :-: | :--- | :--- |
| **1** | `Replace In All Passages` | C# v1.0.0 完全未实现，静默 0 修改却谎报 `Replacements made: 1  Failed: 0, exit 0`。 |
| **2** | `Merge Into Object` | C# 原样插入 `{` 后，既不补末尾逗号也不查重，必烤入 JS `SyntaxError` 与重复键并触发 SafeMode。 |
| **3** | 多 Mod 同锚点 `Replace:`/`~~` 或同函数多重 `Hook` | C# 去重为 last-wins 静默丢失前序 Mod 且报负数 `Failed: -2/-1`；多重 Hook 写进 `return` 后死代码 + `_result` 未定义 + 泄漏宿主机绝对路径。 |
| **4** | `Hook around:` 或含默认/解构/`...rest` 形参的 `Hook` | 无参 IIFE 吞返回值，朴素逗号拆分破坏函数签名并生成非法 JS。 |
| **5** | 动态守卫与版本守卫（`IfModLoaded`、`IfVersionAtLeast`、跨 Mod `IfPassageExists` 等） | C# `IfVersionAtLeast` 对 `99999.0.0` 仍恒真放行；其余动态守卫在离线执行时被错误静态冻结。 |
| **6** | `Add StoryVar` 与 JS 结构注入（`Append/Insert Into Array`、`Insert Into Object`、`Add Events`、`Append Function/Variable to Class`） | C# 仍写 CoT 无效的 `setup.saveStateFields`；JS 结构指令经差分会退化为易被 `ModI18N` 破坏的静态 JS 文本补丁，丧失运行期 Hook 优势。 |
| **7** | 触碰 `<script id="script-sugarcube">` 或 `<head>` 的修改 | 属于 T3 硬边界，ModLoader 无法在运行期静改引擎脚本。 |
| **8** | `KittyEncode` 闭源加密 `.mod` | 闭源密钥硬阻断，无法解密转换。 |

#### 4. 路线 D 强制净化规程（5 条硬性门禁）

凡调用 C# 原生 `KittyPatcher` 执行局部差分，外层封装必须无条件执行以下 5 项净化与校验：
1. **干净原版基准**：每次沙盒运行必须基于只读校验后的原版基准 HTML，严禁复用脏中间态或开启 C# 缓存。
2. **闭合标准输入**：调用子进程时必须重定向 `< /dev/null`，防止交互提示阻塞 CI。
3. **绝不信任进程退出码**：C# 失败时退出码恒为 `0`，必须联合校验 `kp2ml` AST 预检结果与日志目录中的 `FailsPatchLog.txt`（发现任意失败或负数统计立即判败）。
4. **字节与隐私净化**：强制剥离输出首部的 3 字节 UTF-8 BOM（`EF BB BF`），正则扫描并清除一切宿主机绝对路径泄漏（注释或元数据中均不得残留）。
5. **范围审计**：逐字节断言 `<tw-storydata` 之前（`12,873,196` B）与 `<script id="script-sugarcube">` 之后（`740,219` B）**零字节改动**，否则立即中止并报错。

---

## 第 6 章：关键工程风险、硬性边界与避坑指南

### 6.1 硬性阻断：`KittyEncode` 闭源加密壁垒

根据 `KittyToolingCommon.py:1055-1113` 源码核实，KittyPatcher 支持两类加密 `.mod` 分发格式（Embedded-key 与 Patcher-keyed `_KITTY_DIST_SECRET` + basename 派生密钥），其加解密逻辑完全依赖外部模块 `kitty_encode.py`。**该文件未随公开源码仓库分发**（仅打包在闭源编译的二进制分发体中；`KittyEcosystem v1` 亦未公开此模块，且 v0.7.6 套壳 PDF 甚至删去了相关章节）。

- **工程结论**：对于仅分发加密二进制/密文 `.mod` 且无原作者明文源码授权的 Mod，**属于不可逾越的硬性阻断**。转换工具链必须明确拒绝逆向/破解，仅面向明文 `.mod` 或拥有源码授权的 Mod 作者/维护者开放。

### 6.2 `ModI18N` 汉化共存与 30 字节偏移雪崩陷阱

中文社区玩家几乎必装 `ModI18N-0.8.5e-chs-1.0.0.mod.zip`。若尝试在 `ModI18N` 之前修改原版数据（例如路线 B 在步骤 ③ `afterModLoad` 抢跑），将同时踩中 **2 个致命架构陷阱**：

1. **陷阱 1（注册时序倒挂）**：`registerMod2Addon()` 在步骤 ⑥ 执行，**晚于 `ModI18N` 的步骤 ④ `earlyload`**。因此任何在 `afterModLoad` 执行的桥接器都绝不能依赖 `AddonPlugin.registerMod` 收集 Mod 列表，而必须直接遍历 `gSC2DataManager.getModLoader().getModCacheArray()` 或拦截 `ModLoadController.afterModLoad`。
2. **陷阱 2（`ModI18N` 对 Passage 与 JS/CSS 的不对称匹配算法）**：经源码核查 `ModI18N` 内嵌的 `src/TypeB.ts`：
   - 对 **`.twee` 段落**：调用 `tryReplaceStringFuzzyWithHintIndexComp`，当文本偏移超出 `[-10, +30]` 窗口时，会**回退到 `s.indexOf(v.from, lastIndex)`**，故未改动段落内容仍可正常汉化。
   - 对 **`.js` / `.css` 模块**：调用 `tryReplaceStringFuzzyWithHint`（**无 `IndexComp`，完全没有 `indexOf` 回退！**），仅检查 `v.pos ± 2` 和 `[v.pos - 10, v.pos + len + 30]` 偏移窗口！**一旦在 `afterModLoad` 阶段向任意原版 `.js` 模块插入超过 30 字节或删除超过 10 字节的代码，该 JS 文件内改动点之后的全部 `ModI18N` 汉化词条将集体雪崩失效、退回英文！**

> **避坑铁律**：
> 1. 严禁在 `earlyload` 之前修改原版 `.js`/`.css` 模块文本；
> 2. 所有 JS 逻辑改动优先使用运行期 Hook（`scriptFileList`），必须静态改原版 JS 时一律使用步骤 ⑧ 的 `boot.json.replacePatchList`（执行于 `ModI18N` 之后，且需注意匹配目标文本是否已被 `ModI18N` 汉化，必要时采用双语/正则锚点或基于未汉化代码标识符锚定）。

### 6.3 依赖排序缺失与多 Mod 链风险

源码证实 ModLoader 的 `dependenceInfo` 与 `ConflictChecker` **仅记录日志，既不重排加载顺序，也不阻断启动**（`ModLoader.ts:401` 留有 `// TODO re-order mod list on there`；`DependenceChecker.ts:73` 硬编码 `return true`）。

- **工程对策**：
  - 强耦合的 KittyPatcher 系列 Mod（如依赖 `cm_dependencies.json` 顺序的 CM 子包），建议在转换阶段提供**“多 `.mod` 合编为单一 `.mod.zip`”**模式，由编译器在构建期完成 Phase 0 拓扑排序与内联去重；
  - 需独立分发的联动 Mod，不得依赖加载顺序，改由运行期 SugarCube 事件阶段（`earlyload` → `preload` → `:storyinit` → `:storyready`）或轮询/事件回调解耦。

### 6.4 ASI 拼接、`JsPreloader` 与工具链净化红线清单

1. **`scriptFileList` 必须以分号 `;` 开头**：因 `WhoIsHere-1.0.0.mod.zip` 的 `wihscript.js` 末尾实测缺少分号，跨 Mod 合并输出时，无前导 `;` 的 IIFE `(() => { ... })()` 会触发 ASI 语法崩溃并最终拉响 SafeMode。
2. **`earlyload` / `preload` 严禁前导 `;` 或前导注释**：`JsPreloader.ts:102` 将脚本内容直接包裹为 ``(async () => {return ${content}\n})()``。若脚本开头出现 `;` 或单行注释 `// ...`，将导致 `return ;` 提前返回或产生语法错误！必须直接以表达式或函数体（如 `(() => { ... })()`）顶格开头。
3. **禁止依赖 Addon `ReplacePatcher` 与 `TweePrefixPostfixAddon`**：前者存在 `c.js` 校验短路 Bug，后者为三重死代码。静态删除一律使用核心 `boot.json.replacePatchList`（`to: ""`）或 `TweeReplacer` 空捕获组绕过法。
4. **严禁覆盖原版 75 JS / 11 CSS 精确文件名**：参见第 3.3 节，`scriptFileList` 必须带唯一 Mod 命名空间前缀。
5. **`.twee` 段落名字符集红线与 HTML 实体反转义**：`ModZipReader.ts` 的 `Twee2Passage` 正则 `/^(:: +((?:[^:"\\/\n\r\[\] ]+ *)+)...)/gm` 严禁段落名包含 `: " \ / [ ]`，命中者须降级为运行时 `updatePassageDataMany`；且所有由 KittyPatcher 源码转入 `.twee`/`TweeReplacer` 的 Passage 内容必须精确执行一次 HTML 实体反转义并剥离 `<e>` 标签，防止出现 `&amp;lt;&amp;lt;` 双重转义乱码。
6. **旧存档兼容兜底**：仅注入 `StoryInit` 的 `Add Variable`/`Add StoryVar` 在读取旧存档时不会重跑，生成的运行时初始化脚本宜同时挂接 `Save.onLoad.add`（或 `:passagestart`）对未定义 `$` 变量执行幂等默认值兜底。
7. **C# 辅助工具链输出净化红线**：调用 `KittyEcosystem v1` 原生二进制做预处理或局部差分时，严禁信任 `KittyPatcher` 恒 `0` 退出码，必须剔除 3B UTF-8 BOM 与宿主机绝对路径，并对 `KittyValidate` 遇重复 Replace 块抛未捕获 `ArgumentOutOfRangeException` 做好异常隔离。

### 6.5 框架转换 vs 游戏版本移植

必须严格区分两类工作：
- **框架转换（本报告范畴）**：将已适配目标游戏版本（如 `v0.8.5e`）的 KittyPatcher / `KittyEcosystem v1` `.mod` 转换为同版本的 CoT ModLoader `.mod.zip`；
- **游戏版本移植**：将针对旧版 CoT（如 `v0.7.x`）编写的 `.mod` 迁移至 `v0.8.5e`。若原 `.mod` 的文本锚点或函数签名在 `v0.8.5e` 中已变更，框架转换器只能通过基准 HTML 精确报错定位失配点，版本逻辑迁移仍需人工介入（对应原生态的 `KittyPort` 职责）。

---

## 第 7 章：工程落地路线图与三层验证体系

### 7.1 四阶段工程落地路线图

| 阶段 | 核心目标 | 关键交付物与里程碑 |
| :---: | :--- | :--- |
| **Phase 1：Canonical 基准提取与超集解析器** | 构建权威基准索引与 `.mod` 超集 AST 解析器 | 1. 从 `CourseOfTemptation-ModLoader-v0.8.5e-2.101.1.html` 提取 75 JS、11 CSS、5,562 Passage 的只读索引库；<br>2. 实现覆盖全部 35 指令 + Legacy `~~/~` + 13 守卫的 `kp2ml` 解析器（补齐 `KittyDiffAssist` 缺失的 5 个 token 与 `IfVersionAtLeast`，吸收 v0.7.5 `_is_in_script_block`/脚本区引号回退规则，并实现 `Clone Passage` 三方超集语法兼容）；<br>3. 可选集成原生 `KittyModConverter` 辅助预处理旧版 Legacy `~~/~` 语法，以及 `KittyValidate` 做辅助预检（须包裹异常捕获以防重复 Replace 块触发 `ArgumentOutOfRangeException`）。 |
| **Phase 2：T1 静态编译器 + 受控路线 D 协处理器** | 打通常规与复杂文本锚点 `.mod` 端到端转换 | 1. 实现双端语义修复发射器（`Merge Into Object`、`Clone Passage`、`Add StoryVar`、`Hook`、`Replace In All Passages`、`IfVersionAtLeast`）；<br>2. 集成受 AST 白名单门禁 + 8 类黑名单 + 5 条强制净化规程管控的路线 D（C# Oracle 局部差分协处理器），自动剥离 `#75 worldgen.js`/`#11 style.css` 尾部追加块；<br>3. 自动生成合法 `boot.json` 与 `migration-report.md`。 |
| **Phase 3：轻量运行时桥接（路线 C 完整形态）** | 支持动态守卫与多 Mod 联动生态 | 1. 实现 <5 KB 的 `kp-runtime.js`（符合 `JsPreloader` 无前导 `;`/注释规范）；<br>2. 支持 `IfModLoaded`、`Add/Remove Tag`、`Rename/Move Passage`、旧存档 `Save.onLoad.add` 兜底及多 `.mod` 拓扑合编模式。 |
| **Phase 4：CI 三层自动化验证、交叉校验与打包** | 建立防回归与多 Mod 共存质量门禁 | 接入 `cot_pack.py` 规范打包、原生 `KittyTest` 行为交叉对照（辅助）与 ModLoader 三层自动化验证流水线（最终准入标准，见 7.2 节）。 |

### 7.2 三层自动化验证、原生工具辅助与打包规范

原生 `KittyEcosystem v1` 工具（`KittyModConverter`、`KittyValidate`、`KittyTest`）可作为**构建期预处理与行为交叉验证的辅助手段**（注意：`KittyValidate` 遇重复 Replace 块存在未捕获 `ArgumentOutOfRangeException` 异常，且原生 `KittyPatcher` 失败退出码恒为 `0`，**均不可作为最终准入依据**）。

每一个由转换器产出的 `.mod.zip`，交付前必须通过以下 **ModLoader 三层强制门禁**：

1. **Tier 1：静态规范与语法校验（秒级）**
   - `boot.json` Schema 校验：检查必需字段、验证 `scriptFileList`/`styleFileList` 无原版 75 JS / 11 CSS 同名冲突、禁止引用已废弃/死代码 Addon（`TweePrefixPostfixAddon`、`ModuleCssReplacer`）；
   - JS 语法与红线检查：对所有 `scriptFileList` 校验**强制前导 `;`**、零 UTF-8 BOM、零宿主机绝对路径残留，并执行 `node --check`；对 `earlyload`/`preload` 校验**无前导 `;` 与前导注释**并模拟 `(async () => {return ${content}\n})()` 编译检查；
   - `TweeReplacer` 规则校验：拦截 `replace: ""` falsy 陷阱，检查正则语法合法性。
2. **Tier 2：`jsdom` 单元测试（秒级）**
   - **ASI 拼接压测**：将待测 Mod 脚本拼接在模拟的“末尾无分号 `wihscript.js`”之后，验证零语法错误；
   - **幂等性与运行期 Hook 验证**：验证多次执行无重复绑定、多 Mod 链式 `Hook` 完整透传 `this`/`arguments`/返回值（含默认/解构/`...rest` 参数）；
   - **语义等价对比**：对 `Add StoryVar`、`Merge Into Object`、`Add Events`、`Replace In All Passages` 等指令验证状态与预期一致（可对照 `KittyTest` 断言用例做交叉校验）。
3. **Tier 3：真实宿主 Headless Chromium CDP 冒烟与共存测试（分钟级）**
   - 在真实 `CourseOfTemptation-ModLoader-v0.8.5e-2.101.1.html` 中，同时侧载 **目标转换包 + `ModI18N-0.8.5e-chs-1.0.0.mod.zip` + `WhoIsHere-1.0.0.mod.zip`**；
   - 断言：零未捕获 console 异常、成功触发 `:storyready`（未进入 SafeMode）、抽样校验原版 JS/Passage 汉化率无雪崩下降、验证目标 Mod 核心功能及旧档兜底生效；
   - 通过后使用标准打包脚本（如 `cot_pack.py`）封装为发布态 `.mod.zip`（确保 ZIP 根目录直出 `boot.json`、UTF-8 无 BOM 编码、剔除开发期临时文件）。

---

## 第 8 章：源码级与沙盒证据索引及验收勘误速查表

### 8.1 核心源码与沙盒实证定位索引

| 研究对象 | 关键文件与行号 / 偏移 / 实测标识 | 核心实证结论 |
| :--- | :--- | :--- |
| **v0.7.1 指令、守卫与 Fallback** | `KittyPatcher_v0.7.1.py:960-1030, 1037-1080, 1253-1270, 1275-1315` | 35 条指令 + Legacy `~~/~` + 13 种守卫；缺 `KittyDiffAssist.py` 覆写为旧 30 项表且漏 `IfVersionAtLeast` |
| **v0.7.1 核心缺陷与 `Add Function`** | `KittyPatcher_v0.7.1.py:1118, 1188-1203, 1971-2013, 2565-2588, 4181-4265, 4307-4360, 4850-4888, 5218-5229, 5289-5291, 5365, 5408-5419` | `Clone Passage`/`Add StoryVar` `KeyError`、`Replace In All Passages` 0 匹配、`IfVersionAtLeast` 恒真、`Hook around:` 无参 IIFE、`Merge Into Object` 扁平正则、`Add Function` Phase 4(0) 原地注入 |
| **`KittyToolingCommon.py` (v0.7.2) 与加密** | `KittyToolingCommon.py:3, 16, 603, 1055-1113` | 与 v0.7.1 仅 3 行差异（`v0.7.2`、`MAX_REGEX_CACHE = 4000`）；`KittyEncode` 依赖未公开分发的 `kitty_encode.py` |
| **v0.7.6 缓存、日志清空、备份与水印** | `KittyPatcher_v0.7.6.py:379-460, 483-484, 3880-3883, 6962, 7098-7158` | SHA-256 缓存漏 `cm_dependencies.json`/sidecar/`[load_order]`；`patch_html_file` 开头清空 `_log_buffer` 丢 `load_mods` 告警；`backup/` 空壳；BS4 水印仍硬编码 `"v0.7.1"` |
| **v0.7.6 `IfVersionAtLeast` 与 30 项 Fallback** | `KittyPatcher_v0.7.6.py:1492-1503, 1588-1621` | 仍读 Tweego `creator-version="2.1.1+81d1d71"`；缺 `KittyDiffAssist.py` 仍覆写回 30 项指令表且 `_GUARD_LINE_RE` 漏 `IfVersionAtLeast` |
| **v0.7.6 `mod_list` 同锚点失效** | `KittyPatcher_v0.7.6.py:3235-3250, 3998-4005` | `mod_dict.update()` 覆写前值，遍历 `mod_list` 查 `mod_dict[_ml_old_key]` 导致 F1 丢失、F2 重复应用两次或双双判败 |
| **v0.7.6 `Clone`/`StoryVar`/`Merge` 缺陷** | `KittyPatcher_v0.7.6.py:1394, 2751-2760, 4810-4828, 6098, 6254, 6661, 6806` | `Clone Passage` 仅认 `As [Dst]`；`Clone`/`StoryVar` 仍写 `'guards': {}` 必抛 `KeyError`；`Merge Into Object` 仍为扁平正则 |
| **v0.7.6 陈旧偏移截断与 0 调用死代码** | `KittyPatcher_v0.7.6.py:3787, 6027, 6122, 6179-6209, 6238` | `_reassemble_html` 0 调用死代码；`replace_in_all_passages` 扫整个 `open_tag` 且命中 ≥2 段落时截断 `<tw-passagedata>` 开标签（同类陈旧 `_passage_meta` 偏移波及 `move`/`wrap`/`add_storyvar`） |
| **v0.7.6 `Hook` 解构、`around:` 与多重死代码** | `KittyPatcher_v0.7.6.py:6307-6343, 6366-6374, 6377-6392` | 朴素 `params.split(',')` 破默认/解构/`...rest` 形参；`around:` 无参 IIFE 丢 `return`；第 2+ 个 Hook 插在 `return` 后永不可达且 `_result` 未定义 |
| **`KittyEcosystem v1` (C# v1.0.0) 沙盒实证** | Linux/Win/Mac 原生 8 工具 + 31 MB 基准 HTML 实测（KE-2 ~ KE-11） | 冷跑 `1.54s~1.73s`；未触碰区域（`<tw-storydata` 前 `12,873,196` B、`script-sugarcube` 起 `740,219` B、73/75 JS、10/11 CSS、5,561/5,562 段落）100% 原样；`Failed: -2/-1`、`Replace In All Passages` 静默 0 修改报 `exit 0`、`saveStateFields=True`/`tryDraftOnAutoSave=False`、`IfVersionAtLeast [99999.0.0]` 恒真、UTF-8 BOM、绝对路径泄漏、失败退出码恒 `0`、`KittyValidate` 重复 Replace 块抛 `ArgumentOutOfRangeException` |
| **文档回退与打包/复杂度实证** | `README_for_Ecosystem.md:181, 189`, `KittyPatcher_v0.7.6 Guide G/M.pdf`, `kittypatcher_complexity.html`, 三平台 ZIP | PDF 为 v0.7.4 正文套壳并删去 v0.7.1 新特性章节；三平台 ZIP 均漏 PDF 与 `cm_dependencies.json`；复杂度 HTML 为 5 列对比（同大 O，C# 单 `StringBuilder` 峰值内存 ~2x vs Python 4–5x） |
| **ModLoader 合并与缓存** | `SC2DataManager.ts:288-314`, `MergeSC2DataInfoCache.ts:8-26, 54-65`, `SC2DataInfoCache.ts:45-50, 90-122, 212`, `ModZipReader.ts:602-618` | 跨 Mod `concatMerge`、合入原版 `replaceMerge`、注释中多出的 1 个示例 `<tw-passagedata>` |
| **核心与 Addon 补丁器** | `./src/BeforeSC2/ReplacePatcher.ts:9-36`, Addon `ReplacePatcher.ts:72-106` | 核心 `replacePatchList` 用 `lodash.isString` + 回调替换；Addon 版有 `c.js` 短路 Bug |
| **依赖检查与脚本预加载** | `ModLoader.ts:401`, `DependenceChecker.ts:73`, `JsPreloader.ts:102` | 依赖仅日志无重排；`earlyload`/`preload` 包裹为 `(async () => {return ${content}\n})()` |
| **`ModI18N` 匹配算法** | `ModI18N` 内嵌 `src/TypeB.ts` | Passage 有 `indexOf` 回退；JS/CSS 无回退仅 `[-10, +30]` 窗口 |
| **CoT 宿主与 APK 偏移** | `CourseOfTemptation-ModLoader-v0.8.5e-2.101.1.html` / `.apk` | 总长 `31,058,527` B；`script-sugarcube` 偏移 `30,248,643`；APK 时间戳差异偏移 `31,046,466`（9 B） |

### 8.2 验收勘误速查表（常见文档/初稿误区 vs 双端独立验收真相）

| 序号 | 常见误区 / 文档错误说法 | 源码级与沙盒独立验收真相（权威口径） |
| :---: | :--- | :--- |
| **1** | CoT 原版包含 5,563 个段落 | 精确为 **5,562 个**真实 `<tw-passagedata>`（多出的 1 个是 `SC2DataInfoCache.ts:212` 源码注释示例）。 |
| **2** | `Merge Into Object` 递归深合并 JSON 且强制双引号键（Guide M p.31） | Python 版为按行正则扁平追加（外层 `{}`、多行嵌套、无尾逗号破语法）；C# 版原样插在 `{` 后且**不补逗号不去重**，连扁平多行都产生 `SyntaxError`。 |
| **3** | `Add Function` 在 Phase 7 注入，同批次 `Replace Function` 无法命中（Guide M p.17/23） | 实为 Phase 4 优先级 `0` 原地注入，同批次 `Insert Into`/`Replace In`/`Replace Function` 与 `Hook` **均可命中**。 |
| **4** | `scriptFileList` 写原版同名文件会拼接到原版末尾 | 跨 Mod 同路径才是 `concatMerge`；合入原版是 `replaceMerge`——精确同名会**整文件覆盖原版**且因 `id=0` 移至末尾；带子目录前缀则独立运行但触发 `noPathCache` 重名告警。 |
| **5** | 用 Addon `ReplacePatcher` 或 `TweeReplacer` 的 `replace: ""` 做静态删除 | Addon `ReplacePatcher` v1.3.0 仅因 `c.js` 笔误偶然放行 `""`；`TweeReplacer` 存在 falsy 陷阱。**静态删除正道是核心原生 `boot.json.replacePatchList`**（合法支持 `""` 且回调免疫 `$&`/`$'` 污染）。 |
| **6** | 在 `afterModLoad` 抢跑 `ModI18N` 修改原版 JS 可安全共存 | **双重致命陷阱**：① `registerMod2Addon` 晚于 `earlyload`；② `ModI18N` 对 JS/CSS 无 `indexOf` 回退，提前插入 >30 字节会导致该 JS 文件后续全部汉化雪崩失效。 |
| **7** | 可用 `TweePrefixPostfixAddon` 实现 `Prepend/Append/Wrap Passage` | 该 Addon 为**三重死代码**（`registerMod` 空实现、`WikifyTracer` 0 调用点、回调丢弃返回值），完全不可用。 |
| **8** | `dependenceInfo` 能控制 Mod 加载顺序；`earlyload` 也应加前导 `;` | `dependenceInfo` 仅记日志不重排；`scriptFileList` 必须前导 `;`（防 `WhoIsHere` ASI 事故），而 `earlyload`/`preload` **严禁前导 `;` 与注释**（防 `JsPreloader` `return` 截断）。 |
| **9** | `KittyEcosystem v1`（C# 重写）引入了新指令集或改变了转换硬边界 | 仍为离线整包 HTML 静态重写与 **35 指令 + Legacy `~~/~` + 13 守卫**，T1/T2/T3 边界、`script-sugarcube` 限制与 `KittyEncode` 加密硬阻断 **0 改变**。 |
| **10** | v0.7.6 `mod_list` 与 v0.7.3 多重 `Hook` 修复已解决多 Mod 冲突 | **双端均失效**：`mod_list` 在 Python 中重复应用 F2 或双判败、在 C# 中 last-wins 丢 F1 并输出 `Failed: -2/-1`；多重 `Hook` 在双端均将第 2+ 个 hook 插在 `return` 后成为永不可达死代码且 `_result` 未定义。 |
| **11** | `Add StoryVar` 在新生态中已改用 `tryDraftOnAutoSave`（`README_for_Ecosystem.md:189`） | **证伪**：C# 二进制字符串表实查 `saveStateFields=True`、`tryDraftOnAutoSave=False`，双端仍在向 CoT 不存在的 `setup.saveStateFields` 注册字段。 |
| **12** | `Clone Passage` 语法统一为 `Clone Passage [Src] As [Dst]:`（`README_for_Ecosystem.md:181`） | **三方语法分裂**：README 写法两端都不认；Python 仅认 `Clone Passage [Src]: As [Dst]`（且抛 `KeyError` 崩溃），C# 仅认 `Clone Passage [Src]: Dst`。`kp2ml` 须超集兼容三者。 |
| **13** | `Replace In All Passages` 在 v0.7.6 / C# v1.0.0 中已修复可用 | **双端皆坏**：C# 版未实现却静默 0 修改谎报 `Failed: 0, exit 0`；Python v0.7.6 扫整个 `open_tag` 且因 `_reassemble_html` 为死代码导致命中 ≥2 段落时截断破坏 `<tw-passagedata>` 开标签 HTML。 |
| **14** | `KittyPatcher_v0.7.6 Guide G/M.pdf` 是最新完整权威文档，三平台 ZIP 均内置文档与依赖表 | 双 PDF 实为 **`v0.7.4` 正文套 `v0.7.6` 封面**且逆向删去 v0.7.1 新特性章节；三平台 ZIP 均漏装 PDF 与 `cm_dependencies.json`。 |
| **15** | C# `KittyPatcher` 退出码 `0` 即表示全部补丁成功 | **严重误区**：C# 版失败时退出码恒为 `0`，且会向 HTML/日志写入 UTF-8 BOM 及泄漏宿主机绝对路径；必须以 AST 预检 + `FailsPatchLog.txt` + 净化审计为准。 |
| **16** | 可直接用路线 D（C# Oracle Diff）作为“100% 保真主编译器”或“D 主 C 辅” | **严禁**：路线 D 仅能在**路线 C 主干**内部担任受 AST 白名单、8 类黑名单与 5 条强制净化规程管控的 Phase 1/2 复杂文本锚点差分协处理器。 |
