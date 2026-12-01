---
title: YY-Flow单角色与完整自动编排使用指南
module: workflow
stage: Phase-4+Wave2
type: guide
status: active
updated_at: 2026-11-27
tags: [单角色, 自动编排, MCP, 执行契约, 使用指南]
---

# YY-Flow 单角色与完整自动编排使用指南

日常用自然语言描述需求；首次接入和权限调整才需要配置。提示词表达目标与授权，不能替代真实工具调用、独立审查、必测验证或用户验收。当前 `main` 分支已包含阶段 3/4（MCP、多客户端一键接入）及 Wave 0–2（Standard 执行契约硬门禁、全量 P1 加固、可选并行预跑、三平台 CI）。

## 1. 三个组件各做什么

| 组件 | 职责 | 不负责 |
| --- | --- | --- |
| Skill / 角色规则 | 规定职责、流程、执行契约与质量门禁 | 不因加载文件就自动启动所有角色 |
| 客户端子代理 / Production Runner | 调度开发、审查、测试，执行代码工作 | 不因接入 MCP 就自动获得宿主权限 |
| YY-Flow MCP | 提供统一的任务查询、受控写入、证据提交和验收申请接口 | 不启动角色，不同步聊天，不自动读取任意业务文件 |

例如：Cursor 完成开发并把任务更新为“审查中”，另一个已连接同一项目登记的客户端可通过 MCP 查到该状态。只修改代码却没有更新任务，不会自动产生进度。不同电脑上的两份本地看板也不会因为安装了同一个 MCP 就自动同步。

完整开发仍由客户端或 Runner 执行；MCP 是可选的数据与流程接口，不是执行引擎。没有 MCP，也可通过 YY-Flow 的公开 CLI 操作本地看板。

## 2. 先接入一次，再开始使用

### 新项目（推荐共享安装）

Windows 下先从工具仓库执行共享安装，电脑保留一份中立代码根；每个业务项目只做一次接入，不必各自克隆整套源码：

```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\install_global.ps1
$skill = "$env:USERPROFILE\agent-skills\multi-agent-flow"
python "$skill\scripts\setup_project.py" --project-root "D:\work\demo" --skill-root "$skill" --clients cursor,codex,antigravity
# 确认预览后才写入
python "$skill\scripts\setup_project.py" --project-root "D:\work\demo" --skill-root "$skill" --clients cursor,codex,antigravity --apply
```

接入生成客户端配置、角色规则和项目数据入口，默认只授予当前系统用户 `read`。架构识别与开发任务不是这次接入自动完成的；新项目首次需要时再明确要求初始化，已有项目不要重复初始化。

### 已有项目

保留看板、Checkpoint 和 Evidence。内嵌代码安装在 `.yy-flow/skill` 时可省略 `--skill-root`；共享安装沿用原代码根。先预览再 apply：

```powershell
python .yy-flow/skill/scripts/setup_project.py --project-root . --clients cursor,codex,antigravity
python .yy-flow/skill/scripts/setup_project.py --project-root . --clients cursor,codex,antigravity --apply
python .yy-flow/skill/scripts/setup_project.py --project-root . --diagnose
```

更新代码前检查代码根没有本地修改。共享安装用 `install_global.ps1 -Ref main`；内嵌 Git 安装检查后用 `git -C .yy-flow/skill pull --ff-only origin main`。拒绝脏目录时不要强制覆盖、自动 stash 或结束用户进程。

同名非受管配置、旧角色文件或用户修改引起 `CONFLICT` 时停止，列出差异并获得迁移授权；不要删文件或伪造受管哈希来绕过保护。**接入生成器面向默认只读配置；已人工授权写入的项目，不要直接重跑 apply 并假定原权限会保留。** 必须先备份并核对预览。

### 客户端连接确认

在客户端打开配置所在的项目根目录，而不是其子目录。常见入口：

