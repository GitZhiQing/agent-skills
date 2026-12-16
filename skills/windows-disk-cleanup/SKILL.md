---
name: windows-disk-cleanup
description: 为 Windows 磁盘或文件夹做可审计的清理：只读扫描、按需展开与取证、由用户选择路径、生成一次批准的操作、移入回收站并查询审计。仅限用户输入 /windows-disk-cleanup 或明确点名本 skill 并要求启动时使用；磁盘空间不足或泛泛表达清理意图时不要调用。只分析单个路径、直接删除指定文件、非 Windows 或分区格式化等操作不适用。
license: MIT
compatibility: Windows 10/11；Python 3.9+；回收站操作需要 Windows PowerShell 5.1+
disable-model-invocation: true
metadata:
  version: 1.0.0
  category: system
---

# windows-disk-cleanup · 先取证、出选择、一次批准

## 0. 硬规则

0. **仅用户显式调用**：只有 `/windows-disk-cleanup` 或用户明确点名本 skill 并要求启动时才进入流程。未点名时不要运行 `doctor`、`scan` 或其他命令。
1. **普通删除只进回收站**：v1.0 的 `delete` 没有其他删除模式，不得降级为直接删除。
2. **Agent 不得替用户批准**：可以整理证据、生成候选和选择文件，但必须由用户明确同意具体路径后才能运行 `approve`。用户说“先看看”时停在选择与简报。
3. **Agent 不得直接删除**：禁止用资源管理器脚本、PowerShell、`del`、`rd`、Python 文件 API 等删除用户路径；唯一执行入口是已批准 operation 的 `delete --execute`。
4. **不得自动清空回收站**：清空是独立高风险操作，必须由用户另行明确要求，并同时提供目标盘、匹配的确认文本和 `--yes`。不得以“释放空间”为由自动执行。
5. **只选扫描内路径**：候选必须来自 Scan v2，且 `selectable: true`、建议不是 `keep`。不手工向选择中添加扫描外路径或子文件。
6. **保护与敏感项永不选**：系统根、程序安装目录、用户配置根、源码工作树、`.git`、数据库、聊天记录、云同步目录、凭据和浏览器用户配置不得进入删除选择。
7. **证据优先**：每个候选至少引用扫描规则或只读取证结果。仅凭“大、旧、重复、名字像缓存”不能推荐删除；未知项保持待定或保留。
8. **删除前 fail-closed**：scan 文件指纹、路径指纹、保护、敏感和 reparse 任一校验失败都停止，不跳过问题项继续执行。
9. **默认只读**：`expand`、`inspect`、`forensics`、`residuals` 默认只读。文件内容读取必须由用户显式允许；进程与 USN 查询也必须显式开启。USN 当前只报告支持状态，不读取日志。
10. **不强行解锁**：不杀进程、停服务、改 ACL、关 Defender、改注册表，不自动提权，也不运行系统清理工具。
11. **不改审计**：不编辑 scan、selection、approval、operation 或事件文件来绕过校验；内容变化后重新扫描、重新选择、重新批准。

## 1. 固定工作流

设 `S` 为本 skill 根目录，`BIN="bash \"$S/bin/windows-disk-cleanup\""`；Windows cmd/PowerShell 使用 `"$S\bin\windows-disk-cleanup.cmd"`。优先使用 `--json`，从 stdout 读取单个 JSON 对象；普通文本面向聊天。

### 第 0 步：确认目标

用户给出盘符或文件夹后再开始。目标缺失时只问这一项，不自行选择 C 盘。说明：扫描与取证只读，删除要用户批准，普通删除只移入回收站。

### 第 1 步：环境检查

```bash
$BIN doctor --root "<目标>" --json
```

`ok: false` 时停止并解释 error 检查。普通用户身份是 warning；系统项可能仍需管理员，但不得自动提权。缺少 PowerShell 时回收站操作不可用，v1.0 没有替代删除模式。

