---
name: inspect-session
description: Inspect, audit, and analyze coding agent conversation transcripts (Claude Code JSONL, Antigravity/Gemini, MiniMax Code, CodeBuddy CLI). Use when the user asks to check what files an agent modified, review Git commits and commands run in a past session, inspect conversation timelines, compare branched DAG forks, search past interactions, export structured Markdown reports, or render a session as a screenshot-ready HTML page that looks like the Claude Code desktop app.
---

# Inspect Session

审查、诊断与结构化分析 AI 编程智能体（Claude Code、Antigravity / Gemini CLI、MiniMax Code、CodeBuddy CLI）的历史会话记录。

专为回答「**这个会话改了哪些文件？**」、「**对 Git 仓库执行了哪些操作？**」、「**会话分叉后两条路径各自做了什么？**」、「**将会话导出为整洁的 Markdown 报告**」以及「**把会话复原成 Claude 桌面版的样子拿去截图**」等场景设计。

---

## 快速使用 (Quick Start)

脚本只用标准库，任何 Python 3.10 及以上都能直接运行（作者的机器上写成 `uv run` 也一样）：

> **路径**：下面的命令统一写 `~/.agents/skills/inspect-session/`。装在别处也能用，换成实际位置即可：`~/.claude/skills/inspect-session/`、`~/.gemini/config/skills/inspect-session/`，或相对本 SKILL.md 的路径，三处有一处存在就行。

```bash
# 1. 会话总览（统计、角色轮次、工具调用分布、分支拓扑）
python3 -u ~/.agents/skills/inspect-session/scripts/inspect.py <JSONL_PATH>

# 2. 文件变更与 Git 变更审计（核心：回答会话修改了什么）
python3 -u ~/.agents/skills/inspect-session/scripts/inspect.py <JSONL_PATH> --changes

# 3. 详细 Git 操作审计（查看所有 git commit, push, diff, status）
python3 -u ~/.agents/skills/inspect-session/scripts/inspect.py <JSONL_PATH> --git

# 4. 对话时间线流（按时间查看用户输入与模型回应）
python3 -u ~/.agents/skills/inspect-session/scripts/inspect.py <JSONL_PATH> --timeline

# 5. 错误与失败审计（定位所有抛错工具与退出码）
python3 -u ~/.agents/skills/inspect-session/scripts/inspect.py <JSONL_PATH> --errors

# 6. 会话内关键词搜索
python3 -u ~/.agents/skills/inspect-session/scripts/inspect.py <JSONL_PATH> --search "关键词"

# 7. 导出结构化 Markdown 审计报告
python3 -u ~/.agents/skills/inspect-session/scripts/inspect.py <JSONL_PATH> --export-md /path/to/report.md

# 8. 复原成 Claude Code 桌面版样式的 HTML 页面（用来截图）
python3 -u ~/.agents/skills/inspect-session/scripts/inspect.py <JSONL_PATH> --export-html /path/to/session.html
```

脚本只用标准库。机器上没有 `uv` 时，直接用现有的 Python 3 跑也行（`python -I .../inspect.py <JSONL_PATH>`；Windows 上用 3.13 实测过）。

**Windows 中文控制台**：输出被管道接走时 stdout 是 GBK，旧版脚本打到第一个 `✓` 就 `UnicodeEncodeError` 退出。
现在状态符号本身就是 ASCII（`[ok]`、`[X]`，角色标签不带 emoji），各平台输出一致；
会话内容里 GBK 等非 UTF 编码编不了的字符写成 `?`；`--json` 改用 `\uXXXX` 转义，内容不丢。`PYTHONIOENCODING` 救不了这个问题：
`python -I` 会忽略所有 `PYTHON*` 环境变量，所以修在脚本里。

### 怎么找到会话文件

