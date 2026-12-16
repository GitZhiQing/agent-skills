---
name: theme-commit
description: >-
  把工作区里混杂多主题的变更按逻辑主题分批提交：先给提交计划预览并确认，提交信息优先遵循目标项目规范，缺失时用内置默认格式；不推送、不改写历史。
  当用户要求"提交一下""把改动分开提交""整理提交历史"，或英文 "commit" "split commits" "organize commit history"，且变更涉及多个主题时使用。
  只查看 diff、推送或改写历史时不要使用本 skill；单主题常规提交可不用本 skill。
license: MIT
metadata:
  version: 0.4.0
  category: git
---

# theme-commit：先计划，再按主题提交

工作区常混杂多轮、多主题的变更。目标不是"尽量多拆"，而是让每个提交只承载一个逻辑主题；不推送、不 amend / rebase / reset、不改写已发布历史。

## 1. 预检

看清仓库状态：当前分支、最近提交风格、是否有进行中的合并 / 变基 / cherry-pick / 冲突 / detached HEAD（命中即停止并报告），以及全部变更（staged / unstaged / untracked / 删除 / 重命名）。untracked 文件按内容判断主题，不按文件名猜。提交规范与检查命令以项目文档（AGENTS.md / CONTRIBUTING / commitlint / 模板 / hook）为准，不自行发明命令。

以下情况先停下：

- **已有 staged 改动**：列出并询问——纳入某个主题、用户自行处理，或经同意后只 unstage 指定路径；未处理前不提交其他主题。
- **敏感或大文件**：`.env`、密钥、凭据等先询问；>5MB 先询问，>50MB 默认不提交；ignored 与生成物 / 缓存默认不纳入。
- **主题归属不明**：先问，不猜。

## 2. 分组与计划

按逻辑主题分组，不按文件类型机械切分：测试随对应功能，纯格式化 / 重构尽量独立，依赖锁文件随依赖变更，文档随功能或单独 `docs`，版本变更与行为变更同一提交（按项目规则同步版本位置，版本号写 body）。同一文件混入多主题时整文件归主主题并在 body 说明，**不做 hunk 级拆分**。

每个主题给出：`type(scope): 摘要`、body 要点、显式文件路径（含删除 / 重命名）、要跑的快速检查。

**默认先展示计划，再用宿主可用的结构化提问工具确认一次**（选项含确认提交 / 调整计划 / 取消；宿主没有该工具时退回纯文本提问，选项相同）。用户已明确说"直接提交"则跳过预览与提问。计划阶段不 dump 全量 diff，不逐提交重复询问；涉及删除、重置、敏感文件时仍需二次确认。

## 3. 逐主题提交

- 只 `git add -- <显式路径>`，禁止 `git add -A` / `git add .`；删除用 `git add -- <路径>`，重命名列出旧、新路径。
- 暂存后复核 `git diff --cached` 只含本主题，发现夹带立即停止；暂存为空则跳过该主题并说明，不产生空提交。
- 每个提交前运行 `git diff --cached --check` 与项目文档写明的快速 lint / 测试；失败即停止并报告，若修复属于本次范围且明确则修复后重新暂存重跑。
- 不传 `--no-verify`，让 hook 正常执行。hook 失败按检查失败处理；hook 修改了文件则重新暂存并重试本次提交，不 amend；commit-msg 拒绝时按项目规范改消息后重试。
- 提交信息写完整 subject + body，不压成一行；提交后 `git show --stat --oneline HEAD` 核对文件集合，与计划不符即停。

## 4. 收尾

全部提交后跑一次项目完整测试 / 构建（项目文档有命令时），核对 `git log` 与每个提交的文件集合，`git status --short` 剩余变更逐条解释（ignored / 生成物 / 用户保留）。向用户汇报每个提交的 hash / subject / files / checks，并明确"未推送"。

任何一步失败：停止并报告已提交内容、剩余主题与当前状态（index / worktree），不自动回滚、不 amend、不 push。

## 提交信息

优先级：目标项目规范（AGENTS.md / CONTRIBUTING / commitlint / 模板 / hook）> 默认格式：

- subject：`type(scope): 摘要`，ASCII 冒号；`type` 取 `feat` / `fix` / `docs` / `refactor` / `test` / `chore` / `build`；摘要中文声明式动词开头，≤50 字，不加句号，不写版本号。
- body：空一行后用 `- ` 列表逐条说明，一条一个变更，写清做了什么、为什么；禁止"更新代码""修复问题"这类零信息摘要。
- 破坏性变更：subject 加 `!` 或写 `BREAKING CHANGE:`；可选 `Closes #123` / `Refs: #123`；不自动加 `Co-authored-by`。

```text
feat(deep-research): 增加源码调研协议

- 阶段 1 识别源码调研，确认门列出源码获取计划
- 阶段 4 clone 到 sources/ 并固定完整 commit SHA
- 版本升至 0.6.0
```
