# Project Relay 会话视图

一个 DSH 的会话视图插件：读取当前会话所在项目的 `.project-relay/` 档案，显示：

- 项目名 / 项目 ID / 档案路径 / 总目标
- 正在做什么（agents/<name>/state/status.json，来自 `relay status set`）
- 待办（`## T-NNN` 未闭环条数）
- 最近会话卡（具体卡片的最新几张）
- 档案健康（校验清单）
- 本月 LLM token 与月度上限

## 使用

安装后在会话的视图标签里选 **Project Relay**，或在会话头部面板的「Project Relay」小节看摘要。

数据来自当前会话的工作目录（`workingDirectory`）向上找到的 `.project-relay/`；找不到时会提示。

这个插件只读，不修改档案。
