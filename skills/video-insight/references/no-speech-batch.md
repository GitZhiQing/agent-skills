# video-insight 无口播与批量分支

按需加载：下列条件之一成立时读取——pipeline 报告 `branch: no_speech`；用户说明纯 BGM / 无口播 / 文案在画面上；点名提取画面文案；一次给多条视频或要求对比。

## 1. 无口播分支 · 画面文案提取

**触发**（任一）：
- pipeline 报告 `branch: no_speech`（无音轨，或 ASR 正常跑完但零文本——纯 BGM 无人声的客观信号；pipeline 已自动切换并直通跑完 b1~b3）；
- 用户开局就说明是纯 BGM / 无口播视频、文案在画面上；
- 有口播但用户点名「提取画面文案 / 画面文字」——同走本分支，成稿与 transcript 对照（漏字/删改类问题恰来自这里）。

pipeline 自动完成：b1 粗筛（0.5fps overview 拼版）→ b2 时间轴（帧差 + `screen_segments.py` 逐屏区间：换屏=事件、停留=静止期）→ b3 精读（`frames`：每屏一帧抓到 evidence/keyframes/；`ocr`：screen_ocr + 自动组装成稿）。`suspect_no_speech`、uniform 兜底等信号在报告 notes 里提示。剩余步骤：

| 步骤 | 执行者 | 产出 |
| --- | --- | --- |
| b0 告知门 | 模型（事后告知） | 见下 |
| b1 目检纠偏 | 模型（事后抽查） | 见下 |
| b4 成稿 | frames：模型逐屏读帧图写成 transcript.screen.json，SRT 交给 `screen_srt.py` 渲染；ocr：pipeline 已组装 | transcript.screen.srt/.json |
| b5 分析 | 模型，读 transcript.screen.* 与 data/timeline.md 按 `SKILL.md` §3；成稿后单步重跑 `timeline.py --output-dir <OUT>` 刷新时间轴 | analysis/01-画面文案稿.md（台账）、analysis/REPORT.md |

**b0 告知门（告知即走，矛盾才停）**：看到 `branch: no_speech` 后向用户告知「检测为无口播视频（证据：<reason>），文案在画面上，已改用画面文案提取，成本预估 60–150 万 token」后**继续，不等许可**（客观判定无替代路径——文案只能来自画面，问许可是过度门禁；manifest `declaration` 块的 `no_speech_switch` 已由 pipeline 记录，无人值守同样告知内容写入报告头部）。**矛盾证据才是硬停点**：粗筛显示说话头/采访嫌疑、或 `suspect_no_speech: true` → 停下呈报矛盾证据，等用户定夺（检查音频质量 / 换转写配置 / 仍走画面分支）。
**b1 事后目检纠偏**：读 evidence/overview/ 拼版确认文字卡形态、文案区域（居中/底部/多区）、估屏数——若显示画面其实是说话头/采访（ASR 可能漏检），**不硬切**，按矛盾证据停下呈报等用户定夺。pipeline 直通意味着异常场景下 b2/b3 的采集成本已花掉，但远低于省下的模型编排轮次，属可接受代价。
**统计与目检矛盾 → 模型决策重分段**：stats 里的分段统计事实（n_events / n_stills / n_screens / mean_screen_s 等）与 overview 目检屏数对不上时，不要硬读图——决策重分段：连续动画吃掉静止期（典型：stills 为 0 且事件密集）→ `screen_segments --mode uniform`；锚点超限被拒（`--mode event` 会 exit 2 报计数，不静默降级）→ 调 `--min-screen-gap` 或升 `--max-screens`。uniform 段的 `events_in_segment` 是补抓候选锚点：疑有整屏被采样跳过时 `grab_frames --range` 定点补齐，再拼版复核。
**精度与合并**：屏起止来自帧差（实测）；uniform 兜底模式（连续动画、无静止期）的时间一律写「约」（报告 notes 会标注）；ocr 组装稿已合并同文相邻屏（打字机拆屏，`merged_from` 可回溯）并按置信度三档标注可读度（清晰 ≥0.90 / 低置信 0.50–0.90 / 不可读 <0.50，阈值待实测校准）；frames 路径成稿时可读度用模型读图三档（清晰 / 放大后可读 / 不可读），同文屏合并由模型做，读不清的字如实标「不可读」，禁止猜写。

## 2. 多视频任务

用户一次给多条视频（本地文件 / B站链接 / 转写稿混排），或要求「都分析」「对比这几条」时：

**① 确认门一次覆盖整批**：档位与交付形态仍走 `SKILL.md` §0，但批内同档时**一次确认整批**——确认门说明条数与总成本（单条成本 × N），不逐条问。用户要拆档（如「前 3 条 L1、后 2 条 L2」）→ 分两次 pipeline 调用，各跑各的子集；领域热词混杂（finance + tech）同理拆批。禁止「逐条过一遍确认门」的假勤奋。

**② 采集一条命令全批**：`pipeline.py <输入1> <输入2> ... --tier <档位>` 或 `--batch 清单.txt`（长清单先落文件再引用，避免超长命令行）。要点：

- 每条独立归档在 `<批根>/<slug>/`（默认批根 `<cwd>/video-insight/`，同名输入自动加 `-2` 后缀），manifest 各自独立；
- **失败隔离**：单条失败不阻塞其余，批报告 `results[]` 列明每条状态与失败原因；修复后**重跑同一条命令**，幂等只补失败条目；
- `--jobs N` 可选并发（默认 1 串行，对 ASR 配额友好；转写是轮询等待型，并发能显著缩墙钟时间）；
- 收尾输出**批报告**（stdout 一份 + 落盘 `<批根>/batch-report.json`）：每条的 branch / stats / ready / ai_next 一屏总览——不要逐条重读各 OUT 的 manifest 汇总。

**③ 分析逐条、横向可选**：逐视频按 `SKILL.md` §3 / 本文件 §1 / `SKILL.md` §4 分析，各 OUT 独立产出 analysis/REPORT.md（目标为对比时每条出精简版）。用户要「对比 / 找共同点 / 差异 / 哪条更好」时，追加跨视频对比文档（结构骨架差异、话术模板复用、钩子与节奏对比、数据一屏矩阵），**落 `<批根>/COMPARE.md`，不塞进单视频 OUT**——批级产物与单视频产物分层。

**④ 交付两层**：批任务默认两层交付——批级总览（各条一句话结论 + 关键数据矩阵 + 分报告索引）+ 各视频自己的 analysis/。对话内摘要交付时同样先给总览再按需展开单条。
