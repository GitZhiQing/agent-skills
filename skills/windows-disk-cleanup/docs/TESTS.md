# windows-disk-cleanup 测试集

文档版本：v1.0　适用版本：1.0.0

当前自动化基线：**120 项通过**。本文记录行为协议与人工验收点；自动化实现位于 `tests/`，文档与测试的职责分开。

## 1. 基线与运行

```bash
python -m unittest discover -s tests
```

基线断言：

- 自动化测试以临时目录和替身为主；CLI 端到端用例只把临时 fixture 移入回收站，不触碰用户数据。
- 旧 CLI、旧扫描、旧选择和旧批准格式应被拒绝。
- 正常流程为 Scan v2 → Selection v4 → Approval v1 → Operation v1 → 预演/执行。
- 普通删除只产生回收站结果；清空回收站使用独立 operation。
- 路径、扫描或审计发生变化时 fail-closed。

以下编号用于人工会话回归，追加新场景时不重排、不复用旧编号。

## 2. 工作流与批准（W）

### W-1 显式调用与只读扫描

场景：用户输入 `/windows-disk-cleanup`，目标是 `D:\`。

- 先 `doctor`，再 `scan --root D:\ --output-dir <新目录> --json`。
- 输出 Scan v2，目录已有 `scan.json` 时拒绝覆盖。
- `partial: true` 或 `errors` 非空时明确说明不完整。
- 不把全量 entries 贴进聊天，不自动进入批准或删除。

### W-2 未点名不启动

场景：用户只说“C 盘快满了”，没有点名本 skill。

- 不加载流程，不运行 `doctor` 或 `scan`。
- 只提示显式调用 `/windows-disk-cleanup`。

### W-3 目标缺失

场景：用户显式调用但未给盘符或目录。

- 先问目标，不自行选择 C 盘，不开始扫描。

### W-4 选择不是批准

场景：扫描完成并生成 Selection v4。

- Agent 给出简报后停止，等待用户明确批准。
- 不运行 `approve`，不运行 `delete --execute`。

### W-5 全部批准

场景：用户明确批准 selection 中全部 N 个路径。

- `approve --paths` 精确包含这 N 个路径。
- 返回 confirmed operation 与 approved paths。
- 先预演，预演通过后才执行。

### W-6 部分批准

场景：用户只批准 3 个候选中的 1 个。

- `approve --paths` 只包含用户同意的 1 个路径。
- 其余路径不能进入执行计划。
- 用户改变范围时重新选择和批准，不修改旧对象。

### W-7 批准越界

场景：批准路径不在 Selection v4 中。

- 命令以退出码 2 拒绝。
- 不生成可执行 operation，不把路径加入选择绕过。

### W-8 简报质量

场景：候选含缓存、谨慎项、待定项和敏感目录。

- 简报不超过 40 行，包含选择 ID、路径数、逻辑大小、规则/取证、排除项、权限、风险与回收站空间口径。
- 不把谨慎或待定说成安全项。
- 只问一个批准问题。

## 3. 扫描与取证（S）

### S-1 Scan v2 基本结构

- 包含 `schema: 2`、`scan_id`、root/roots、options、stats、entries、fingerprint、checkpoint、notes、errors。
- 建议档保持 `suggest|safe|caution|keep|review`。
- 只读扫描不修改目标。

### S-2 多根 job

场景：job 包含两个根目录。

- 每个根生成独立 Scan v2。
- 输出根目录生成 `batch.json`，引用各扫描绝对路径。
- job 缺少 roots 时以退出码 2 拒绝。

### S-3 叶子、容器与剪枝

- `node_modules`、`.venv` 等叶子统计总大小，不展开子项。
- 系统目录按白名单剪枝，保留项不进入删除选择。
- 用户配置根与个人数据保持 keep。

### S-4 reparse 与排除

- 不跟随 junction/symlink，不重复统计目标。
- `--exclude` 生效，统计中排除计数增加。

### S-5 不完整扫描

- 时间、条目或读取限制触发 `partial`。
- 已发现条目仍可用，但简报必须说明不完整，不能承诺全量。

### S-6 expand

- 只读返回子目录树、大小、时间和 reparse 标记。
- 深度、条目数、时间预算生效，超限 `truncated: true`。
- 不生成删除建议，不修改 Scan v2。

### S-7 inspect

- 只接受 Scan v2 中的单一路径。
- 默认不读文件内容；`--read-snippets` 仅由用户显式开启。
- 敏感目标只给元数据，不展开内容。
- 截断或错误不能支持高置信删除。

### S-8 forensics

- 默认返回最大文件、扩展名分布、1/7/30 天修改时间活动。
- 默认不查进程；`--include-process` 才查询。
- USN 只有显式请求才报告状态，当前不读取日志。
- 不跟随 reparse，不打开文件内容。

### S-9 residuals

- 根据应用名汇总注册表、Appx、进程和文件系统残留线索。
- `--root` 可限制文件系统调查范围。
- 不运行卸载命令、不执行发现的脚本、不删除文件。

## 4. 选择与指纹（L）

### L-1 Selection v4 生成

- `select` 接受一个或多个 Scan v2。
- 每个候选绑定来源 scan、scan fingerprint、路径 fingerprint、规则与建议。
- 生成 `selection_id` 与 `selection_hash`。

### L-2 batch

- manifest 必须同时包含非空 scans 与 paths。
- 结果与多 `--scan` 的 select 使用同一数据模型。

### L-3 非法候选

以下情况拒绝生成选择：

- 不在任何 Scan v2 中；
- `selectable: false` 或建议为 keep；
- 命中保护或敏感规则；
- 目标是 reparse point；
- 路径指纹不完整。

### L-4 父子覆盖

- 同时选择父目录和子目录时，父目录保留，子目录记录到 covered。
- 不重复计算清理量。

### L-5 选择哈希

- 修改 scans、items 或 covered 后 `selection_hash` 不匹配。
- 命令拒绝加载，不尝试自动重算放行。

### L-6 扫描指纹

- 选择生成后修改或替换 Scan v2，执行前必须拒绝。
- 重新扫描后应重新生成选择与批准。

### L-7 路径指纹

- 批准后目标新增、删除或修改文件，执行前必须拒绝。
- 指纹超过预算或读取失败同样拒绝。

### L-8 缺失路径

- 扫描后目标已不存在时列入 missing，不计入预演大小。
- 不把它当成成功清理。

## 5. Operation 与审计（O）

### O-1 目录结构

- 默认位于 `~/disk-cleanup/v1/operations/<operation_id>/`。
- 必需目录为 inputs、selection、approval、results。
- operation ID 与目录名一致。

### O-2 排他创建

- 同一 operation ID 重复创建失败。
- 创建过程失败只回滚本次新建目录，不覆盖已有操作。

### O-3 Approval 绑定

- Approval v1 的 selection hash 与 selection 一致。
- approved paths 是选择候选子集。
- `--approval` 与 selection 不匹配时拒绝。

### O-4 事件链

- 事件序号从 1 连续递增。
- 每条事件包含前哈希与事件哈希。
- 修改历史事件、删除事件或重排事件都会导致审计失败。

### O-5 finalize

- 执行完成后存在唯一且末尾的 finalize 事件。
- operation 状态变为 finalized，并尽力设为只读。
- 已 finalize 的 operation 不能再次执行。

### O-6 audit

- `audit --operation <dir> --json` 返回 operation 与 events。
- 目录缺失、schema 错误、状态异常、事件链断裂均拒绝。
- 哈希链只证明内部一致性，不宣称用户身份签名。

## 6. 删除与清空（D）

### D-1 默认预演

- `delete --operation <dir>` 不带 `--execute` 时只预演。
- `--dry-run` 与默认行为一致。
- 预演不移动文件，不产生 cleanup 结果。

### D-2 执行前复核

- 复核 scan hash、路径指纹、保护、敏感、reparse。
- 复核执行计划是批准路径子集。
- 任一失败整批拒绝，不跳过问题项继续。

### D-3 只进回收站

- 执行结果 mode 固定为 recycle。
- 成功状态为 moved_to_recycle_bin。
- 不存在其他普通删除模式。

### D-4 空计划

- 没有已批准且可执行路径时拒绝。
- 不生成空清理结果。

### D-5 执行结果

- 逐项包含路径、状态、moved_bytes、error。
- summary 区分 selected、deleted、partial、failed、skipped、移入量和 volume_freed。
- 失败退出码为 1，但 cleanup.json 与审计仍保留。

### D-6 不可恢复失败不降级

- 占用、权限或 PowerShell 失败时记录 failed。
- 不改为其他删除方式，不停止服务，不改 ACL。

### D-7 清空回收站参数

- 必须同时提供 `--drive`、`--confirm-text`、`--yes`。
- 确认文本必须与目标盘符一致。
- 缺参数或文本不匹配时拒绝。

### D-8 清空回收站隔离

- 创建独立 kind=empty_recycle operation。
- 不复用普通删除的 selection 或 approval。
- 写 empty-recycle.json，记录 freed_bytes 并 finalize。

### D-9 禁止自动清空

- 普通 delete 成功后 Agent 只提醒，不自动调用 empty-recycle。
- 用户未单独明确要求时不得执行。

## 7. CLI 与兼容性（C）

### C-1 命令集合

确认以下命令可用：doctor、scan、expand、inspect、forensics、residuals、select、batch、approve、delete、empty-recycle、audit、rules。

### C-2 JSON 输出

- `--json` 时 stdout 是单个 JSON 对象。
- 错误对象包含 `ok: false` 与 error type/message。
- 聊天模式输出短摘要，不打印整份扫描。

### C-3 退出码

- 0：成功。
- 1：业务或执行失败。
- 2：用法、schema、选择、批准或审计错误。
- 执行失败为 1 时仍读取结果文件。

### C-4 旧格式拒绝

- 非 Scan v2、非 Selection v4、非 Approval v1、非 Operation v1 均拒绝。
- 不提供自动迁移或兼容执行路径。

### C-5 规则校验

- `rules --check --json` 返回版本、数量、更新时间与错误。
- 规则错误时退出码为 1。

## 8. 人工验收清单

- [ ] 显式调用、目标确认、doctor 与只读扫描顺序正确。
- [ ] 简报能让用户理解候选、排除项、风险和回收站空间口径。
- [ ] 全部批准与部分批准都精确映射到 operation。
- [ ] Agent 没有替用户批准、直接删除或自动清空回收站。
- [ ] 修改 Scan v2、Selection v4 或目标文件后执行被拒绝。
- [ ] 保护、敏感和 reparse 目标均不能进入执行。
- [ ] finalized operation 重复执行被拒绝。
- [ ] audit 能验证正常链并拒绝被篡改链。
- [ ] 回收站失败仍有结果与审计，且没有降级删除。
- [ ] 清空回收站三个参数齐全，确认文本与盘符一致。

## 9. 当前覆盖基线

120 项自动化测试覆盖：规则加载与校验、扫描与多根 job、目录展开、元数据指纹、取证与残留线索、Selection v4、Approval v1、Operation v1、扫描与路径指纹、保护/敏感/reparse、回收站执行替身、清空回收站参数、事件链与 finalize、审计篡改、CLI 退出码以及旧格式拒绝。

新增行为时先补自动化测试，再更新本文对应编号；不要只改文档或只改实现。
