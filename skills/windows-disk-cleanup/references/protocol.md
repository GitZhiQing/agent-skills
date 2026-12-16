# v1.0 数据、操作与审计协议

本文定义 `windows-disk-cleanup` v1.0 的机器接口：Scan v2、Selection v4、Approval v1、Operation v1、执行结果、审计校验和退出码。v1.0 不兼容早期命令或数据格式；拿到旧文件时重新扫描、选择和批准，不要转换后继续执行。

## 1. 总体约束

- 所有接口以 JSON 为权威格式；不带 `--json` 时输出面向聊天的短文本。
- 使用 `--json` 时 stdout 是单个 JSON 对象；参数或校验错误也返回 `{"ok":false,"error":{...}}`。
- 删除只有一种模式：移入 Windows 回收站。清空回收站是独立命令。
- 用户批准是操作边界：Agent 可以生成选择，不能代替用户批准。
- 任何指纹、保护、敏感、reparse 或审计校验失败都 fail-closed。

## 2. Scan v2

单根 `scan --root` 生成 `scan.json`；多根 `scan --job` 为每个根生成 Scan v2，并生成 `batch.json`。核心结构：

```json
{
  "schema": 2,
  "scan_id": "...",
  "root": "C:\\Users\\me\\AppData\\Local",
  "roots": ["C:\\Users\\me\\AppData\\Local"],
  "started_at": "...",
  "finished_at": "...",
  "volume": {},
  "environment": {},
  "options": {},
  "stats": {
    "dirs": 0,
    "files": 0,
    "bytes": 0,
    "errors": 0,
    "reparse_skipped": 0,
    "excluded": 0,
    "pruned": 0,
    "partial": false
  },
  "entries": [
    {
      "path": "C:\\Users\\me\\AppData\\Local\\npm-cache",
      "kind": "dir",
      "size": 123,
      "files": 45,
      "mtime": "...",
      "ctime": "...",
      "rule_id": "dev-npm-cache-local",
      "recommendation": "safe",
      "selectable": true,
      "reparse": false,
      "requires_admin": false
    }
  ],
  "fingerprint": "...",
  "checkpoint": {},
  "notes": [],
  "errors": []
}
```

`partial`、`errors`、`omitted_entries` 非零时，只能说明已发现部分，不能声称全量。`recommendation` 为 `suggest|safe|caution|keep|review`；建议档不是删除授权。只有 `selectable: true` 且不是 `keep` 的条目才可能进入选择。

多根 `batch.json`：

```json
{
  "schema": 1,
  "batch_id": "...",
  "scans": [
    {
      "root": "C:\\...",
      "scan_file": "C:\\...\\01\\scan.json",
      "summary": {}
    }
  ]
}
```

## 3. Selection v4

`select` 接收一个或多个 Scan v2 和候选路径，输出 Selection v4。它记录：

- 每份扫描的绝对路径、`scan_id`、`root` 和整个 scan 对象的 `scan_fingerprint`；
- 每个候选的扫描来源、大小、时间、建议档、规则、证据和路径 `fingerprint`；
- 父子覆盖关系 `covered`；
- 对 `{scans, items, covered}` 做规范 JSON SHA-256 得到的 `selection_hash`。

核心结构：

```json
{
  "schema": 4,
  "selection_id": "...",
  "created_at": "...",
  "scans": [
    {
      "scan_file": "C:\\...\\scan.json",
      "scan_id": "...",
      "scan_fingerprint": "<64 位 sha256>",
      "root": "C:\\..."
    }
  ],
  "items": [
    {
      "path": "C:\\...\\npm-cache",
      "scan_file": "C:\\...\\scan.json",
      "size": 123,
      "files": 45,
      "recommendation": "safe",
      "rule_id": "dev-npm-cache-local",
      "fingerprint": "<64 位 sha256>",
      "fingerprint_files": 45,
      "fingerprint_bytes": 123,
      "evidence": ["Scan v2 ..."]
    }
  ],
  "covered": [],
  "selection_hash": "<64 位 sha256>"
}
```

`select` 遇到扫描外路径、不可选路径、保护路径、敏感路径、reparse 或不完整路径指纹时拒绝生成选择。`batch` 的 manifest 为：

```json
{
  "scans": ["C:\\...\\01\\scan.json", "C:\\...\\02\\scan.json"],
  "paths": ["C:\\...\\npm-cache"]
}
```

## 4. Approval v1 与 confirmed operation

`approve` 必须得到用户对具体路径的明确批准。批准路径必须是 Selection v4 中候选的子集；批准一部分是正常用法。

Approval v1 核心字段：

```json
{
  "schema": 1,
  "selection_file": "C:\\...\\selection.json",
  "selection_hash": "<与 Selection v4 一致>",
  "approved_paths": ["C:\\...\\npm-cache"],
  "approved_at": "...",
  "source": "chat",
  "confirmed": true
}
```

`approve` 生成 Operation v1，默认位于：

```text
~/disk-cleanup/v1/operations/<operation_id>/
```

cleanup operation 的 `operation.json` 关键字段：

