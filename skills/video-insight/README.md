# video-insight

把一条视频变成可信、可回溯、随用户目标组织的结构化洞察。先判形态（口播营销 / 知识讲解 / 访谈对话 / 叙事记录 / 演示教程 / 文字卡），再按用户的目标（看懂、学用、诊断、质检、对比）组合出一份带证据配图的 `REPORT.md`；只想知道"讲了什么"时走对话内速览。L1 文案档凭转写做内容骨架、话术与主张核查，L2 画面档叠加帧证据回答"画面有没有接住口播、字幕排版有没有硬伤、标注时机对不对"。纯 BGM 无口播、文案烧在画面上的视频有完整分支：帧差定位每屏文案的起止，逐屏读图（或 OCR 回退）还原画面文案轨。

## 何时触发

- 用户要求分析一条视频的内容、结构、话术，或提出「拉片」「画面分析」「音画对齐」「节奏分析」「字幕排版检查」；
- 无口播 / 纯 BGM / 文案在画面上的视频，或点名「提取画面文案 / 画面文字」；
- 只要意图是理解或评估一条已有视频即适用——未说"分析"二字同样触发；只想知道讲了什么时走速览；
- 需要独立于分析的转写字幕文件、或要求生成素材 / 剪辑时不适用（见边界）。

## 工作方式

两档加速览，成本差约 3–8 倍。执行链：`doctor.py` 自检 → **单轮开工确认门**（[SKILL.md](SKILL.md) §0：环境事实 + 理解与目标 + 交付形态 + 档位推荐与理由；回应只有确认 / 调整 / 显式委托）→ `pipeline.py` 一条命令完成机械采集（取链 / 转写 / 探测 / 无口播分支 / L2 基础证据 / 时间轴，幂等可重跑，收尾报告带 branch / stats / digest / ai_next）→ 模型判形态、按目标选模块、写 `analysis/REPORT.md`。

| 档位 | 做什么 | 实测成本 |
| --- | --- | --- |
| L1 文案档 | 转写 → 校对 → 时间轴 → 有音轨时采停顿/响度 → 内容骨架 / 话术 / 主张核查 / 文案层问题；可选 `--overview` 看一眼画面 | 约 6–10 分钟、40–130 万 token |
| L2 画面档 | 追加抽帧拼版、帧差（整帧 + 网格）、定帧与胶片条、局部放大、音频三层检测、区域取色；模型写取证脚本一次跑完定点取证 | 约 30–40 分钟、330–480 万 token |
| 速览 | L1 采集 + 对话内回答，不落报告；理解型请求不进确认门 | 约一次转写（预估，未实测） |

- **证据图**：拼版 / 字幕网格 / 胶片条每格烧有时间标，按读图上限（长边 2000px）出图；网格帧差对带颗粒噪声的实拍画面和小标注都有效，事件带位置。
- **脚本化取证与问题清单**：`scripts/evidence.py` 是可 import 的取证 API（`--api` 打印一页卡片），L2 定点取证写成一个脚本一次跑完；`issue()` / `issues` / `check` 把问题结构化、渲染并校验证据与配图链接。
- **无口播 / 批量**：无口播分支（帧差逐屏 + 读图 / OCR 回退）与多视频批量（清单、失败隔离、批报告、可选并发）的完整协议见 [references/no-speech-batch.md](references/no-speech-batch.md)。
- **判断纪律**：实测 / 约 / 推断三档表述、交付前自检见 [references/evidence-discipline.md](references/evidence-discipline.md)。
- **经验闭环**：判断类经验沉淀在 `memory/`，开工检索、失败先查、收尾写回，动作稳定后固化成脚本或毕业进代码，见 [SKILL.md](SKILL.md) §5 与 [memory/INDEX.md](memory/INDEX.md)。

每个脚本把运行状态与产物清单写进 `manifest.json`，归档失败会在校验中直接暴露。

## 边界

