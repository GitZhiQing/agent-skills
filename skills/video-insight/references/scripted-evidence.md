# 脚本化取证 · 用一个脚本代替逐帧抓读

> 何时读：L2 进入定点取证时（通览与拼版检查点之后）；需要为同一视频抓多张图、取多次色、产出报告配图时。
> 一句话原则：**编排要么交给 pipeline（固定流程），要么交给模型现写的脚本（自适应流程），不让模型自己当 for 循环。** 脚本只采集不下结论。

## 目录

- [1. 为什么](#1-为什么)
- [2. 怎么写](#2-怎么写)
- [3. 三段示例](#3-三段示例)
- [4. 规则](#4-规则)
- [5. 宿主有子代理时（可选加速）](#5-宿主有子代理时可选加速)
- [6. 经验条目带脚本](#6-经验条目带脚本)

## 1. 为什么

一次"抓一帧 → 读一帧 → 想一下"至少两轮工具调用，而且图会留在上下文里、之后每一轮都重发一遍——L2 的 30–40 分钟主要花在这里。一个脚本一次跑完几十次抓帧，回到上下文的只有一份清单和几张做好的图。

## 2. 怎么写

脚本放 `$OUT/scripts/<名字>.py`（与媒体文件分目录），运行 `python $OUT/scripts/<名字>.py`，stdout 就是给模型看的清单。

```python
import sys
sys.path.insert(0, r"<skill 目录>/skills/video-insight/scripts")   # 即 SKILL.md 的 $S
from evidence import Evidence

ev = Evidence(out_dir=r"<OUT>", video=r"<视频>")
# ……取证……
ev.digest()          # 最后一行：本轮产物清单，脚本唯一的 stdout 输出
```

API 一页卡：`python $S/evidence.py --api`（与下表一致）。

| 方法 | 产出 | 用在 |
| --- | --- | --- |
| `ev.changes` | data/changes.json | 没有就先跑 detect_changes |
| `ev.grid_events(min_strength=, zone=, max_events=)` | 网格事件，按时间序 | 选要精读的节点；`zone` 写 `top` / `middle` / `bottom` 或九宫格全名 |
| `ev.filmstrip(t, name=)` | evidence/filmstrip/ 一张 | 看一个事件"是什么变化"（S13） |
| `ev.sheet(times, name=, cols=)` | 一张带时间标的拼图 | 任意时间点；事件多时代替逐张读 overview |
| `ev.keyframe(t, name=)` / `ev.crop(t, "WxH+X+Y", zoom=, name=)` | 定帧 / 区域放大 | 下断言前回查；数字复核（R9） |
| `ev.palette(t, "WxH+X+Y")` | data/palettes.json 追加一条 | 取色（R3） |
| `ev.figure(图或t, "图注", name=, crop=, zoom=)` | evidence/figures/ 副本 + markdown 行 | 报告配图；markdown 行随 digest 输出 |
| `ev.issue("P0", "问题", evidence=[…], t=, where=, fix=, figure=)` | data/issues.json 写入或更新一条 | 发现结构化；`figure=` 直接接 figure() 的返回值 |
| `ev.digest()` | stdout 一份 JSON | 脚本最后一行 |

## 3. 三段示例

每个图表区事件一张胶片条，字幕换行合成一张拼图：

```python
ev = Evidence(out_dir=OUT, video=VIDEO)
chart = ev.grid_events(zone="middle", min_strength=20)
subs = ev.grid_events(zone="bottom")
for e in chart[:8]:
    ev.filmstrip(e["t"], name=f"chart_{e['t']:g}")
ev.sheet([e["t"] for e in subs], name="subtitle_swaps", cols=3)
ev.digest()
```

内容骨架的缩略图（各段落起点画面拼成一张，作报告配图）：

```python
starts = [0, 4.5, 9.9, 16.0, 21.3]            # 来自 timeline / 转写的分段起点
skeleton = ev.sheet(starts, name="skeleton", cols=5)
ev.figure(skeleton, "内容骨架：五个段落的起点画面")
ev.digest()
```

数字复核与取色（R9 / R3）：

```python
ev.crop(12.4, "400x50+110+555", zoom=6, name="support_level")
ev.palette(12.4, "960x760+60+480")
ev.digest()
```

## 4. 规则

- **只采集不下结论**：脚本里不写"这里滞后"这类判断；观察在读图之后写进 `analysis/notes.md`。
- **读完即落笔记**：一轮脚本跑完，同一轮读完它产出的全部图，观察按时间写进 notes；下一轮读 notes，不重读图。
- **轮数**：L2 取证最多 3 轮（通览 → 取证 → 补查）。
- **长采集走 pipeline**：脚本只做秒级的定点取证；全片抽帧、转写这类分钟级工作交给 pipeline（前台命令通常有 10 分钟上限）。
- **写 .py 文件运行**，不用 `python -c`（Git Bash 会破坏中文引号，见 memory L-004）；路径用正斜杠。
- **同名覆盖**：重跑同一个脚本会覆盖自己的产物，不会堆积；要并存就换 `name`。
- **呈报对象是脚本**：拼版检查点给用户看的是脚本要点和预计产出（几张胶片条、几张放大图、几次取色），不是抽象的"节点清单"。
- **发现走 `ev.issue()`**：读图后得出的每条问题用 `ev.issue(...)` 写进 `data/issues.json`（证据路径与配图自动转相对路径；同 severity / 时间 / 位置 / 问题重跑会更新原条目，不重复追加），再 `python $S/evidence.py issues $OUT` 渲染成报告的问题清单；交付前 `check` 会校验每条问题有证据、P0 / P1 有配图。

## 5. 宿主有子代理时（可选加速）

读图批可以交给子代理：主上下文只收文字，图留在子代理里。

- **可用判定**（以实际工具描述为准，不确定即视为无）：宿主工具清单里有可派生独立上下文、回收结果且能读图的代理工具。
- **分派**：每个子代理读一批图（≤ 8 张），只返回类型化观察，不写结论性建议：
  ```json
  {"observations": [
    {"t": "00:07.5", "source": "evidence/filmstrip/x.jpg",
     "seen": "图表区左下角出现「成交量 12,845 手」标签", "grade": "实测"}
  ]}
  ```
  `grade` 取 实测 / 约 / 推断（references/evidence-discipline.md）；读不清写"不可读"，不猜。
- **合并**：主代理把各批观察并进 `analysis/notes.md`，再统一判断。
- 没有子代理时，同一轮并行读完全部图即可，流程不变。

## 6. 经验条目带脚本

memory 的条目可以有 `script` 字段，指向一条已固化的命令（见 `memory/INDEX.md` 头注）。检索命中这类条目时直接运行脚本，不照着散文手敲。
