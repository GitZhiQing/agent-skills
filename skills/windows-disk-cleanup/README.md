# windows-disk-cleanup

给 Windows 做一次**先看清、再选择、可追溯**的磁盘清理。

v1.0 是一条干净的 JSON 与聊天工作流：只读扫描 → 按需取证 → 你选择路径 → 你明确批准 → 生成操作 → 预演 → 移入回收站 → 审计。它不替你决定，也不会直接删除文件；普通删除只进回收站，清空回收站是另一件需要你单独确认的事。

**仅手动调用。** Claude Code / VS Code Copilot 用 `/windows-disk-cleanup` 启动；其他客户端请明确点名 `windows-disk-cleanup`。只说“磁盘满了”不会自动扫描或清理。

## 适合做什么

- C 盘或某个文件夹满了，想知道空间被什么占用
- 清理缓存、更新残留、旧项目构建产物，但先看证据和清单
- 调查应用卸载后留下了什么
- 需要一份能回答“批准了什么、做了什么、哪里失败”的审计记录

不适用：直接删除你指定的单个文件、只分析一个文件、非 Windows，或分区、格式化、重装、驱动管理。

## 你会经历什么

1. **说明目标**：哪个盘或文件夹；想释放多少可以说，但没有硬性目标也不会凑数。
2. **只读扫描**：先检查环境，再扫描目录。结果不完整会明确标注；需要时展开子目录或采集元数据指纹。
3. **查看候选**：规则给出建议清理、安全清理、谨慎清理、建议保留、待定五档。未知目录先取证，不凭名字猜。
4. **生成选择**：只包含本次扫描中允许选择的路径，并记录扫描与路径指纹。
5. **一次批准**：你看到路径、大小、证据和风险后，明确批准全部或部分路径。Agent 不能替你批准。
6. **预演与执行**：预演通过后才移入回收站。执行前会再次检查文件是否变化、是否受保护、是否敏感、是否为链接。
7. **审计收尾**：逐项结果保存在操作目录；清空回收站前，空间通常还没有真正释放。

## 安全边界

- 扫描、展开、指纹、取证与残留调查默认只读。
- 文件内容读取、进程查询和 USN 查询都必须显式开启；USN 当前只报告支持状态。
- 系统根、程序安装目录、用户配置根、源码工作树、数据库、聊天记录、云盘、凭据和浏览器用户配置不会进入删除选择。
- 扫描文件或目标路径在批准后发生变化，操作会拒绝执行，需要重扫、重选、重批。
- 每条已批准操作都有独立目录和事件链；完成后不能重复执行。
- 不杀进程、不停服务、不改权限、不自动提权，也不运行系统清理工具。
- 失败会记录原因，不用“直接删除”兜底。

## 回收站与空间

普通 `delete` 只使用 Windows 回收站。成功表示原路径已移入回收站，不表示空间已经释放。

只有你另行要求清空某个盘时，命令才同时接受目标盘、与盘符一致的确认文本和 `--yes`：

```text
empty-recycle --drive "C:" --confirm-text "C:" --yes
```

Agent 不会自动执行这一步。

## 安装

把这句交给你的 Agent：

```text
安装 GitHub 仓库 GitZhiQing/agent-skills 里的 windows-disk-cleanup skill：优先 `npx skills add "GitZhiQing/agent-skills/windows-disk-cleanup"`；不可用则 clone 仓库后执行 `bash scripts/skills-link.sh windows-disk-cleanup`，再用 `scripts/skills-doctor.sh` 验证并汇报结果。
```

直接安装：

```bash
npx skills add GitZhiQing/agent-skills/windows-disk-cleanup
```

```text
/plugin marketplace add GitZhiQing/agent-skills
/plugin install windows-disk-cleanup@agent-skills
```

安装后通过 `/windows-disk-cleanup` 启动；不支持斜杠命令的客户端请明确点名 `windows-disk-cleanup`。

运行条件：Windows 10/11、Python 3.9+、Windows PowerShell 5.1+。系统级目录通常需要管理员权限。

## 数据放在哪里

默认扫描结果在 `~/disk-cleanup/v1/scans/`，操作与审计在 `~/disk-cleanup/v1/operations/<operation_id>/`。其中包含操作元数据、选择、批准、逐项结果和事件链。不要编辑这些文件；它们用于复核与防篡改校验。

## 想深入看

- [SKILL.md](SKILL.md) — Agent 的固定工作流与硬规则
- [references/analysis-playbook.md](references/analysis-playbook.md) — 取证、简报与批准路径
- [references/protocol.md](references/protocol.md) — schema、operation、审计与退出码
- [references/rules-catalog.md](references/rules-catalog.md) — 规则分类与来源
- [docs/SPEC.md](docs/SPEC.md) — 架构、数据流与安全模型
- [docs/TESTS.md](docs/TESTS.md) — 覆盖点与 120 项测试基线

许可：MIT（仓库根 [LICENSE](../../LICENSE)）。