- 不做：独立于分析的转写 / 字幕服务（转写只作为内部分步）、非 B站 链接的视频下载、素材生成、剪辑、通用"图片转文字"（OCR 仅限无口播分支回退）、HTML 报告（报告是 Markdown，需要 PDF 时交给任意 Markdown 转 PDF 工具）；
- 链接支持矩阵以实测为准：B站 支持（顺带保存标题等平台元数据）；抖音 / 小红书 / 快手 / 视频号 不支持，`fetch.py` 会拒绝并给出手动下载指引。

## 安装

把这句交给你的 Agent（它会自己安装并验证）：

```text
安装 GitHub 仓库 GitZhiQing/agent-skills 里的 video-insight skill：优先 `npx skills add "GitZhiQing/agent-skills/video-insight"`；不可用则 clone 仓库后执行 `bash scripts/skills-link.sh video-insight`，再用 `scripts/skills-doctor.sh` 验证并汇报结果。
```

直接用命令行安装：

```bash
npx skills add GitZhiQing/agent-skills/video-insight
```

```text
/plugin marketplace add GitZhiQing/agent-skills
/plugin install video-insight@agent-skills
```

手动分发与卸载见[仓库 README](../../README.md#安装)。

运行时依赖：

- Python 3.9+，`ffmpeg` / `ffprobe` 在 PATH 中可用（时间标另需 ffmpeg 带 drawtext 与一个系统字体，缺失时自动不烧）；
- B站链接下载需要 `yt-dlp`（或 `uvx`）。

### API Key 配置

两个可选 Key、同一套读取规则（**环境变量 > skill 目录 `.env`**，脚本与 doctor 一致；`.env` 已 gitignore，模板见 `.env.example`）：

| Key | 用在哪 | 哪些场景可以不配 | 获取方式 |
| --- | --- | --- | --- |
| `VOLC_BIGMODEL_API_KEY` | 口播视频 L1 转写（内置火山引擎 Seed ASR 托管 API，纯标准库直连，默认模型 `volc.seedasr.auc`） | 无口播分支 / 已有转写稿 / L2 画面档 | [火山控制台 > API Key 管理](https://console.volcengine.com/speech/new/setting/apikeys) |
| `PADDLEOCR_ACCESS_TOKEN` | 无读图能力 agent 的 OCR 回退 | 多模态 agent（能直接读图） | [星河社区访问令牌页](https://aistudio.baidu.com/token)（免费） |

配置步骤（以转写 Key 为例）：

```bash
cd skills/video-insight
cp .env.example .env   # 然后编辑 .env，填入 VOLC_BIGMODEL_API_KEY
```

也可直接设环境变量；`VOLC_BIGMODEL_RESOURCE_ID` / `VOLC_BIGMODEL_API_BASE` 保持默认即可。OCR 回退不用 token 的替代路径：本地安装 `paddleocr`（或 `uv run --with paddleocr --with paddlepaddle` 临时运行）。

验证：`python scripts/doctor.py --workdir <工作目录>`——Key 未配置只降级为 warn（exit 0，会列出对应的弱可用场景与获取指引），ffmpeg 等硬依赖缺失才是 missing。

## 文档

- [SKILL.md](SKILL.md) — 流程与判断（权威正文）
- [references/no-speech-batch.md](references/no-speech-batch.md) — 无口播分支与多视频批量
- [references/analysis-lenses.md](references/analysis-lenses.md) — 形态判定、各形态问题清单与洞察标准
- [references/deliverable.md](references/deliverable.md) — REPORT.md 的模块化组合、配图、速览与对话内交付
- [references/evidence-discipline.md](references/evidence-discipline.md) — 三档表述、硬规则与交付前自检
- [references/visual-analysis.md](references/visual-analysis.md) — 画面分析手册（S1–S13）
- [references/scripted-evidence.md](references/scripted-evidence.md) — 取证 API 与脚本规则
- [memory/INDEX.md](memory/INDEX.md) — 经验层检索入口
- [docs/SPEC.md](docs/SPEC.md) — 设计规格与决策理由
- [docs/TESTS.md](docs/TESTS.md) — 行为协议断言与已知答案回归基准

许可：MIT（[LICENSE](LICENSE)）。