- Cursor：`Customize → MCPs` 中启用项目服务器。
- Codex：项目级 `.codex/config.toml` 中独立 `mcp_servers` 表。
- Antigravity：项目插件为 `.agents/plugins/yy-flow/{plugin.json,mcp_config.json}`。孤立的 `.agents/mcp_config.json` 不是当前 App 的项目发现入口。
- 重新加载项目或新建会话后，先查看实际工具列表，再调用 `get_project` 和 `list_tasks`。

工具名可能带客户端或插件前缀，例如 Antigravity 的 `yy-flow_yy-flow`；以真实工具列表为准。Antigravity 排查项目插件时，正式 `GetAllPlugins` 查询须传当前项目的 `workspaceUris`；全局列表为空不能证明项目插件不存在。MCP Tools 的 Allow/Deny 页面控制权限，不负责注册服务器。

生成器的 STDIO 协议自检不等于真实客户端已连接。隔离项目三客户端只读验证通过，也不代表每个业务项目或其写入权限已经验证。

## 3. 执行契约与质量门禁（核心升级）

### 四种执行模式（领取前必须显式登记）

新任务在领取前通过 CLI（`--execution-mode`）、MCP（`create_task.execution_mode`）或 Runner 持久化执行契约；同一任务卡换客户端、退回或恢复后继续沿用，不得静默切换或降级：

| 执行模式 | 实际质量链 | 适用边界与硬红线 |
| --- | --- | --- |
| `standard` | Builder → 独立 Reviewer → 受控测试（必测计数核验）→ 独立 QA → EvidenceGate → 用户验收 | 默认正式链；必须绑定 Runner 隔离 worktree 与真实角色调用证据；主对话先改代码再事后补叫开发、或复用上一轮回执均被拒绝 |
| `lite` | Builder → 必要检查 → 独立 Verifier → 用户验收 | 仅限已核实低风险；高风险（权限/资金/隐私/数据库迁移/生产部署）或不明确时保持 Standard，不得降级 |
| `docs-short` | 文档实现 → 必要检查 → 用户验收 | 仅限低风险 Markdown；秘密扫描、frontmatter 与目录约束通过 |
| `legacy-single` | 旧单角色 / 对话开发兼容契约 | 用于不走 Runner 检查点的对话开发或历史单角色任务；必须显式登记，**不得冒充 Standard 独立角色交付** |

- **历史未登记任务**：只读查阅不受影响；继续推进流转前必须显式选定并登记上述四种契约之一。
- **策略或检查点损坏/矛盾**：门禁保留原状态并给出恢复方式，严禁静默降级或放行。
- **原生聊天诚实边界**：纯对话原生模式当前无法在代码层独立核验角色编辑归属（`verify_cursor_task_receipt` 固定返回 `RECEIPT_UNVERIFIED`），不会伪造弱回执；需要强 Standard 独立证明时改走 Runner 入口，否则显式登记 `legacy-single`。
- **必测项硬门禁（不以退出码 0 替代）**：测试前冻结 `AC → 必测套件 → 判定条件`。测试套件（支持 `pytest`、`Vitest`、`Jest`、`Go`、`Maven`）必须核对实际收集数（`collected`）与执行数（`executed`），编译失败或执行 0 项均硬阻断；构建命令（如 `npm run build`、`tsc`、`go build`、`mvn compile`）按退出码与编译错误判定；仅契约预先声明的可选离线项跳过时允许继续。
- **隔离候选与“不自动提交”兼容**：Runner 在隔离 worktree 上生成受控候选提交，用户主工作区与主分支全程零自动提交；审查与测试读取同一份不可变候选，验收后再由用户决定合流。

## 4. MCP 权限与操作边界

写入需要同时满足：项目 `write_enabled: true`、登记身份有对应 scope、身份角色合法、任务状态/版本与执行契约门禁通过。

