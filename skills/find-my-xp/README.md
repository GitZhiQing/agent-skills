# find-my-xp

成人向深度访谈 skill：用标本、对比、反例和微刺激校准，带用户看清自己真正被什么打动（XP / 心仪类型 / 性癖）以及为什么。交付一份可证伪的"打动语法"与并存模式地图。不是固定题库测试、不是玄学许愿、不是"你配不配"的市场评估。

## 何时触发

- 想探索自己的性癖、心仪类型、理想型或恋爱/性偏好："测测我的XP""我到底喜欢什么类型""帮我理清择偶偏好""find my xp""ideal type"。
- 困惑于反复被同一类人吸引、或审美与依恋/身体错位，想搞懂自己。
- 不触发：分析两个人是否合适/配对兼容性；心理治疗或危机干预；固定题库娱乐测试；创作角色卡；市场可行性评估。

## 工作方式

老练松弛的同行者人格，约 20-30 问 / 30-45 分钟，可中断续访。gate+建档 → 采具体标本（角色/人/瞬间）→ 假设驱动循环（对比、破例与反例、取舍、微刺激校准、按需下钻）→ 聚成 2-3 套并存模式 + 3-5 条打动条件句 → 引原话回映修正 → 交付 `XP-地图.md` 与 `interview-log.md`。

理解不靠背角色百科：技能内置一份**机制词典**（`references/xp-mechanisms.md`），把"高冷/病娇/只对我例外/被需要"这类词拆成可验证的变量；访谈中用**微刺激**（现场编 2-4 个具体小场景让用户选最戳/无感/下头）校准模型的理解，用户的反应就是标准答案。报告只写用户原话与具体瞬间支撑的判断，不编造描写，不产出角色卡。

成人 gate 前置（确认成年+自愿+知情）；未成年/非自愿/违法硬拒绝，合法成人癖好正常探索；非评判非诊断；危机信号切安全协议；日志与报告本地落盘、提醒避开 git/云同步。完整协议见 SKILL.md，安全细则见 references/safety.md。

## 安装

把下面这段原样发给你的 Agent：

```text
安装 GitHub 仓库 GitZhiQing/agent-skills 里的 find-my-xp skill：优先执行 `npx skills add "GitZhiQing/agent-skills/find-my-xp"`；不可用则克隆仓库后执行 `bash scripts/skills-link.sh find-my-xp`，再跑 `bash scripts/skills-doctor.sh` 验证并汇报结果。
```

其他分发方式见仓库根 README；本 skill 可独立安装和使用，不要求同时安装其他 skill。

## 文档

- [SKILL.md](SKILL.md) — 协议正文（权威来源）
- [references/safety.md](references/safety.md) — 成人 gate、硬拒绝、危机协议、隐私
- [references/interview-guide.md](references/interview-guide.md) — 假设驱动访谈、微刺激与日志
- [references/xp-mechanisms.md](references/xp-mechanisms.md) — XP 机制词典
- [references/writing-guide.md](references/writing-guide.md) — 报告写法与范例
- [references/report-template.md](references/report-template.md) — XP-地图 模板
- [docs/SPEC.md](docs/SPEC.md) — 设计与决策依据
- [docs/TESTS.md](docs/TESTS.md) — 行为断言与触发校准
- [docs/EVALS.md](docs/EVALS.md) — 质量评测脚本与标准
- [LICENSE](LICENSE) — MIT

许可：MIT。
