# windows-disk-cleanup 架构与数据流

文档版本：v1.0　实现版本：1.0.0

## 1. 目标与边界

v1.0 把磁盘清理做成一条可审计的路径选择流程：扫描只读，取证按需，用户选择并批准具体路径，CLI 生成不可复用的 operation，执行只移入回收站，最后提供事件链和逐项结果。

核心目标：

- 用 Scan v2 保存扫描事实，用规则和取证解释候选。
- 用 Selection v4 绑定扫描文件与目标路径的指纹。
- 用 Approval v1 记录用户批准范围，用 Operation v1 把批准变成一次性执行授权。
- 执行前再次复核 scan hash、路径指纹、保护、敏感与 reparse，变化即拒绝。
- 普通删除只进回收站；清空回收站是独立、双重确认的操作。
- 聊天与 JSON 是主要界面，不生成网页报告。

非目标：

- 不兼容早期 CLI 或数据 schema。
- 不直接删除文件，不提供其他普通删除模式。
- 不替用户批准，不自动清空回收站。
- 不做分区、格式化、重装、驱动、注册表、碎片整理或数据恢复。
- 不保证覆盖所有软件，不承诺实际释放量。

## 2. 模块架构

```text
bin/windows-disk-cleanup(.cmd)        # 位置无关启动器
src/disk_cleanup/
  cli.py                              # 参数解析、JSON/聊天输出、退出码
  scanner.py                          # 只读遍历、剪枝、规则匹配
  expand.py                           # 有界目录展开
  inspect.py                          # 单路径元数据指纹
  forensics.py                        # 活动、扩展名、最大文件与可选进程
  residuals.py                        # 应用残留只读调查
  selection.py                        # Scan v2、Selection v4、Approval v1 与指纹
  operation.py                        # operation 生命周期、锁、事件追加、finalize
  audit.py                            # 事件哈希链与审计验证
  execution.py                        # 回收站预演、执行与清空
  cleaner.py                          # Windows 回收站调用
  safety.py                           # 独立保护与敏感目录判断
  presentation.py                      # 聊天摘要与 Scan v2 落盘
  rules.py                            # 规则加载与校验
  winutil.py                          # 路径、卷、reparse、PowerShell 与格式化
  model.py                            # Entry、ScanResult 与受控分类
assets/
  rules.json                          # 规则数据
  ps/recycle.ps1                      # 移入回收站
  ps/empty_recycle.ps1                # 清空指定盘回收站
references/
  protocol.md                         # 数据、operation、审计与退出码
  analysis-playbook.md                # Agent 简报与批准路径
tests/                                # 120 项自动化基线
```

职责边界：Agent 负责解释证据与向用户提问；确定性代码负责路径合法性、指纹、保护、批准子集、执行与审计。规则数据不执行代码。

## 3. 数据流

```text
用户目标
  │
  ├─ doctor ───────────────► 环境检查
  ├─ scan --root/--job ────► Scan v2 + 可选 batch.json
  │
  ├─ expand / inspect / forensics / residuals（按需，只读）
  │
  ├─ select / batch ───────► Selection v4
  │                          - scan_fingerprint
  │                          - path fingerprint
  │                          - selection_hash
  │
  ├─ 聊天简报 ◄────────────┘
  │
  ├─ 用户明确批准具体路径
  │
  ├─ approve ──────────────► Approval v1 + confirmed Operation v1
  │
  ├─ delete --dry-run ──────► 再校验 + planned
  │
  └─ delete --execute ─────► 回收站 ──► cleanup.json + executed 事件 + finalize
                                                  │
                                                  └─ audit 验证事件链

用户另行要求清空回收站
  └─ empty-recycle --drive C: --confirm-text C: --yes
        └─ 独立 operation ──► empty-recycle.json + finalize
```

选择、批准和执行是三个阶段。生成 selection 不表示批准；生成 confirmed operation 不表示已删除；移入回收站也不表示空间已经释放。

## 4. 扫描与取证

### 4.1 扫描策略

- 规则命中 `leaf` 时统计总大小，不展开内部小文件。
- `skip` 分支只记录保留状态，不深入统计。
- `container` 继续向下寻找明确允许清理的子项。
- Windows、Program Files、ProgramData 等按白名单剪枝。
- 用户配置根与个人数据默认保留。
- 不跟随 reparse point；时间、条目或深度达到上限时标记 `partial`。
- 单根输出目录已有 `scan.json` 时拒绝覆盖；多根输出使用编号子目录和 batch 清单。

### 4.2 取证命令