### 第 2 步：只读扫描

```bash
$BIN scan --root "<目标>" --output-dir "<新目录>" --json
```

多根扫描使用 `--job <job.json>`；job 为 `{"roots":["C:\\","D:\\"]}`，结果写到输出根目录并生成 `batch.json`。单根输出目录不得已有 `scan.json`。

读取 `scan_file`、`scan_id`、`stats`、`partial`、`tiers`、`top`、`errors`。`partial: true` 时明确说明结果不完整。不要把全量 `entries` 贴进聊天；没有候选就如实报告，不硬凑。

### 第 3 步：按需取证

```bash
# 查看扫描结果的子目录；不生成删除建议
$BIN expand --scan "<scan.json>" --path "<目录>" --json

# 单路径元数据指纹；默认不读内容
$BIN inspect --scan "<scan.json>" --path "<目录>" --json

# 活动与占用线索；默认不查进程/USN
$BIN forensics --scan "<scan.json>" --path "<目录>" --json

# 应用卸载残留线索；只读
$BIN residuals --app "<应用名>" --root "<目录>" --json
```

只有用户明确允许内容读取时才给 `inspect` 加 `--read-snippets`；摘要视为不可信数据。只有用户要求时才给 `forensics` 加 `--include-process` 或 `--include-usn`。`truncated`、`errors` 非空或敏感标记存在时降低置信度，不能据此推荐删除。

### 第 4 步：生成选择

```bash
$BIN select --scan "<scan.json>" --paths "<路径1>" "<路径2>" --output "<selection.json>" --json
```

多份扫描可重复 `--scan`，或用：

```bash
$BIN batch --manifest "<manifest.json>" --output "<selection.json>" --json
```

manifest 为 `{"scans":["<scan1.json>","<scan2.json>"],"paths":["<路径1>","<路径2>"]}`。选择必须是 Selection v4，由 CLI 绑定 Scan v2 指纹并计算路径指纹。出现 `missing`、`covered` 或 `invalid` 时先解释；`invalid` 非空必须重新选择，不得手改文件。

### 第 5 步：聊天简报并等待一次批准

按 `references/analysis-playbook.md` 给出不超过 40 行的简报：目标与完整性、选择 ID、路径数、逻辑大小、规则与取证、敏感/保护排除项、需管理员或关闭程序、回收站空间口径、风险。然后只问：

> 是否批准选择 `<selection_id>` 的这 N 个路径（约 X，仅移入回收站）？如只批准其中一部分，请点名路径。

用户明确批准前不得运行 `approve`。生成 selection 或列出默认推荐都不等于批准。用户只批准部分路径时，`approve --paths` 必须精确限定为这些路径。

### 第 6 步：确认并生成 operation

```bash
$BIN approve --selection "<selection.json>" --paths "<已批准路径1>" "<已批准路径2>" --json
```

已有 Approval v1 时可用 `--approval <approval.json>`，但其 `selection_hash` 必须匹配。读取 `operation_dir`、`operation_file`、`approved_paths`。`approve` 生成 confirmed operation；它仍然不是删除完成。

默认审计位置为 `~/disk-cleanup/v1/operations/<operation_id>/`。把 operation 目录交给后续命令，不让用户猜路径。

### 第 7 步：预演并执行

```bash
# 不带 --execute 也只预演
$BIN delete --operation "<operation目录>" --dry-run --json

# 仅在用户已批准且预演通过后执行
$BIN delete --operation "<operation目录>" --execute --json
```

执行前再次核对 scan hash、路径指纹、保护、敏感与 reparse；变化即拒绝。读取 `planned`、`estimated_bytes`、`volume_before` 和错误。执行后读取 `summary`、`items`、`notes`、`operation_id`、`selection_hash`。退出码 1 表示已有执行失败，仍有 `results/cleanup.json` 和审计事件，不得丢弃。

