# deep-research

先校准、再消耗调研资源的深度调研 skill：开工先做有界现状扫描，再用一轮主题校准确认研究对象、视角/产出类型、侧重与不包含，确认后自主执行。产出精简可读的 **REPORT.md**（正文 + 紧凑来源表 + 精简元信息）与同目录 **EVIDENCE.md**（来源登记与证据审计层），落盘于当前工作区的 `research/<YYMMDD>-<主题>/`。需要研究源码时文档优先，确需代码行为验证才把仓库 clone 到该目录的 `sources/` 并固定 commit SHA，再基于本地源码分析给出文件:行号证据。

## 何时触发

- 触发词："帮我调研""深入研究""全面了解""对比分析""查清楚…的现状""源码分析" "research" "deep research"等；
- 或问题术语有歧义、领域冷门、表述模糊时主动使用；
- 不触发：一次搜索可答的单点查询、只需阅读已给出的代码片段或单点调试、用户明确要求不联网且不涉及源码分析。
- 不适用：无人值守 / 批量自动化调研——主题校准需要用户回应，无人确认就不执行。
- 前置条件：用户能在场的交互会话；宿主声明自主执行或用户无法回应时，主题校准无回应即停止，不降级执行。

## 工作方式

只有一轮用户交互（主题校准）：

1. **现状扫描（联网，有界）**：按问题宽度自适应 2~8 次，搜索+抓取硬上限 10 次；按视角分层查询，产出 5~10 条带链接、带视角标签的现状速览，标明"校准用，不是调研结论"。
2. **主题校准（唯一交互轮）**：先复述用户原话与理解，再给一段现状速览和 2~4 个「对象/视角/侧重/不包含」方向（含推荐与理由）。用宿主原生的提问/选择工具，或直接用文字讲清楚都行，信息完整比形式重要。确认后直接执行；想调整就在这一轮里补扫再校准；交给你决定就按推荐来并记下假设；取消或无回应就停下。
3. **执行（自主推进）**：确认后在当前工作区 `research/<YYMMDD>-<主题>/` 里建 `EVIDENCE.md`，直接按口径推进；投入按复杂度自判，可选并行子代理，写作由主代理一次完成；之后不设计划确认，也不再回问，矛盾与假设如实登记。

交付与可读性：

- 交付闸门：主题校准未确认时，不创建输出目录、EVIDENCE.md 与 REPORT.md。
- 报告结构：一句话答案 → 关键结论 3~5 条（带引用）→ 主要发现 3~5 节 → 边界与未覆盖 → 紧凑来源表 → 精简元信息；正文字数预算（单点 ≤500 / 常规 ≤1500 / 复杂硬顶 2500 字，不含来源表）。
- 可读性靠内容检验而非词句禁令：每段有具体信息或非显然判断；先写后改（反向提纲 + 删 20~30% 铺垫重复）；不设禁词表与微观句式强制。
- 证据与审计：EVIDENCE.md 增量登记 S# 来源与源码快照 C#，交付后保留；外部引用用上标参考式链接 `<sup>[S#]</sup>` + 紧凑来源表 + 文末定义区，报告自包含。
- 完整协议见 [SKILL.md](SKILL.md)。扫描与主题校准参考见 [references/calibration.md](references/calibration.md)；执行与源码习惯见 [references/execution-discipline.md](references/execution-discipline.md)；并行参考见 [references/parallel-research.md](references/parallel-research.md)；报告写法、正例样例与 EVIDENCE 底账见 [references/delivery-template.md](references/delivery-template.md)。

## 源码调研

- **识别（docs-first）**：优先文档；实现原理 / 架构 / 调用链 / 行为溯源 / 源码对比，或答案必须靠代码行为验证时才获取源码。
- **获取与固定**：主题校准确认后 clone 到 `research/<YYMMDD>-<主题>/sources/<repo>/`，记录完整 commit SHA；已有本地仓库 HEAD 与所需 ref 一致才原地复用。
- **本地分析**：只读，不执行仓库内安装 / 构建 / 测试脚本；代码结论用 `[C#:path:line]` 引用，报告中渲染为固定 SHA 永久链接（点开即落在分析版本的对应行），区分源码实证 / 文档说明 / 推断。获取失败按降级规则记录并声明未本地核验。

## 输出目录与命名

- 默认写到当前工作区 `research/<YYMMDD>-<主题>/`（用户显式指定目录时从指定），不搞目录候选确认；创建失败如实说明。
- `YYMMDD` 取创建当天（跨日不改名）；主题 slug 简短可读（≤30 字符、短横线连接、中文可用、禁空格/标点/分隔符）；同日同主题重复调研追加 `-2`、`-3`；报告内日期用 `YYYY-MM-DD`。
- 目录终态：`REPORT.md` + `EVIDENCE.md`（+ `sources/`）。

## 环境前提与可选协作

- **环境前提**：宿主具备某种 web 搜索 / 抓取能力——原生 WebSearch / WebFetch 类工具，或任一已安装的 web 搜索 / 抓取 skill。不预探测环境；直接使用当前可用工具，无 web 且无法从本地源码回答时如实终止。
- **可选并行**：宿主有子代理类工具且子主题独立时并行调研，否则单线程；写作永远单代理。
- **可选协作**：具体用哪个搜索工具按当前会话可用能力决定，本 skill 不绑定实现；无论选用哪种通道，都按 SKILL.md 内联纪律执行（调用间隔 ≥2 秒、限流退避重试、同 URL 不重复抓取）。
- **源码调研**：需要时直接尝试 git 或官方源码包；失败按降级规则记录，不索要凭证。

## 安装

把这句交给你的 Agent（它会自己安装并验证）：

```text
安装 GitHub 仓库 GitZhiQing/agent-skills 里的 deep-research skill：优先 `npx skills add "GitZhiQing/agent-skills/deep-research"`；不可用则 clone 仓库后执行 `bash scripts/skills-link.sh deep-research`，再用 `scripts/skills-doctor.sh` 验证并汇报结果。
```

直接用命令行安装：

```bash
npx skills add GitZhiQing/agent-skills/deep-research
```

```text
/plugin marketplace add GitZhiQing/agent-skills
/plugin install deep-research@agent-skills
```

手动分发与卸载见[仓库 README](../../README.md#安装)。

核心路径纯提示词、无运行时依赖。

## 文档

- [SKILL.md](SKILL.md) — 协议正文（权威来源，含阶段要点与主题校准思路）
- [references/calibration.md](references/calibration.md) — 现状扫描、主题校准选项设计、失败回退与反模式
- [references/execution-discipline.md](references/execution-discipline.md) — 执行节奏、EVIDENCE 登记、源码六步、安全
- [references/parallel-research.md](references/parallel-research.md) — 可选并行子代理协议
- [references/delivery-template.md](references/delivery-template.md) — REPORT.md / EVIDENCE.md 结构、引用、可读性规格与正例样例
- [docs/SPEC.md](docs/SPEC.md) — 设计与决策依据
- [docs/TESTS.md](docs/TESTS.md) — 验证场景

许可：MIT（[LICENSE](LICENSE)）。
