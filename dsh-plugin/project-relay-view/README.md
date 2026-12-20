# Project Relay 视图

DSH 的 Project Relay 视图插件。三个入口：

- **左侧边栏 → Project Relay**：全局总览，列本机登记的所有 Project Relay 项目；不跟当前会话走。
- **会话视图标签 → Project Relay**：当前会话工作目录的档案详情。
- **会话面板 → Project Relay 小节**：当前档案的摘要。

数据不是这个插件自己解析的：每个页面都调用 `relay panel-data --root <项目根>` 的 JSON 快照（唯一懂档案格式的是 relay 自己）。显示项目/目标、各 Agent 的正在做什么/下一动作/阻塞/登记时间（每个 Agent 一行）、待办、最近会话卡、健康、成本。成本没有统计行时显示「未采集」，不摆假的 0。

这个插件只读，不修改档案。
