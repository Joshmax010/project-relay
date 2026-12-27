# 成本统计与保险丝（计数口径与当前实现契约）

实现：`scripts/relay_stats.py`（纯标准库）+ `scripts/relay_flow.py` 接线
（采集、汇总、会话卡、`resume` 成本段与 `panel-data`）。

> 当前版本只保留**记录层**（record-only 统计行）和**成本保险丝**
> （`compute_fuse` / `evaluate_fuse` / `fuse_tripped`）。早期的 `relay stats` CLI
> 报告（`build_report` / `render_report`）、阈值调优规程（`--tune-knob`、`tuning.jsonl`、
> 自动回退写 lessons）已在精简时从代码中删除，不再是可用功能，也不要按旧命令调用。
> 阈值参数请直接编辑 `.project-relay/state/config.json`（由 `relay_flow.load_config` 读取并校验）。
> `v2-flow.md` 命令清单中的「已删命令」仅指没有对应 CLI 子命令；`relay_stats.py` 模块本身
> 仍由 `relay_flow.py` 内部加载使用。

## 1. 存储位置与本机隔离

统计行住在**项目档案内**的 `<项目根>/.project-relay/stats/` 目录，文件包括：

- `capture.jsonl`：采集统计行
- `summarize.jsonl`：汇总统计行
- `session-card.jsonl`：会话卡成本统计行
- `handoff.jsonl`：接手注入统计行
- `fuse.json`：最近一次 `evaluate_fuse` 持久化的保险丝状态（含触发/解除时间）

虽然位于档案目录内，它属于**本机数据**，两条过滤规则共同保证它不外传、不误报损坏：

- **不进 ZIP**：`relay_sync._is_payload_file` 只收外层固定文件、`receipts/` 和 `agents/` 下的可发布内容，外层 `stats/` 不在白名单内，因此永远不会被打进交接 zip（`agents/<agent>/stats/` 也在 `_LOCAL_ONLY_AGENT_DIRS` 中被排除）。
- **不进完整性清单**：`relay._manifest_files` 显式跳过 `stats/` 前缀（以及 `is_local_only_path()` 认定的本机状态），因此 capture / card 追加统计行不会导致下一次 `resume` 报 checksum 不符。

所有统计函数尽量容错：业务主流程通过 `_record_stats_safe` 调用统计写入，统计写失败不会反过来让 capture / summarize / card 失败。

## 2. 计数口径与通用约定

- 每行是一个 JSON 对象（JSONL 追加写），同时带 ISO 时间 `at` 和浮点 `at_epoch` 供时间窗口计算。
- **token 估算口径**：没有宿主分词器时，`tokens_for_chars(n) = ceil(n * 2 / 3)`（即约 `字符数 / 1.5`）。调用方传入 `--llm-usage '{"calls":…,"input_tokens":…,"output_tokens":…}'`（JSON）时记为实测（`llm_measured: true`），否则按字符估算（`llm_measured: false`）。
- `llm_tokens` 口径：`relay_stats._row_llm_tokens` 优先取 `llm_tokens` 字段；旧行没有该字段时回退为 `llm_in_tokens + llm_out_tokens`。

### 2.1 采集行（`capture.jsonl`，零 LLM）

`record_capture` 字段：`tool`（即 agent 名）、`session`、`entries`（去重命中时为 0）、`changed_files`（相对上一条采集的代码指纹变动文件数，降级条目可能为 null）、`duration_s`（保留 3 位小数）、`deduped`、`degraded`。采集不调模型，无 token 字段。

### 2.2 汇总行（`summarize.jsonl`）

`record_summarize` 字段：`source`（来源，默认 `scales`）、`trigger`（触发刻度：`milestone` / `volume` / `time` / `handoff` / `manual` / None，由 `--trigger` 或调用参数传入）、`entry_count`、`entry_range`、`new_raw_tokens_est`、`old_summary_tokens_est`、`llm_calls`、`llm_in_tokens`、`llm_out_tokens`、合计 `llm_tokens`、`llm_measured`、`assembled_chars`、`semantic_chars`、`archive_delta_tokens`（4 个记忆文件字符增量的估算 token）、`noop`、`degraded`、`branched`、`fused`（本次是否因周保险丝被降级为纯拼装）。

- **拼装 vs LLM**：纯确定性拼装（无 `semantic_text`）记 `llm_calls = 0`、`llm_measured = true`；传入语义文本但无用量时记一次估算调用。
- `compute_fuse` 统计周/月成本时会过滤掉 `noop` 的汇总行。

### 2.3 会话卡行（`session-card.jsonl`）

`record_session_card` 字段：`agent`、`session`、`stage`（`session-end` / `milestone`）、`semantic_chars`、`llm_calls`、`llm_in_tokens`、`llm_out_tokens`、`llm_tokens`、`llm_measured`。