| 智能体 | 目录 | 取哪个文件 |
| :--- | :--- | :--- |
| Claude Code | `~/.claude/projects/<项目路径转义>/` | 该目录下最新的 `*.jsonl` |
| Antigravity | `~/.gemini/antigravity-cli/brain/<session-id>/.system_generated/logs/` | `transcript.jsonl`（脚本自动合并 `transcript_full.jsonl` 的完整内容） |
| MiniMax Code | `~/.minimax/v2/sessions/<年>/<月>/<日>/` | 目录名以 `-session_` 结尾的那个，取其中的 `messages.jsonl` |
| CodeBuddy CLI | `~/.codebuddy/` 下（具体子目录未实测） | 文件名是 `<session-id>.jsonl`：`find ~/.codebuddy -name '<session-id>.jsonl'` |

---

## 核心功能与使用场景

### 1. 变更审计 (`--changes` / `--git`)
当用户询问类似「*这个会话对我的项目改了什么？*」、「*刚才 Claude 提交代码了吗？*」时使用：
- **`--changes`**：自动归纳被创建或编辑的文件列表（包含操作行号、修改行数增减对比 `+X/-Y`、执行成功与否），并附带执行的 Git 命令汇总。
- **`--git`**：逐条列出所有 Git 操作（commit 信息、操作意图说明、原始命令、终端输出预览、退出状态）。

### 2. 分支深度感知与分支对比 (`--diff-branches` / `--branch`)
在 Claude Code 会话因 retry 或并发 resume 发生 DAG 分叉（多分支）时：
- **`--diff-branches 1 2`**：精准定位分叉点（Fork Point），并对比分支 1 和分支 2 在分叉之后：
  - 各自执行了哪些独特的工具调用与文件改动
  - 各自进行了哪些独特的用户对话
  - 辅助用户在运行 `trim-branch` 剪枝前，直观确认应该保留哪一条分支。
- **`--branch N`**：约束任何审计视图（`--summary`, `--changes`, `--timeline` 等），仅沿着第 N 条最深分支的血统链（Leaf -> Root）进行回溯分析。
  - **什么算分支**：链建在全部记录上（只装 tool_result 的 user 记录、attachment、hook 摘要也在链上，只是不显示），只有 user / assistant 记录能当分支末梢。并行工具调用、Skill 注入的 `isMeta` 正文、流中断时写下的 `API Error` 合成记录，都会在主线旁留下悬空的叶子：它们是同一条助手消息里的死胡同，不算分支，归进它们长出来的那条分支。所以线性会话只有 1 条分支，`--branch 1` 与不加 `--branch` 的计数一致；真分叉来自 rewind / 重试，即同一个父记录下出现新的提示或新的回复。
  - `N` 超出范围时报错退出，不会静默退回到整个文件。

### 3. 会话时间线 (`--timeline`)
按时间先后顺序展示会话演进：
- `--user-only`：只看用户的 Prompt 轨迹。
- `--tools-only`：只看工具执行流水。
- `--full`：展开完整消息文本（不进行 100 字符省略截断）。
- `--limit N`：限制展示条数。

### 4. 故障排查 (`--errors`)
快速过滤出会话中所有失败的操作：
- 失败的 Bash 命令（非零退出码）
- Hook 拦截警告（如 PreToolUse 守卫拦截）
- 文件编辑失败、权限拒绝或找不到目标内容错误

### 5. 复原成可截图的 HTML (`--export-html`)
用户想把会话截图给别人看（「复原成可截图的格式」「导出成网页」「做成 Claude 桌面版那样」）时用。
渲染代码在 `scripts/html_export.py`，由 `inspect.py` 按路径加载，所以 `python -I` 下也能用。
产物是单个自包含的 HTML 文件，不含脚本，不请求外部资源，图片以 data URI 内嵌，可以离线打开。

页面上会显示：
- **用户消息**：靠右的圆角气泡，`@文件` 提及显示成蓝色标签。日期和操作图标在鼠标悬停时出现，和 App 一样，平时只占位不显示。
- **工具调用**：连续的调用折叠成一行灰字，例如 `Ran 4 commands, read x.txt`、`Ran 5 commands (1 failed)`、
  `Created 3 files +413`。组里读到的图片显示最后 3 张缩略图，其余的计为 `+N`。
  点这一行会展开，列出每个调用的命令、输出和 diff；加 `--expand` 则全部默认展开。