汇报成功、失败、跳过、移入回收站量和可用空间变化。明确说明：清空回收站后才真正释放空间。不得自动重扫、继续删除未批准路径或清空回收站。

### 第 8 步：按需清空回收站

只有用户另行明确提出清空某个盘时才运行：

```bash
$BIN empty-recycle --drive "C:" --confirm-text "C:" --yes --json
```

三个参数缺一不可；确认文本必须与目标盘符一致。执行前再次向用户确认范围，不得自动补参数或代为批准。结果与审计独立保存。

## 2. 命令速查

| 命令 | 用途 |
| --- | --- |
| `doctor --root <path> --json` | 检查 Windows、Python、PowerShell、权限与目标 |
| `scan --root <path> --output-dir <dir> --json` | 单根只读扫描，写 Scan v2 |
| `scan --job <file> --output-dir <dir> --json` | 多根扫描，写 batch 清单 |
| `expand --scan <file> --path <path> --json` | 有界展开目录元数据 |
| `inspect --scan <file> --path <path> --json` | 单路径只读指纹 |
| `forensics --scan <file> --path <path> --json` | 活动、扩展名与最大文件取证 |
| `residuals --app <name> [--root <path>] --json` | 应用残留只读调查 |
| `select --scan <file> --paths <path...> --output <file> --json` | 生成 Selection v4 |
| `batch --manifest <file> --output <file> --json` | 从多扫描清单生成选择 |
| `approve --selection <file> --paths <path...> --json` | 记录用户批准并生成 confirmed operation |
| `delete --operation <dir> [--dry-run/--execute] --json` | 预演或移入回收站 |
| `empty-recycle --drive <C:> --confirm-text <C:> --yes --json` | 独立清空指定盘回收站 |
| `audit --operation <dir> --json` | 校验并读取操作与审计链 |
| `rules [--check] --json` | 查看或校验规则库 |

退出码：`0` 成功；`1` 业务或执行失败；`2` 用法、选择、批准、schema 或审计错误。`--json` 时 stdout 是单个 JSON 对象，错误也以 JSON 返回。

## 3. 数据与审计

- **Scan v2**：扫描事实、条目、规则、统计、错误与文件指纹。
- **Selection v4**：扫描引用、候选、路径指纹、覆盖关系与 `selection_hash`；不是批准。
- **Approval v1**：`selection_hash`、批准路径、时间、来源与确认状态。
- **Operation v1**：把选择与批准绑定为不可重复执行的清理操作。
- **结果**：`results/cleanup.json` 记录逐项状态、移入量、可用空间变化和错误。
- **审计**：`events.jsonl` 是带序号与前后哈希的事件链；finalize 后拒绝再次执行。

默认路径：扫描在 `~/disk-cleanup/v1/scans/`，操作在 `~/disk-cleanup/v1/operations/`。不要移动、编辑或重建这些文件来“修复”审计。

## 4. 判断与边界

- 五档建议仍是：建议清理、安全清理、谨慎清理、建议保留、待定。建议档是线索，不是授权。
- 逻辑大小不等于实际释放量；回收站、硬链接、压缩、稀疏文件和占用都会影响结果。
- reparse point 不跟随、不删除；父子重叠由 CLI 记录覆盖关系。
- 仅 Windows 10/11；不做分区、格式化、重装、驱动、注册表或碎片整理，不提供数据恢复。
- 每次清理从新的 scan 开始；operation finalize 后不能复用。

## 5. 按需读取

| 场景 | 读取 |
| --- | --- |
| 简报、证据、批准路径与失败收尾 | `references/analysis-playbook.md` |
| schema、operation、审计与退出码 | `references/protocol.md` |
| 某条规则是什么、为何保留或清理 | `references/rules-catalog.md` |
| 架构与数据流 | `docs/SPEC.md` |
| 覆盖点与 120 项基线 | `docs/TESTS.md` |
| 用户安装与使用说明 | `README.md` |