| 命令 | 默认行为 | 显式扩展 |
| --- | --- | --- |
| `expand` | 只读目录元数据，受深度、条目数、时间限制 | 无 |
| `inspect` | 单路径元数据指纹，不读内容 | `--read-snippets` |
| `forensics` | 大小、最大文件、扩展名、近期写入 | `--include-process`、`--include-usn` |
| `residuals` | 注册表、Appx、进程和文件系统残留线索 | `--root` 限制文件系统范围 |

`forensics` 的近期写入来自修改时间，不是 USN 记录。USN 当前只返回支持状态，不读取日志。所有取证结果都是证据，不产生删除授权。

## 5. 选择、批准与操作模型

### 5.1 Scan v2

保存 `scan_id`、根目录、卷与环境、选项、统计、条目、错误、checkpoint 和文件指纹。选择阶段对完整 scan 对象计算规范 JSON SHA-256，之后重新读取并比对，防止扫描被替换或编辑。

### 5.2 Selection v4

`select` 与 `batch` 只接受 Scan v2。每个候选记录来源扫描、规则、建议、大小、时间和路径指纹。路径指纹由根元数据、目录修改时间、文件相对路径、大小和修改时间组成；超过预算或读取失败标记不完整并拒绝选择。

Selection v4 的 `selection_hash` 覆盖 `{scans, items, covered}`。父子重叠记录在 `covered`，不把重复路径当成额外清理量。

### 5.3 Approval v1

批准对象记录 selection 文件、`selection_hash`、批准路径、时间、来源和 `confirmed: true`。批准路径必须是选择候选的子集，可以只批准一部分。Approval 不绑定用户身份，只记录一次明确的用户决定。

### 5.4 Operation v1

cleanup operation 把 selection hash 与 approval 绑定，目录创建是排他锁。默认位置：

```text
~/disk-cleanup/v1/operations/<operation_id>/
```

目录包含 `inputs/`、`selection/`、`approval/`、`results/`、`operation.json` 和 `events.jsonl`。执行完成后追加 `finalize` 事件、更新状态并尽力设为只读；状态为 `finalized` 时拒绝再次执行。

## 6. 安全复核与 fail-closed

执行前按顺序复核：

1. operation 与事件链有效，且未 finalize；
2. Selection v4 schema 与 `selection_hash` 正确；
3. 每份 Scan v2 的当前指纹与选择引用一致；
4. 目标路径仍存在且不是 reparse point；
5. 当前路径指纹与选择时一致；
6. 独立保护清单与敏感规则均未命中；
7. 执行计划是已批准路径的子集且非空。

任一条件失败都拒绝操作。不会自动移除失败项后继续，也不会把普通删除改成其他方式。

保护独立于扫描规则，避免规则误判或扫描文件被编辑后直接放行系统目录。敏感目录在选择和执行两个阶段都会检查。

## 7. 回收站与审计

普通执行使用 PowerShell 调用 Windows 回收站 API。逐项结果为 `moved_to_recycle_bin`、`failed` 或 `skipped_missing`。报告区分移入逻辑大小与卷可用空间变化。

事件链字段包括序号、类型、时间、数据、前哈希和事件哈希。`audit` 验证：

- operation schema、ID、状态与目录名；
- 必需子目录；
- 事件 JSON、序号连续性和哈希链；
- finalize 事件唯一且位于末尾；
- finalized 状态与终止事件一致。

哈希链证明内部一致性，不证明操作者身份。不要编辑审计文件；异常时重新发起操作。

## 8. CLI 与退出码

| 命令组 | 职责 |
| --- | --- |
| `doctor` | 环境与目标检查 |
| `scan` | 单根或多根只读扫描 |
| `expand`、`inspect`、`forensics`、`residuals` | 按需取证 |
| `select`、`batch` | 生成 Selection v4 |
| `approve` | 生成 Approval v1 与 confirmed operation |
| `delete` | 预演或回收站执行 |
| `empty-recycle` | 独立清空指定盘回收站 |
| `audit` | 验证并读取操作与事件链 |
| `rules` | 查看或校验规则库 |

退出码：`0` 成功，`1` 业务或执行失败，`2` 用法、schema、选择、批准或审计错误。JSON 模式 stdout 始终为单个对象。

## 9. 测试与验收

- 自动化命令：`python -m unittest discover -s tests`
- 当前基线：120 项通过，覆盖扫描、取证、选择、批准、指纹复核、回收站执行、审计链、退出码与旧格式拒绝。
- 人工验收：聊天简报与部分批准、路径变化拒绝、operation 不可复用、审计链校验、回收站失败记录、清空回收站三重参数。
- 回收站相关自动化使用替身，避免写入真实用户回收站；真实回收站行为在受控人工会话验证。

详见 `docs/TESTS.md`。