- **回复正文**：渲染 Markdown，支持标题、嵌套列表、表格、代码块、链接、任务列表。
- **不显示的内容**：`update_plan`、`wrap_up`、`TodoWrite` 和 `ToolSearch`，因为 App 也不把它们放进对话流。

`--branch N` 渲染第 N 深的分支，分支的划分和编号与其他视图相同（见上文「什么算分支」）。不加这个参数时，渲染的是**末梢最后写入的那条分支**，也就是 App 打开会话时显示的那条。分支包含挂在它上面的死胡同记录，所以并行调用里不在 parentUuid 主链上的那几个调用也会显示，折叠行的计数不会少。

下面这些规则是对着 App 截图逐项核对出来的：
- `+N −M` 取自 Edit/Write 结果里的 `structuredPatch`。新建文件按行数计算，文件末尾的换行不单独算一行，所以是 `+59` 而不是 `+60`。
- 思考块默认不显示。但如果记录带 `thinkingDisplay: "updates"`，其中非空的思考块是写给用户的进度说明，App 会当正文显示，这里也照样显示。
- 一组调用只涉及一个文件时显示文件名（`read bxcl0fqlx.txt`），涉及多个文件时显示数量（`read 3 files`）。

关于截图：
- **字体**：用 Windows 上的 Chrome 或 Edge 打开，缩放保持 100%。App 自带的 Anthropic 字体用不了，页面改用 Georgia 和微软雅黑。
  中文字形单独缩小到约 18.8px，跟 App 一致，所以换行位置基本和 App 相同；英文字形会略有差别。
- **整页截图**：DevTools 里按 `Ctrl+Shift+P`，执行 `Capture full size screenshot`。
- **无头截图**（实测过）：把 HTML 复制到 Windows 侧的目录，用 `wslpath -w` 转换路径，再调用
  `chrome.exe --headless=new --hide-scrollbars --force-device-scale-factor=1 --user-data-dir=<单独目录> --window-size=981,<高度> --screenshot=<png> <file URL>`。
  截图高度就是窗口高度，长页面要把高度给够。

限制：
- Antigravity、MiniMax、CodeBuddy 会话走通用路径，有气泡、正文和工具折叠行，但没有 diff 行数，也没有缩略图。
- 回复里的文件链接保留蓝色下划线样式，但不能点击，因为链接目标是本机路径。
- 只有深色主题。

### 6. 格式兼容性
脚本原生自动识别四种格式，无需显式指定参数：

| 格式 | 会话文件位置 | 识别特征 |
| :--- | :--- | :--- |
| **Claude Code** | `~/.claude/projects/.../*.jsonl` | 顶层 `type`、`parentUuid` DAG、`ai-title`、`tool_use` / `tool_result` |
| **Antigravity / Gemini** | `~/.gemini/antigravity-cli/brain/<session>/.system_generated/logs/transcript.jsonl` | 顶层 `step_index`、`PLANNER_RESPONSE` / `GENERIC`、`run_command` |
| **MiniMax Code** | `~/.minimax/v2/sessions/<Y>/<M>/<D>/<session>/messages.jsonl` | 顶层 `message_id` / `turn_id`、`message.role` 为 `toolResult` / `custom` |
| **CodeBuddy CLI** | `~/.codebuddy/` 下的 `<session-id>.jsonl` | `session-meta.meta` 含 `codebuddy.ai/*` 键，`_meta.baggage` 含 `codebuddy.session_id`；顶层 `type` 为 `message` / `reasoning` / `function_call` / `function_call_result` |

CodeBuddy 也有顶层 `type` 和 `ai-title` 记录，旧版脚本把它误判成 Claude Code，报 0 个提问、0 次工具调用。
现在按 `codebuddy` 标记先认出来。

各格式的坑（脚本已处理，列在这里是为了让你读懂输出）：

- **Antigravity：调用记录与工具结果是交错的**。文件行序不等于因果序——一次发两个调用时，
  第一个结果可能写在调用记录**之前**。脚本按 `(created_at, 文件位置)` 排序后再配对，
  每个结果归还给最早那个还在等结果的调用。按文件顺序配对会让结果整体错位一格。