- 会话卡文本也是模型生成的，**它的 LLM tokens 和汇总 LLM tokens 一起计入周保险丝与月度软上限**，避免卡片成为不计成本的旁路。
- 没传 `llm_usage` 时记 `calls = 1`、`input_tokens = 0`、`output_tokens = tokens_for_chars(semantic_chars)`、`llm_measured = false`（提示词成本在 relay 侧不可知，只算卡正文）。

### 2.4 接手行（`handoff.jsonl`）

`record_handoff` 字段：分层注入估算 tokens（`injection_index_tokens`、`injection_timeline_tokens`、`injection_full_tokens`、`injection_total_tokens`、`injection_estimated: true`）、`reconcile`（对账差异分类计数）、`reconcile_total`、`unrecorded_proxy`（`changed_files` 占全部对账差异的比例，只是漏记代理指标）、`catchup_summaries`、`prev_summarize_llm_tokens`、`total_cost_tokens = prev_summarize_llm_tokens + injection_total_tokens`。

- 默认只读会话卡的 `resume`（`resume_cards`）也会记录一行 handoff（会话卡注入 tokens 计入其中），同时保持档案业务文件零写入。

## 3. 配置旋钮（直接改 `.project-relay/state/config.json`）

配置由 `relay_flow.load_config` 合并 `DEFAULT_CONFIG` 与 `<store>/state/config.json` 并做类型/范围校验：

- 汇总三刻度阈值：`threshold_files`（默认 `10`）、`threshold_lines`（默认 `800`，增删行数之和）、`time_days`（默认 `7`）。
- 会话卡上限：`session_card_char_cap`（默认 `3000`）。
- 注入预算：`inject_budget_tokens`（默认 `2000`）。
- 月度软上限：`monthly_llm_token_cap`（默认 `200000`，设 `null` 关闭告警）。`_read_config` 优先读 `state/config.json`，兼容旧的外层 `config.json`。
- 其他校验过的键：`pending_cap`、`raw_cap_mb`、`queue_timeout_seconds`、`precompress_sample_cap`（null 或正整数）、`chain_compress_threshold`（默认 200）、`chain_compress_keep`（默认 10）、`fingerprint_threshold_s`（默认 30.0）、`exclude_globs` / `fingerprint_excludes`（字符串列表）、`smoke_command`（null 或字符串）、`scope`（null 或字符串）。
- 非法类型或负数会直接抛 `RelayError` 拒绝执行，不会静默回退默认值。

## 4. 保险丝：周飙升熔断 + 月度软上限

### 4.1 周飙升保险丝（硬熔断，作用于汇总与写会话卡）

- **触发条件**（`compute_fuse`）：最近 7 天的 LLM tokens（非 noop 汇总行 + 全部会话卡行）≥ `FUSE_SPIKE_FLOOR_TOKENS`（5000）**且**严格大于最近 8–14 天（上周窗口）tokens 的 3 倍（`FUSE_SPIKE_RATIO = 3.0`）。上周窗口为 0 视为无基线，不触发；用严格 `>` 比较。
- **触发后的效果**：
  1. **写会话卡被拒**：`write_session_card` 检查 `compute_fuse(store_dir)['tripped']`，为真时抛出 `RelayError`（「成本保险丝已触发，会话卡暂停写入」）。通过 `hook stop` 调用时写卡异常只作为 `card.error` 返回，不阻断 capture 和 enforce。
  2. **汇总降级为确定性拼装**：`_summarize_locked` 用 `fuse_tripped`（内部调 `evaluate_fuse`）检查；若触发且本次传了非自动生成的 `semantic_text`，则丢弃该语义文本并标 `fused=True`，按零模型调用的确定性拼装写状态块与计数（`summarize.jsonl` 行里 `fused: true`）。汇总本身**不会中止**，状态块照常落盘。
- **自动恢复**：窗口内 tokens 随时间滑动回落到阈值以下时自动解除（没有 `--clear-fuse` 命令；`evaluate_fuse` 会把触发/解除转换时间记入 `stats/fuse.json` 的 `tripped_at` / `cleared_at`）。在 `resume`（只读默认路径）与 `panel-data` 中只调用纯计算的 `compute_fuse` 并渲染成本横幅，不在只读路径写 `fuse.json`。

### 4.2 月度软上限（只告警，不阻断也不降级）

- 当月 LLM tokens（同样含汇总 + 会话卡）超过 `monthly_llm_token_cap` 时仅置 `cap_alert: true`。
- 在 `resume` 的「成本保险丝」段和 `panel-data` 的 fuse 字段里可见，**不会仅因月度超上限而熔断**；写卡和正常带语义汇总仍照常进行。