| 操作 | Scope | 作用 |
| --- | --- | --- |
| get_project / get_task / list_tasks / get_status | read | 查询项目、任务、状态 |
| create_task / transition_task | task.transition | 建卡（可带 `execution_mode`）及合法状态流转 |
| submit_evidence | evidence.submit | 提交结构化证据；接收不等于认可 PASS |
| request_acceptance | acceptance | 申请用户验收，返回确认编号；不直接验收 |
| soft_delete / restore | admin | 管理操作；日常开发通常不需要 |

只给指定项目授权，不为省事授予 `admin`。默认登记位于数据根 `user_data/mcp_registry.json`（以客户端 `--registry` 实参为准）；修改后需重连客户端。STDIO 身份基于真实操作系统用户身份（Token SID / `geteuid`），不可通过环境变量伪造。

scope 不等于角色：DEV 只能按自身职责建卡、领取、提交开发结果，不能冒充 Reviewer/QA/PM。写前读取最新 `task_version`，写请求使用 `expected_version` 和唯一幂等键；超时先查回、重试沿用同一幂等键。普通 `transition_task` 不能直接推进【已验收】。

## 5. 日常提示词模板

不必背工具参数；明确“哪个项目、做什么、采用哪种执行契约、允许改什么、如何验收”。下面模板不授予修改全局设置、扩大项目权限或绕过质量门禁的权限。

### 查询进度（不修改）

```text
通过 YY-Flow MCP 查询当前项目的状态和最近 5 个任务，汇总阻塞项。
项目 ID：<真实登记 ID>。
只查询，不建卡、不修改文件。若工具不可用，报告实际错误，不模拟结果。
```

### 新需求／完整开发

```text
使用 YY-Flow 完成下面的需求。
项目根：<绝对路径>
项目 ID：<真实登记 ID>
执行入口：<Production Runner / 客户端原生对话（若无 Runner 检查点请显式登记 legacy-single）>
执行契约：<standard / lite / docs-short / legacy-single>
改动范围：<允许与禁止改动的目录>
需求：<目标及业务行为>
验收标准：
AC-01：<正常输入与可观察结果>
AC-02：<失败、边界及权限行为>
AC-03：<本项目必要测试与兼容要求>
测试命令：<项目真实命令，区分必测与可选离线项>

先读取项目 Skill、规则、看板和现有任务，检查未提交改动。
查重后建卡并在领取前显式登记执行契约，再实施；不擅自降级。
MCP 可用且权限允许时，用其查询或写入任务；角色调度仍由客户端或 Runner 完成。
保留用户改动，不同时启动原生流程与 Runner 处理同一卡。
权限不足、缺少独立执行能力、必测未执行或证据不满足时停止说明，不自行提权或伪造回执。
完成后提交所需证据；停在【已完成】等待我的确认。
报告任务 ID、执行契约、候选 SHA、角色调用、必测计数/退出码和最终状态。
不自动验收、提交到主分支、推送、合并或发布。
```

### 单角色

```text
YY-Flow 单角色：<DEV / Frontend / Reviewer / QA / Docs / Architect / DevOps / PM>。
任务：<任务 ID>；固定候选：<SHA>；范围：<目录或检查内容>。
只履行该职责。Reviewer/QA 不修改业务代码、不代行其他质量角色；
返回绑定候选的真实结论，由合法协调者核验后推进状态。
```

### 换客户端继续原任务

```text
通过 YY-Flow MCP 查询项目 <项目 ID> 的任务 <任务 ID>。
先核对状态、已登记执行契约、当前处理人、候选与阻塞项，不依赖上一客户端的聊天记录。
先报告下一步；确认没有其他执行者运行后，沿用原任务、契约、策略和预算继续。
若需要本地源码或报告，请明确说明所需文件；不要声称 MCP 已同步聊天或全部产物。
```

若任务已等待用户验收，只核验交付物，不重新 start/resume。恢复失败沿用原卡，不另建“修复替代卡”。

## 6. Runner 命令与提速选项

先建卡（领取前登记契约）、准备需求与可执行 AC。示例从业务项目根执行；Adapter、数据根和测试命令必须匹配实际安装：