- **Antigravity：工具输出会被截断**。同目录另有一份 `transcript_full.jsonl`；
  脚本检测到 `truncated_fields` 时自动把完整内容合并回来（截断点在 2 KB，
  不合并就搜不到后半段正文）。
- **Antigravity：`chunks/transcript/` 下是按字节切片的副本**，记录会跨切片边界，
  单个 chunk 不是合法会话。脚本检测到这个路径会把整组 chunk 重新拼回去，
  所以指向任意一个 chunk 都能得到与 `transcript.jsonl` 一致的结果。
- **Antigravity：失败有两种**。命令非零退出（`exited with code N`）和步骤执行失败
  （`Encountered error in step execution:`）。只看退出码会漏掉后者。
- **Antigravity：API 层错误是独立记录**（`ERROR_MESSAGE`），不属于任何工具调用，
  单独列为 `api_error`。
- **MiniMax：大输出被外置成 artifact**。`toolResult` 里只剩一段「请去读 artifact」的提示，
  真内容在会话目录的 `reports/tool-outputs/` 下。脚本把路径记进 `externalized_artifact`，
  `--errors` 会打印出来。
- **MiniMax / CodeBuddy：时间戳是 epoch 毫秒**（Claude Code / Antigravity 是 ISO 字符串），
  脚本统一格式化成本地时间（`--export-md` 里也是）。
- **CodeBuddy：一次模型回复拆成好几条记录**。`reasoning`、每个工具一条 `function_call`、
  一条 assistant `message`，共用 `providerData.messageId`。脚本按它合回一个 assistant 轮次；
  `reasoning` 是思维链，不进正文。模型名取 `providerData.model`，总览里显示。
- **CodeBuddy：不少 "user" 记录是工具链写的**。`command-caveat` 提示直接丢掉；
  `<command-name>`、`<local-command-stdout>`（斜杠命令及其输出）、`<task-notification>`
  （后台任务结束通知）和其他 `isMeta` / `skipRun` 记录显示为 SYSTEM，不算用户提问。
- **CodeBuddy：退出码在结果文本末尾**（`Exit Code: N`，同时在 `providerData.toolResult.rawResponse.exitCode`）。
  非零退出码、`status` 不是 `completed`，都算失败。
- **CodeBuddy：后台命令当场只回 `Status: Running in background`**，退出码要等后来的
  `<task-notification>`（`completed with exit code N`）。脚本按 `<tool-use-id>` 把它交还给原调用，
  后台命令失败也会进 `--errors`。
- **CodeBuddy：没有结果的 `function_call`** 是被打断或会话先结束了，算失败并列进 `--errors`。
  用户打断（assistant 记录 `Interrupted by user`）显示为 SYSTEM 事件，次数记在总览的 notes 里；
  其他 API 错误（`providerData.error`）和 Antigravity 一样列为 `api_error`。

**`--git` 也收 `gh`**：Bash 命令里的 `gh pr` / `gh api` / `gh issue` 等 GitHub CLI 操作和 git 命令一起列出，
各格式通用。

**只有 Claude Code 有分叉**：`--branch N` 和 `--diff-branches A B` 依赖 `parentUuid` 构成的 DAG，
其余三种格式是线性流，用 `--timeline` 看全程。CodeBuddy 的 `id` / `parentId` 也成链，但按文件顺序展示；
链上真有分叉时总览的 notes 会写出来。其余视图（`--summary` / `--changes` / `--git` /
`--timeline` / `--errors` / `--search` / `--export-md` / `--export-html`）四种格式通用（`--export-html` 在非 Claude 格式上没有 diff 行数和缩略图）。

---

## 与其他会话技能的分工与联动

- **`inspect-session`**（本技能）：**单会话行为审计与内容解析器**。在已知会话文件路径的前提下，完成零依赖的单会话透视（Git 操作账单、文件修改记录、分支差异对比、导出 Markdown、复原成可截图的 HTML）。
- **`trim-branch`**：会话分支裁剪：切除 DAG 拓扑分叉，安全抽取单个分支，并覆写原文件。
- **`cass`**：**全局跨会话搜索引擎**。跨 23+ 种 Agent 检索全局历史、关键词找过去的解决方案。
