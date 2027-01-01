# project-relay v3 地基

> 实现：`scripts/relay.py`（标准库 only）。v3 本版只留 DeepSeek Harness 与 ZIP 交接；
> v1 人审工具（`relayctl.py`、`init_project.py`）、Git 打包、服务器载体、
> 文件夹载体、回溯建档、晋升通道、Cursor 解析器、插件市场、PyPI 发布打包、
> accept/sync-accept 验收脚本已全部删除，不在本片范围。
> 注意：仓库内**仍保留** shell 入口 `scripts/install.sh`——它只是一个薄封装，
> 负责把本仓库 clone / `git pull --ff-only` 到 `~/.local/share/project-relay`
> （可用 `--dir` / `RELAY_DIR` 指定），然后调用 `relay.py init` 和
> `recipe install --tool deepseek-harness --home "$HOME"` 把技能装到
> `~/.agents/skills/project-relay`。它替代的是手工 clone + recipe install 这几步，
> 与上面删除的 v1 旧安装/同步脚本不是一回事。

## 记忆仓

- 根目录：`<项目根目录>/.project-relay/`（`init` 时建，`.gitignore` 和
  `.git/info/exclude` 兜底，默认不进 git；换设备只走 ZIP）。项目身份由根目录下的
  `project.json`（含稳定 `project_id`、`schema_version`）认定；不再有远端键或弱身份键。
  本机 `~/.project-relay/registry.json` **只是定位缓存**（可用环境变量
  `PROJECT_RELAY_HOME` 改位置）：供 `relay locate` / `relay open` 按名字找项目，
  可重建、不算项目身份，不进 ZIP，也不进完整性清单。
- 外层（总目标与总记忆，要精简）：`goal.md`、`state.md`、`backlog.md`、
  `decisions.md`、`stack.md`、`outlook.md`、`index.md`（指路表）、`receipts/`、
  `state/`（目标机件暂存）、`checksum-manifest.json`（整树完整性清单，排除锁文件、
  `stats/` 与 `is_local_only_path()` 认定的本机状态文件）以及 `project.json`。
- 各家目录 `agents/<agent>/`：`memory.md`、`decisions.md`、`lessons.md`、
  `backlog.md`、`changes.md`、`goal.md`、`log.jsonl`、`raw/`、`state/`、`tx/`、
  `backups/`。现役只有 `deepseek-harness/`（DSH，弱档，技能目录）有全套骨架；
  旧版其他 Agent 目录只在旧档案里只读兼容。
- **子模块排除**：指纹计算跳过子模块路径（mode 160000 的 gitlink），缺口
  记在快照 `gaps`；子模块内部不在本仓档案范围内，想接力须在子模块仓内
  单独建档。缺口标注位置见 `references/v2-boundaries.md`。
- 全部档案为纯文本（JSON 规范序列化、Markdown 文档），不引入数据库引擎。
- **写入纪律**：全部写入必须经 `atomic()`（同目录临时文件 → fsync →
  os.replace，新文件 0644、已有文件保原 mode）。任何直接 open 写档案文件
  的代码路径视为缺陷。
- **锁**：同一家开两个会话同时写自己那份，用该家目录下的小文件锁排队；
  外层写（目标确认、新 Agent 加入、会话卡/capture/summarize/resume 写 state.md、
  导入确认与导出 zip）拿外层小锁。锁使用非阻塞轮询（Windows `LK_NBLCK`、
  POSIX `LOCK_NB`），默认 30 秒拿不到就抛可读的 `RelayError` 超时错误并关闭句柄，
  不再依赖 Windows `LK_LOCK` 隐式的约 10 秒重试或 POSIX 无限阻塞。跨设备合并不上走分叉检测与合并兜底。

## 项目身份

- 身份以项目根目录下的 `.project-relay/project.json` 为准（`project_id` 在迁移后保持不变），
  目录位置决定当前读写哪一份档案；不再有 remote 键、弱身份键。
- 本机定位缓存 `~/.project-relay/registry.json` 只加速查找、可重建：
  `relay project move --to <新目录>` 迁移项目目录并保留 `project_id`，
  `relay project adopt` 把已有档案登记进本机缓存，`relay project upgrade` 补齐 `schema_version`
  并刷新 checksum 清单。
- `relay init` 在项目根目录建档；`relay agents` 打印指路表（哪个 Agent 的
  记忆文件在哪）。「正在做什么」由 `relay status set --agent <名> --doing "…"` 写入
  `agents/<agent>/state/status.json`（该文件不在 local-only 排除清单内，会进完整性清单、随 zip 共享；
  导入时本机 `status.json` 保留不覆盖，对方状态写进本机私有的 `state/status-imported.json`），
  供 `resume` 和 `panel-data` 展示，不要手改 `state.md`。
- 项目仓目录只在 init / import-zip 时创建；日常命令查不到档案只报错并提示 init。

## 目标层（唯一需要人确认的内容）

- 流程：`goal draft --file <草案>` → `goal show`（diff）→ `goal confirm`
  （确认收据）或 `goal confirm --tentative`（暂定，无收据）。
- 确认收据存 `receipts/goal-<序号>.json`：目标文件哈希、确认时间、确认渠道、
  上一份收据文件哈希（收据链）；`receipts/goal-history/` 留目标变更历史。
- 注入前验哈希：`goal check` / `goal inject`。目标被改动时注入停止，只展示
  上一版已确认目标的只读副本（标注「可能已过期」），并用 `goal show` 摆出差异。
- 暂定目标注入时带水印，不可当硬约束执行；复访触发：下次里程碑到达时 /
  下次交接时 / 用户主动提起时。
- 用户明确不建目标：`goal decline`，目标文件只留一行决定记录；此后里程碑刻度
  自动失效、注入明示无目标档案，不反复追问。若此前已有已确认收据或暂定态，
  拒绝时一并退役（旧目标归档、收据与暂定态删除），否则状态会误判 tampered、
  注入仍吐旧目标。
- 各家目标必须与总目标一致：写某家目标时盖上当前总目标的哈希，resume 比对，
  过期或没盖章的都列出来。
- **诚实边界**：本地哈希收据防的是「目标被静默改动后继续当已确认版本用」，
  不是签名，不防有本机写权限者的蓄意伪造；用户未逐字看过的自动生成目标
  只能算暂定，不能算已确认。

## 命令一览

`relay init`、`relay agents`、`relay goal draft/show/confirm/check/inject/decline/status`、
`relay agent-goal --agent <名> [--set/--file]`、`relay stack/outlook`、`relay log`。
全局选项放在子命令之前：`--root <项目路径>`。