```json
{
  "schema": 1,
  "operation_id": "...",
  "kind": "cleanup",
  "created_at": "...",
  "status": "active",
  "selection_file": "C:\\...\\selection.json",
  "selection_hash": "...",
  "approval": {
    "schema": 1,
    "approved_paths": ["C:\\...\\npm-cache"],
    "confirmed": true
  }
}
```

`confirmed operation` 表示批准已绑定到选择，不表示已经删除。`--approval` 可复用 Approval v1，但 `selection_hash` 必须与当前 selection 一致。

## 5. Operation v1 目录与不可变性

```text
<operation_id>/
  operation.json
  events.jsonl
  inputs/
  selection/
    selection.json
  approval/
    approval.json
  results/
    cleanup.json
```

- `operation_id` 是 1–80 位安全文件名字符，与目录名一致。
- 创建目录是跨进程排他锁；同一操作不能重复创建。
- 事件按序号追加到 `events.jsonl`，每条包含 `event_type`、时间、`data`、`prev_hash` 和 `event_hash`。
- 哈希覆盖事件的规范 JSON 语义字段；它证明内部一致性，不证明写入者身份。
- `audit` 会校验目录结构、operation、事件顺序、哈希链和 finalize 状态。
- 执行完成后写入 `finalize` 事件，将状态设为 `finalized`，并尽力设置只读属性。finalized operation 不能再次执行。

不要手改 operation、selection、approval 或事件链。校验失败时重新发起操作，不尝试修复哈希。

## 6. 预演与执行前复核

```bash
delete --operation "<dir>" --dry-run --json
delete --operation "<dir>" --execute --json
```

`delete` 不带 `--execute` 时也只预演。命令加载 operation 后依次执行：

1. 只接受 Selection v4，并核对 `selection_hash`；
2. 读取每份 Scan v2，重算 scan 指纹并与选择引用比对；
3. 重新计算每个目标路径指纹，与选择时比对；
4. 复核独立保护清单和敏感目录规则；
5. 复核目标当前不是 reparse point；
6. 当前路径不存在则列入 `missing`，不计入预演大小；
7. 只把 operation 批准集合中的路径放入 `planned`；
8. 拒绝空批准集合、无效选择或已 finalize 的操作。

任何无效项都会使命令失败，不会删掉“有问题的那一项”后继续。路径变化、扫描变化、敏感或保护命中均需重扫、重选、重批。

## 7. 执行结果

`delete --execute` 只调用回收站。`results/cleanup.json` 为：

```json
{
  "schema": 1,
  "mode": "recycle",
  "volume_before": {},
  "volume_after": {},
  "items": [
    {
      "path": "C:\\...\\npm-cache",
      "status": "moved_to_recycle_bin",
      "moved_bytes": 123,
      "error": ""
    }
  ],
  "summary": {
    "selected": 1,
    "deleted": 1,
    "partial": 0,
    "failed": 0,
    "skipped": 0,
    "moved_to_recycle_bin_bytes": 123,
    "volume_freed": 0
  },
  "notes": ["条目已移入回收站；清空回收站后才会真正释放空间。"],
  "ok": true
}
```

主要状态：`moved_to_recycle_bin`、`failed`、`skipped_missing`。失败不回滚已执行条目；报告必须保留错误。`moved_to_recycle_bin_bytes` 是移入量，`volume_freed` 是卷可用空间变化，两者不能混称。

## 8. 清空回收站

```bash
empty-recycle --drive "C:" --confirm-text "C:" --yes --json
```

- `--drive`、`--confirm-text`、`--yes` 三者必须同时存在。
- 确认文本必须与目标盘符一致，例如 `C:`。
- 该命令创建独立 `kind: empty_recycle` operation，写 `results/empty-recycle.json`，然后 finalize。
- 它不读取 cleanup selection，也不复用普通删除操作的批准。
- Agent 不得自动执行，必须由用户另行明确要求。

## 9. 退出码

| 退出码 | 含义 | 示例 |
| --- | --- | --- |
| `0` | 成功 | 扫描完成、选择生成、批准生成、预演通过、执行成功、审计有效 |
| `1` | 业务或执行失败 | doctor 检查失败、扫描失败、取证失败、回收站执行失败、规则校验失败 |
| `2` | 用法、选择、批准、schema 或审计错误 | 参数缺失、schema 不符、扫描或路径指纹变化、批准越界、operation 已终结 |

删除执行出现 `failed` 时退出码为 `1`，但结果文件与审计事件仍已写入。调用方必须读取结果，不能只看退出码。

## 10. 安全不变量

- 删除入口只接受已批准 operation，不接受裸路径列表。
- 普通删除只进回收站；不存在其他删除模式。
- 保护清单独立于扫描规则；敏感规则在选择和执行前都会复核。
- reparse point 不跟随、不删除。
- 路径指纹不完整时拒绝选择或执行。
- 审计链断裂、operation 状态异常或重复执行均拒绝。
- 扫描、展开、指纹、取证和残留调查默认只读；进程、USN 和内容读取必须显式开启。