```powershell
# 建卡并登记执行契约
python .yy-flow/skill/scripts/quick_task.py create --name "<任务名>" --role PM --assignee 李开发 --type A --execution-mode standard

# 启动 Runner（支持多条 --test-command，含构建命令与多框架测试）
python .yy-flow/skill/scripts/run_task.py start --task-id Txxxx --project-root . --authority-root .yy-flow --builder-adapter codex_cli --reviewer-adapter codex_cli --qa-adapter codex_cli --profile standard --test-command "python -m pytest -q" --approve

# 只读查状态 / 断点恢复
python .yy-flow/skill/scripts/run_task.py status --task-id Txxxx --project-root . --authority-root .yy-flow
python .yy-flow/skill/scripts/run_task.py resume --task-id Txxxx --project-root . --authority-root .yy-flow --approve
```

- 公开参数是 `--profile`；`--approve` 不绕过 Host 权限。共享安装用实际代码根调用脚本，数据根仍指向业务项目。
- **Standard 并行预跑（默认关闭，灰度试行）**：开启 `parallel_prerun` 后，候选冻结时同步启动 Reviewer 审查与独立隔离环境中的确定性本地测试；Reviewer 通过可直接复用有效预跑证据，拒绝或候选变化标为 `INVALIDATED`，旧候选晚到结果仅归档原候选、不污染新候选。
- **开发期快检与冻结全量**：在工具仓库或已分层项目中，开发返修期可用 `pytest -m "not slow"` 快速验证，源码冻结准出跑一次完整全量（`python -m pytest` + `ruff check` + `check_secrets.py` + `git diff --check`）。
- 运行中只监控，不重复启动。权限拒绝停在 `APPROVAL_REQUIRED`；`NEEDS_USER_INPUT`、失败或预算耗尽时报告并等待。`/yy-flow auto` 是模拟链，不是真实自动开发。

## 7. 验收、恢复与移除

用户验收是单独动作。先核对候选、AC、独立角色、必测收集/执行数与检查结果；申请成功不等于批准。

- **Runner**：停在 `PENDING_USER_ACCEPTANCE`，使用返回的 `confirmation_request_id` 执行 `run_task.py accept/reject`；拒绝须说明原因，再 resume 原任务。
- **MCP**：`request_acceptance` 返回独立的 `confirmation_id`。用户在本机可信终端执行下面命令，核对交互信息后批准或拒绝；不要把这一步交给模型自动确认。
- **单角色 / `legacy-single`**：按合法状态 CLI 与真实用户明确授权推进【已验收】。

```powershell
python .yy-flow/skill/scripts/mcp_server.py acceptance --registry "<实际登记文件>" --id "<MCP confirmation_id>" --decision approve
# 拒绝时将 approve 改为 reject；不要把 Runner 的编号填入 MCP 命令。
```

配置事务失败时，先 diagnose；恢复与移除默认只预览，`--apply` 才写入（共享模式建议一并传 `--skill-root`）：

```powershell
python .yy-flow/skill/scripts/setup_project.py --project-root . --recover
python .yy-flow/skill/scripts/setup_project.py --project-root . --recover --apply
python .yy-flow/skill/scripts/setup_project.py --project-root . --remove
python .yy-flow/skill/scripts/setup_project.py --project-root . --remove --apply
```

移除只处理未改动的受管 MCP 条目，保留第三方服务、角色和业务数据。不删除看板、不直接编辑 `board.json`，不改全局 Host 权限。

## 8. 当前适用边界

- 本机 STDIO 不需要独立服务器；HTTP 入口仅限回环访问，公网生产与 TLS 部署不在开箱支持范围。
- 真实客户端 SSE、官方 MCP SDK 后端、SQLite 审计迁移、Jira/飞书及公网部署当前未作为默认交付能力；Windows/Linux/macOS 跨平台 CI 已配置在 `.github/workflows/ci.yml`，以 GitHub Actions 实际运行结果为准。
