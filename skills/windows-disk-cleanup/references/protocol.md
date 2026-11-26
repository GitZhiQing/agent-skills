# 扫描、方案与删除协议

本文是 `windows-disk-cleanup` 的交接协议：方案怎么校验、报告页复制什么、Agent 怎么落盘、`delete` 如何校验、失败如何解释。`SKILL.md` 只保留固定流程；遇到方案格式、选择格式、权限或删除失败问题读本文件。

## 目录

- [1. 选择 JSON](#1-选择-json)
- [2. 方案与指纹 JSON](#2-方案与指纹-json)
- [3. Agent 落盘与预演](#3-agent-落盘与预演)
- [4. 校验规则](#4-校验规则)
- [5. 确认与删除](#5-确认与删除)
- [6. 删除模式](#6-删除模式)
- [7. 失败处理](#7-失败处理)
- [8. 审计与边界](#8-审计与边界)
- [9. 命令速查](#9-命令速查)

## 1. 选择 JSON

有两条路径：

- `report.html`（手动报告）：不预选任何项，复制 **schema 2**；
- `plan-report.html`（方案报告）：默认只选 safe，复制 **schema 3**；选到方案外条目时页面回退 schema 2。

### 1.1 schema 2（手动选择）

报告页底部的「复制选中路径」会复制一段带说明的 JSON 代码块：

```text
【windows-disk-cleanup 选择】
```json
{
  "skill": "windows-disk-cleanup",
  "schema": 2,
  "scan_id": "20261027-102033-1920",
  "scan_file": "E:\\data\\zcode\\wdc-appdata3\\scan.json",
  "root": "C:\\Users\\wangj\\AppData\\Local",
  "mode": "recycle",
  "modes": {
    "C:\\Users\\wangj\\AppData\\Local\\npm-cache": "permanent"
  },
  "confirmed": true,
  "paths": [
    "C:\\Users\\wangj\\AppData\\Local\\npm-cache",
    "C:\\Users\\wangj\\AppData\\Local\\pip\\Cache"
  ]
}
```
```

### 1.2 schema 3（方案选择）

CLI 生成的 `selection.plan.json` 与方案报告复制的 payload：

```json
{
  "skill": "windows-disk-cleanup",
  "schema": 3,
  "scan_id": "20261126-101500-1234",
  "scan_file": "E:\\data\\wdc\\scan.json",
  "root": "C:\\Users\\me\\AppData\\Local",
  "mode": "recycle",
  "modes": { "C:\\Users\\me\\AppData\\Local\\npm-cache": "permanent" },
  "plan_id": "recommended",
  "plan_file": "E:\\data\\wdc\\plan.json",
  "plan_hash": "<64 位 sha256>",
  "opt_ins": ["caution"],
  "confirmed": false,
  "paths": ["C:\\Users\\me\\AppData\\Local\\npm-cache"]
}
```

字段含义：

| 字段 | 必填 | 说明 |
| --- | --- | --- |
| `skill` | 建议 | 固定 `windows-disk-cleanup`；其他值会被拒绝 |
| `schema` | 是 | `1`/`2`/`3`；`4` 及更高明确拒绝 |
| `scan_id` | 是 | 必须与 `scan.json` 的 `scan_id` 一致 |
| `scan_file` | 建议 | 本次扫描的 `scan.json` 绝对路径；缺失时在 selection 文件同目录找 `scan.json` |
| `root` | 建议 | 扫描根目录；用于人工核对，不替代 `scan.json` 的 root |
| `mode` | 是 | 全局默认删除方式：`recycle`（移入回收站，默认）或 `permanent`（彻底删除） |
| `modes` | 否 | 逐条方式覆盖：`路径 -> recycle\|permanent`；只列与全局默认不同的条目 |
| `plan_id` | schema 3 | 方案 ID；必须在当前 plan 中存在 |
| `plan_file` | schema 3 | `plan.json` 路径；可用 `delete --plan` 覆盖位置 |
| `plan_hash` | schema 3 | 64 位 sha256；绑定 `{scan_id, plan_id, plan_object}` |
| `opt_ins` | schema 3 | 只允许 `caution`/`review`，去重；必须覆盖实际选中的层级 |
| `confirmed` | 是 | 页面确认框；CLI 生成的方案选择固定为 `false`，执行时用 `--confirm` |
| `paths` | 是 | 绝对路径；至少 1 条，去重，最多 5000 条；schema 3 必须是方案 delete 子集 |

`paths` 是**报告/方案中的条目路径**，不是子文件路径。不要手工往 JSON 里加路径；`delete` 会逐条比对 `scan.json`。

## 2. 方案与指纹 JSON

### 2.1 plan.json（schema 1）

Agent 提案，不是授权。核心字段：

```json
{
  "schema": 1,
  "scan_id": "...",
  "goal": { "target_bytes": 10737418240, "risk": "balanced" },
  "recommended": "recommended",
  "plans": [
    {
      "id": "recommended",
      "title": "推荐：清缓存与构建产物",
      "summary": "默认清可再生成项，谨慎/待定项单列。",
      "estimated_bytes": 123456789,
      "needs_admin": [],
      "needs_close": [],
      "items": [
        {
          "path": "C:\\Users\\me\\AppData\\Local\\npm-cache",
          "action": "delete",
          "confidence": "high",
          "rule_recommendation": "safe",
          "evidence": ["规则 dev-npm-cache-local：npm 包缓存，可再生成"],
          "reason": "删除后重新安装依赖即可恢复。",
          "recovery": "重新执行 npm install",
          "rebuild_cost": "低",
          "mode": "recycle",
          "needs_user_review": false
        }
      ],
      "excluded": [{ "path": "C:\\Users\\me\\Documents", "reason": "用户文档。" }],
      "notes": ["回收站模式需清空回收站才释放空间。"]
    }
  ]
}
```

硬约束（`plan.py` 执行）：

- plans 1–3 个、id 唯一、`recommended` 存在；delete ≤30、items ≤60、excluded ≤50。
- 所有 path 必须命中 `scan.entries`，替换为规范路径；重复路径拒绝；excluded 与 delete 不重叠。
- `action ∈ delete|keep|manual`；`confidence ∈ high|medium|low`；`mode ∈ recycle|permanent`。
- `rule_recommendation` 必须等于 scan；AI 只能降级，不能升级。delete 项必须 `selectable=true`、非 keep、非 reparse、不命中 `protected_reason`/`sensitive_reason`。
- `review` delete 必须 `needs_user_review=true`；delete 至少 1 条 evidence、reason 非空。
- 文本禁止 URL 与控制字符；inspect 指纹含 `.git` 直接拒绝；其他源码标记可能产生 warning。
- `estimated_bytes` 由 CLI 重算；声明值只作参考。
- 允许零删除方案；此时 `plan` 不生成 selection，只生成报告。

### 2.2 inspect.json（schema 1）

只读元数据指纹，默认不读文件内容：

```json
{
  "schema": 1,
  "scan_id": "...",
  "generated_at": "...",
  "budget": { "max_seconds": 60, "max_files": 200000, "max_depth": 2, "read_snippets": false },
  "targets": [
    {
      "path": "C:\\...\\UnknownApp",
      "kind": "dir",
      "size": 123,
      "files": 45,
      "mtime": "...",
      "child_dirs": ["Cache", "Logs"],
      "markers": ["package.json"],
      "ext_histogram": [{ "ext": ".log", "bytes": 100, "files": 10 }],
      "top_files": [{ "name": "a.bin", "size": 100, "mtime": "..." }],
      "recent_30d_ratio": 0.2,
      "truncated": false,
      "sensitive": false,
      "untrusted": false,
      "snippets": []
    }
  ],
  "skipped": [{ "path": "...", "reason": "sensitive|reparse|budget" }]
}
```

- 默认目标：`review`、`selectable`、≥300MB，按大小降序 top 30；`--include-caution` 才加入无规则解释的 caution。
- 每目标 ≤2 层、≤20 万文件、10s；全局 ≤60s；超限 `truncated=true`；不跟随 reparse。
- 只读元数据；`--read-snippets` 才读 marker 文件（README*、package.json、pyproject.toml、Cargo.toml、go.mod、*.sln）≤4KB，`untrusted=true`。
- 敏感目标（凭据/浏览器 profile/聊天数据）只写 `size/files/mtime` 与 `sensitive=true`，不列子项、不读内容。

## 3. Agent 落盘与预演

**方案路径（默认）**：`plan` 已经生成 `selection.plan.json`，不需要用户粘贴。Agent 先做预演，检查返回后执行：

```bash
bash "$S/bin/windows-disk-cleanup" delete \
  --selection "$OUT/selection.plan.json" --dry-run --json
```

**手动路径**：用户从 `report.html` 复制 schema 2 代码块后，原样保存到 `selection.json`（UTF-8）。不要只摘出 paths，也不要改 `scan_id`。

1. 先预演：

   ```bash
   bash "$S/bin/windows-disk-cleanup" delete \
     --selection "$OUT/selection.json" --dry-run --json
   ```

2. 检查返回 JSON：
   - `invalid` 非空 → **停止**，把每条 `reason` 告诉用户，不要执行删除。
   - `missing` 非空 → 说明条目在执行前已不存在，可继续但要在最终报告里说明。
   - `covered` 非空 → 父子重叠，删除时以父目录为准（只删父目录）。
   - `requires_allow_review: true` → 选择包含 `review` 待定项；执行时必须加 `--allow-review`。
   - `confirmed: false` → 用户没有在报告页勾确认框；让用户重新复制，或在用户明确确认后加 `--confirm`。
   - `plan_id/plan_hash/opt_ins` → 仅 schema 3 出现；确认它们与用户批准的内容一致。
   - `estimated_h` 是预演估算，不是实际释放量。

3. 预演通过后才执行：

   ```bash
   bash "$S/bin/windows-disk-cleanup" delete \
     --selection "$OUT/selection.plan.json" --yes --confirm --json
   ```

   用户批准加入谨慎/待定项时，加 `--allow-review`；手动路径把文件换成 `selection.json`。

## 4. 校验规则

`delete` 不信任 selection 文件，逐条做以下检查；任何一条 `invalid` 都会让整批拒绝执行（不会删一半）：

| 检查 | 不通过时的原因 |
| --- | --- |
| `scan_id` 与 `scan.json` 一致 | 选择过期/来自另一次扫描 |
| 路径是绝对路径 | 相对路径无法确定位置 |
| 路径在 `scan.root` 内 | 越界删除 |
| 路径在 `scan.entries` 中 | 手工添加、路径写错、扫描后移动 |
| 条目 `selectable: true` 且 `recommendation != keep` | 报告标记为保留项 |
| `safety.protected_reason()` 返回空 | Windows/Program Files/ProgramData/用户根目录/凭据/.git/系统托管文件 |
| 路径不是 reparse point | 符号链接/目录联接不跟随、不删除 |
| 父子重叠只保留父目录 | 子目录标记为 `covered`，不重复删除 |
| 当前是否存在 | 不存在则 `skipped_missing`，不报错但不计入释放量 |

schema 3 在路径校验之后、执行之前，还要通过方案授权检查（`plan.authorize_plan_selection`）：

| 检查 | 不通过时的原因 |
| --- | --- |
| 解析到 `plan.json` | `--plan` > `selection.plan_file` > selection 同目录 `plan.json`；都找不到即拒绝 |
| `plan_id` 在 plan 中存在 | 方案被重命名/删除 |
| `plan_hash` 与当前 plan 一致 | 批准后 plan 被改过；重新运行 `plan` 并重新征求批准 |
| `scan_id` 与 plan 一致 | 方案与选择来自不同扫描 |
| `paths` 是方案 delete 项的子集 | 页面选到方案外条目应回退 schema 2；schema 3 不冒充自定义选择 |
| `opt_ins` 覆盖实际层级 | 选中任一条 `caution` 需含 `caution`；选中任一条 `review` 需含 `review`，且执行加 `--allow-review` |

`plan_hash` 绑定 `{scan_id, plan_id, plan_object}`，只用于完整性与防篡改，不是用户身份证明。`delete` 仍会重新校验每条路径的 `selectable`、保护清单与 reparse，不因为“在方案里”就跳过。

保护是**独立于扫描规则**的：即使有人手动改 `scan.json` 把 `C:\Windows\System32` 标成 `selectable: true`，`safety.py` 仍会拒绝。允许清理的系统白名单只有：

- `%WINDIR%\Temp`、`%WINDIR%\SystemTemp`
- `%WINDIR%\SoftwareDistribution\Download`（DataStore 只读，不执行）
- `%WINDIR%\Logs`、`%WINDIR%\Panther`、`%WINDIR%\LiveKernelReports`、`%WINDIR%\Minidump`、`%WINDIR%\MEMORY.DMP`
- `%WINDIR%\System32\LogFiles`
- `%WINDIR%\ServiceProfiles\LocalService\AppData\Local\FontCache`
- `%ProgramData%\Microsoft\Windows\WER`、`%ProgramData%\Microsoft\Network\Downloader`、`%ProgramData%\NVIDIA Corporation\Downloader`、`%ProgramData%\Microsoft\Windows\RetailDemo`
- 用户 `AppData\Local\Temp` 及规则库里明确标记的浏览器/应用/开发缓存
- 用户 `Downloads`（谨慎项，整目录删除前应让用户逐项确认）

不允许：驱动器根、`Windows` 整体、`System32/SysWOW64/WinSxS/servicing/Installer/DriverStore/config/catroot2`、`Program Files`、`ProgramData` 根、用户配置文件根、`AppData`/`Local`/`Roaming` 根、桌面/文档/图片/视频/音乐/OneDrive、`.git/.ssh/.gnupg/.aws/.azure/.kube/.docker`、页面/休眠/交换文件、回收站目录本身。

## 5. 确认与删除

执行需要同时满足：

1. `selection.confirmed == true`（报告页勾选）**或** CLI 带 `--confirm`（用户在聊天中明确确认）。
2. CLI 带 `--yes`；不带 `--yes` 永远只预演。
3. 选择含 `review` 项时必须带 `--allow-review`；这是第二道闸，不是替代用户确认。
4. schema 3 必须通过方案授权：plan 可解析、`plan_id` 存在、`plan_hash` 匹配、`paths` 属于方案、`opt_ins` 覆盖所选层级。
5. `invalid` 为空；否则整批拒绝。
6. 至少有一条可执行项（`planned` 非空）。

`--mode` 可以覆盖 selection 里的方式（含全部逐条 `modes` 覆盖），但不会降低确认要求。`recycle` 与 `permanent` 都必须显式确认。

## 6. 删除模式

删除方式是**逐条**的：报告页每行可选「回收站 / 彻底删除」，默认回收站；执行器按条目分组——回收站条目批量走 PowerShell，彻底删除条目走 Python 删除。schema 1 旧格式（全局 `mode`）等价于所有条目同一种方式。

### recycle（默认，推荐）

- 通过 Windows PowerShell + `Microsoft.VisualBasic.FileIO.FileSystem` 调用 shell 的回收站 API。
- 路径消失、文件进入回收站；**不会立即增加可用空间**，清空回收站后才释放。
- 适合系统项、用户数据、谨慎项；文件可在回收站恢复。
- 需要 Windows PowerShell 5.1+；找不到 PowerShell 时整批失败，提示改用 `--mode permanent`。

### permanent（更快，不可恢复）

- Python 直接删除目录树：先删文件，再自底向上删目录；遇到只读文件先清只读位再重试。
- 不跟随 junction/symlink；链接本身按链接删除，不触碰目标。
- 适合 `node_modules`、`.venv`、构建产物、临时缓存；删除后只能重新生成/下载。
- 长路径（≥248 字符）自动加 `\\?\` 前缀；仍失败时在报告里列出。

## 7. 失败处理

| 现象 | status | 处理 |
| --- | --- | --- |
| 文件被程序占用 | `failed` 或 `partial` | 关闭对应程序后重试；不要为绕过占用去删父目录 |
| 权限不足/拒绝访问 | `failed` | 以管理员身份重跑同一条命令；系统项常见 |
| 路径过长 | `failed` | 已尝试长路径前缀；仍失败时用 `\\?\` 路径手动排查 |
| 父目录已选、子项也选 | `skipped_covered` | 正常，只删父目录；报告中注明 |
| 条目在扫描后已被移走 | `skipped_missing` | 正常，不计入释放量 |
| 回收站不可用/被禁用 | `failed` | 改用 `--mode permanent`，或先启用回收站 |
| 部分子文件删除失败 | `partial` | 报告 `freed` 是实际减少量；列出前 3 条错误 |

失败不会回滚已删除的条目；报告会区分 `deleted` / `moved_to_recycle_bin` / `partial` / `failed` / `skipped_*`。退出码：全部成功 0；存在 `failed/partial` 为 1；选择/参数错误为 2。

## 8. 审计与边界

每次扫描输出目录包含：

| 文件 | 内容 |
| --- | --- |
| `scan.json` | 全量条目、规则命中、统计、错误列表、扫描参数（只读） |
| `report.html` | 手动选择页面，零预选（内嵌报告条目；完整数据仍在 scan.json） |
| `inspect.json` | 可选；review/generic 大项的只读元数据指纹与预算信息 |
| `plan.json` | Agent 提案（可修改；修改后 plan hash 失效） |
| `plan-report.html` | 方案报告，展示证据与默认 safe 预选 |
| `selection.plan.json` | CLI 生成，schema 3，`confirmed: false`，默认仅 safe |
| `selection.json` | 手动路径：用户从 report.html 粘贴的选择 |
| `cleanup.json` | 逐项结果、释放量、前后可用空间、错误、plan 审计字段 |
| `cleanup-report.html` | 清理报告页面 |

`cleanup.json` 的 `plan_id/plan_file/plan_hash/opt_ins` 记录本次执行对应的方案授权；手动路径为空。审计文件由 CLI 写入；不要手改 `scan.json`、`selection.plan.json` 或 `plan_hash`，改方案后重新运行 `plan`。

硬边界：

- 不自动批准、不替用户决定删除项；扫描、inspect、报告都是只读。
- 方案默认只预选 safe；caution 需手动加入；review 永不默认且逐项确认。
- 不绕过 `delete` 直接用 `Remove-Item`/`rd /s`/`shutil.rmtree` 删用户路径。
- 不停止服务、不杀进程、不关闭 Defender、不改注册表、不运行 DISM/cleanmgr/Storage Sense 来“帮助”删除。
- 不删除扫描根目录本身（除非根目录命中安全规则并且用户在报告里明确选中）。
- 不把“回收站模式成功”说成“空间已释放”；清空回收站前空间仍被占用。
- 不宣称规则库覆盖所有软件；未识别目录必须以 `review` 呈现。

## 9. 命令速查

```bash
S="<skill 目录>"
BIN="bash \"$S/bin/windows-disk-cleanup\""
OUT="<输出目录>"

# 环境检查
$BIN doctor --root "D:\\" --json

# 扫描（只读；写 scan.json + report.html）
$BIN scan --root "D:\\" --output-dir "$OUT" --min-size 50 --json

# 元数据指纹（仅 review/generic 大项）
$BIN inspect --scan "$OUT/scan.json" --top 30 --json

# Agent 写 $OUT/plan.json 后：校验并生成 plan-report.html + selection.plan.json
$BIN plan --scan "$OUT/scan.json" --plan "$OUT/plan.json" \
  --inspect "$OUT/inspect.json" --json

# 方案含谨慎/待定项时
$BIN plan --scan "$OUT/scan.json" --plan "$OUT/plan.json" \
  --include-caution --include-review --json

# 预演方案选择
$BIN delete --selection "$OUT/selection.plan.json" --dry-run --json

# 执行（回收站；用户已在聊天批准）
$BIN delete --selection "$OUT/selection.plan.json" --yes --confirm --json

# 含待定项执行
$BIN delete --selection "$OUT/selection.plan.json" --yes --confirm --allow-review --json

# 方案文件移动后指定新位置
$BIN delete --selection "$OUT/selection.plan.json" --plan "$NEW_DIR/plan.json" \
  --dry-run --json

# 手动路径：用户从 report.html 粘贴后
$BIN delete --selection "$OUT/selection.json" --dry-run --json
$BIN delete --selection "$OUT/selection.json" --yes --json
```
