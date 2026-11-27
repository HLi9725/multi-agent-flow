# Multi-Agent Team Workflow (多专家协同研发工作流 · YY-Flow)

<p align="center">
  <a href="https://yuanyii.github.io/multi-agent-flow/"><img src="https://img.shields.io/badge/🌐_Official_Site-Live_Demo-7C6CF0?style=for-the-badge&logo=googlechrome&logoColor=white" alt="Official Website"></a>
  <a href="https://github.com/YuanYii/multi-agent-flow"><img src="https://img.shields.io/github/stars/YuanYii/multi-agent-flow?style=for-the-badge&logo=github&color=38BDF8" alt="GitHub Stars"></a>
  <a href="https://github.com/YuanYii/multi-agent-flow/blob/main/LICENSE"><img src="https://img.shields.io/badge/License-MIT-10B981?style=for-the-badge" alt="License"></a>
  <a href="https://yuanyii.github.io/multi-agent-flow/"><img src="https://img.shields.io/badge/Theme-Dark%20%2F%20Light-F59E0B?style=for-the-badge" alt="Theme Support"></a>
</p>

<p align="center">
  <b><a href="https://yuanyii.github.io/multi-agent-flow/">👉 点击访问官方互动主页 &amp; 在线看板全景演示 (GitHub Pages) 👈</a></b>
</p>

> **“不要让CV工程师变成YES工程师”** —— 契约驱动的 AI 多角色协同研发工作流技能包，将项目管理、架构、开发、前端、审查、测试、文档、运维拆分为 8 大专家角色，以五层防错门控、阶段准出核验与现代可视化看板，有效防范跨角色越权、打回碎片化与状态悬挂。

---

## 🌟 核心产品特性

- 👥 **8 大虚拟专家协同**：内置 PM（严经理）、架构师（钱架构）、后端开发（李开发）、前端开发（马前端）、审查员（周审查）、测试工程师（章测试）、文档工程师（李文通）、运维管理员（吕改特），各司其职、严守红线。
- 🎯 **L0/L1/L2 任务分级体系**：派单前执行“分级三问”，L0 即时问答无卡直答（免建卡且不产生冗余），L1 轻量任务走短链快速交付验收，L2 核心代码走开发-审查-测试全流程。
- 🚪 **阶段双向 Git 门禁体系 (Stage Start & Close Gates)**：
  - **阶段开工准入**：核验前序阶段结项完结性与 Git 清洁度，输出拉取新阶段特性分支的 Git 指令向导；
  - **阶段结项准出**：执行看板全终态、WBS 双向对账、架构技术总结、PM 复盘报告及 Git 工作区清洁度 5 项硬核验，放行后输出分支合并与打发布 Tag 提醒向导。
- 🔄 **GitHub PR 状态监听与合流自动解阻 (PR Gate)**：提 PR 自动挂起【已阻塞】释放活跃并发；监听检测到 PR Merged 后秒级推进至【已完成】，自动落盘 Merge Commit SHA 审计凭据并向 PM 严经理发送结构化验收通知。
- 📊 **现代交互看板与偏好持久化**：支持纯静态离线与本地 Web 服务双模（默认 32886 端口），支持 PR/Issue 徽标与外链安全渲染、筛选/排序条件持久化保持、卡片字段按需展示、右上角主题切换与按 Tab 智能工具栏联动。
- 🛡️ **五层防错门控与并发安全**：状态与处理人原子绑定、代码层越权硬拦截（Fail-Closed）、打回不拆单（在原卡追加 `DEF-TXXX-N` 缺陷）、过程报告原位追加防孤儿、全局排他锁并发防重号。

---

## ⚡ 核心快捷指令 (Slash Commands)

| 快捷指令 | 功能描述 |
| :--- | :--- |
| **`/yy-flow`** 或 **`/yy-flow start`** | **一键激活工作流**：执行 7 步标准初始化并唤起 PM 严经理进行项目鉴定与编排 |
| **`/yy-flow status`** | **看板全局大盘与健康巡检**：一键输出项目总体进度、交付周期 (Lead Time)、专家负荷与风险阻断告警（【已阻塞】PR / 滞留 / 超限） |
| **`/yy-flow kanban`** | **启动看板 Web 服务**：本地启动可视化看板服务并输出实际访问链接（默认 32886 端口） |
| **`/yy-flow sync-pr`** | **PR 状态监听与合流解阻**：扫描【已阻塞】任务，检测 GitHub PR Merged 自动推进至【已完成】并唤起 PM 验收 |
| **`/yy-flow auto`** | **纯模拟状态链**：零写入演示 A–G 类型流转，不调用真实 Host、不修改看板 |
| **`/yy-flow run`** | **真实自动编排（2F-PROD 通用 Runner）**：读取带逐项验收标准的任务，串行执行 Builder → Reviewer → QA；要求影响面审查、逐项验收覆盖、反向场景和受控命令证据，通过语义 EvidenceGate 后停在等待用户验收 |

> 💡 **业务流转与协同全走自然语言**：需求拆解建卡、阶段开工、阶段结项、认领、提审、测试与打回等日常研发生命周期，直接使用自然语言与 Agent 对话沟通，由对应专家在后台自主调度底层脚本。

---

## 🚀 快速开始（Agent 初始化）

**前置要求**：任一支持 Markdown/Skill 规范的 AI Agent（Antigravity CLI / Codex / Claude Code / Cursor 等）；离线看板模式**无需任何外部依赖或 Token 凭证**。

### 1. 安装技能包到项目 `.yy-flow/skill`

```bash
cd /path/to/your-project

# 方式 A: degit 安装（推荐，Linux / macOS / Windows）
npx -y degit HLi9725/multi-agent-flow /tmp/yy-flow-stage && mkdir -p .yy-flow && mv /tmp/yy-flow-stage .yy-flow/skill

# 方式 B: tarball 安装（无 Node 环境时，Linux / macOS）
mkdir -p .yy-flow/skill && curl -L https://github.com/HLi9725/multi-agent-flow/archive/refs/heads/main.tar.gz | tar xz -C .yy-flow/skill --strip-components=1

# 方式 C: Windows PowerShell 安装
git clone https://github.com/HLi9725/multi-agent-flow.git .yy-flow\skill
powershell -ExecutionPolicy Bypass -File .yy-flow\skill\scripts\init_skill.ps1
```

安装后目录布局（数据与技能同根，升级删 `.yy-flow/skill` 重装不伤数据；`docs/` 是项目交付物留项目根）：
```text
<project>/
├── .yy-flow/            # 工具私有根（建议整体加入 .gitignore）
│   ├── skill/           # 技能代码
│   └── user_data/       # 初始化后生成：board/审计/锁
└── docs/                # 项目工程文档骨架（交付物，提交 git）
```

<details>
<summary><b>多项目共享安装与项目接入</b></summary>

共享安装器只更新受管代码正本，不改 `~/.cursor`、`~/.codex`、`~/.gemini`。默认仓库是 `HLi9725/multi-agent-flow`，默认稳定入口是 `main`，并记录最终解析到的提交。功能分支不是默认入口。

```powershell
# Windows 首次安装共享正本（需要能访问 GitHub；脏目录或运行标记会拒绝更新）
powershell -ExecutionPolicy Bypass -File .\scripts\install_global.ps1

# 已有正本更新到 main。不能热更新时会要求先停用占用正本的进程，不会代为结束进程
powershell -ExecutionPolicy Bypass -File .\scripts\install_global.ps1 -Ref main
```

```bash
# Linux / macOS。下面只是命令形式；没有在对应系统上实际安装成功过，不能把脚本语法检查当成安装成功
YY_FLOW_INSTALL_SOURCE=HLi9725/multi-agent-flow bash scripts/install_global.sh main
```

项目接入的唯一入口是 `scripts/setup_project.py`。默认只预览；只有 `--apply` 才写入。配置声明服务名固定为 `yy-flow`，客户端可能添加命名空间前缀。登记默认只有当前操作系统用户对指定项目的 `read`。`--skip-self-check` 只用于故障注入，不是真实客户端连接，也不是 AC-14 通过。2026-10-16 Windows 隔离项目已完成 Codex、Cursor、Antigravity 三客户端真实发现与只读查询；这不表示每个新项目已经连接，也不扩大为其他系统或完整写入链的验证。

```powershell
# 预览。项目内已有 .yy-flow/skill 时可以不传 --skill-root
python scripts/setup_project.py --project-root "D:\work\demo" --skill-root "D:\agent-skills\multi-agent-flow" --clients cursor,codex,antigravity

# 首次接入或更新受管配置
python scripts/setup_project.py --project-root "D:\work\demo" --skill-root "D:\agent-skills\multi-agent-flow" --clients cursor,codex,antigravity --apply

# 只读诊断、恢复未完成写入、移除未改动的受管条目
python scripts/setup_project.py --project-root "D:\work\demo" --diagnose
python scripts/setup_project.py --project-root "D:\work\demo" --recover --apply
python scripts/setup_project.py --project-root "D:\work\demo" --remove --apply
```

- 适用边界：项目级 Cursor `.cursor/mcp.json`、Codex `.codex/config.toml`、Antigravity `.agents/plugins/yy-flow/` 内的 `plugin.json` 与 `mcp_config.json`。当前 Antigravity App 用插件发现 MCP；旧 `.agents/mcp_config.json` 仅迁移已受管且未被用户修改的 `yy-flow` 条目，第三方条目保留。不写用户全局配置，不自动授予写入、流转或验收权限。
- 客户端启用仍由用户确认：Cursor 在 Customize → MCPs 启用项目 `yy-flow`；Antigravity 在 Customizations → Installed 确认项目插件 `yy-flow`，如未发现先重开项目或新建会话。自动生成配置不等于客户端已经连接。`--remove` 只移除自身 MCP 条目；插件清单、角色、第三方服务器及运行数据保留，空插件不再提供本工具。
- Antigravity 项目插件清单应通过原生 `GetAllPlugins` 带当前项目 `workspaceUris` 核对；不带项目的 CLI/Installed 空列表不能单独判定项目插件不存在。本次实际 MCP 服务器名为 `yy-flow_yy-flow`，调用应以客户端真实发现结果为准，不能强行查找无前缀的 `yy-flow`。MCP Tools 页面是权限规则，不是服务器注册入口，不要添加通配 Allow 来解决发现问题。
- 成功时的 STDIO 结果只说明协议自检通过。它不能代替在真实客户端里发现并查询。
- 共享正本若是某个业务项目的 `.yy-flow/skill`，接入会拒绝，避免数据根落到那个项目。

</details>

### 2. 在 Agent 对话中触发初始化

输入指令：**`/yy-flow`** 或 **`/yy-flow start`**（或直接说：“*使用 multi-agent-flow 初始化当前项目*”）。

Agent 将自动执行 7 步标准初始化：
1. 敏感凭据安全扫描（`check_secrets.py`）；
2. 导出 8 大专家子代理至 `.agents/agents/`；
3. 扫描项目技术架构识别语言与框架；
4. 生成宿主专属 `user_data/`（看板、工作流配置与审计日志）；
5. 建立 `docs/` 规范目录骨架并镜像归档历史文档；
6. 同步专家团队技术栈；
7. 唤起 PM 严经理输出项目定位与权限矩阵。

---

## 📋 任务流转示例

| 场景 | 示例 Prompt | 预期行为 |
| :--- | :--- | :--- |
| **L0 即时问答** | “解释一下项目架构” / “查找接口契约” | 分级三问判定为 L0 → 直接作答，免建卡且不调用 CLI |
| **L1 轻量任务** | “更新部署说明文档” / “调整数据库配置” | 走短链（B/C/D/F/G）：【待开始】→【进行中】→【已完成】→ PM【已验收】 |
| **L2 标准任务** | “实现用户登录接口与 JWT 鉴权” | 走全链（A 类）：【待开始】→【进行中】→【审查中】→【测试中】→【已完成】→【已验收】 |
| **自领取任务** | “自领取下一个待开始任务” | 核验并发上限（≤3）→ 状态先推【进行中】落库 → 开始编码 |
| **提交审查** | “提交 T0001 代码审查” | 状态推【审查中】，处理人原子移交 Reviewer 周审查 |
| **阶段开工** | “开启阶段 S1” / `/yy-flow start-stage S1` | 自动核验前序阶段结项与 Git 清洁度，输出拉取特性分支向导 |
| **阶段结项** | “结束当前阶段 S1” / `/yy-flow gate S1` | 自动运行 `check_stage_gate.py` 进行 5 项硬核验，全绿后触发 DevOps 合流打 Tag |
| **PR 合流解阻** | “同步 PR 状态” / `/yy-flow sync-pr` | 自动感知 GitHub PR Merged 状态，秒级解除【已阻塞】推至【已完成】并通知 PM 验收 |

### Production Runner 的准出要求

正式 A 类任务的任务卡必须写明可核对的 `验收标准:`。Runner 串行执行 Builder、Reviewer 与 QA，用候选差异、安全扫描和受控命令证据做门禁，再由 EvidenceGate 重算磁盘证据。成功只停在【已完成】/`PENDING_USER_ACCEPTANCE`，不会替用户验收、合并、Push 或创建 Tag。

命令、预算、宿主重试、暂存提交、QA 路由和 Antigravity 托管边界见 [Production Runner 运行与门禁细则](docs/D04-研发过程/D03-操作手册/Production-Runner运行与门禁细则.md)。

---

## 🚀 本地可视化看板启动

无需安装任何第三方库或 Node 依赖，一行命令启动本地实时可视化看板：

```bash
# Linux / macOS
./kanban/start.sh

# Windows PowerShell
.\kanban\start.ps1

# Windows CMD
.\kanban\start.bat

# 或直接运行 Python 核心脚本（全平台通用）
python scripts/start_kanban_server.py
```
启动后在浏览器打开控制台输出的本地 Web URL（默认 `http://127.0.0.1:32886/`）即可。

---

## 🖥️ 看板界面预览

看板内置四套视图，同一份数据自由切换（以下为本地 Web 服务实时界面截图，截至 2026-08-18）：

**数据表格视图** —— 任务明细列表，支持筛选、排序、搜索、批量删除与 JSON 导入导出：

![数据表格视图](https://fastly.jsdelivr.net/gh/YuanYii/multi-agent-flow@main/kanban/screenshots/table-view.png)

**看板-按状态视图** —— 按任务状态分组，卡片跨列拖拽即触发流转审计：

![看板-按状态视图](https://fastly.jsdelivr.net/gh/YuanYii/multi-agent-flow@main/kanban/screenshots/kanban-status.png)

**看板-按负责人视图** —— 按专家角色查看各自任务负载：

![看板-按负责人视图](https://fastly.jsdelivr.net/gh/YuanYii/multi-agent-flow@main/kanban/screenshots/kanban-assignee.png)

**看板-按阶段工作包视图** —— 按阶段工作包（S1–S6）查看任务分布：

![看板-按阶段工作包视图](https://fastly.jsdelivr.net/gh/YuanYii/multi-agent-flow@main/kanban/screenshots/kanban-stage.png)

---

## 📁 目录架构说明

```text
.yy-flow/skill/              # 技能代码（只读资产）
├── SKILL.md                 # 技能主入口（快捷指令与编排协议）
├── README.md                # 产品说明文档
├── rules/                   # 协作红线与防错规约（AGENTS/IDENTITY/SOUL/TOOLS/USER/HEARTBEAT）
├── agents/                  # 8 大专家角色 YAML 定义
├── kanban/                  # 离线与 Web 可视化看板（HTML/JS/CSS）
├── config/                  # 工作流与架构配置模板
├── references/              # 6 大核心规范（路由/流转/防错/Git/文档/交接）
├── templates/               # 标准化报告与文档模板
├── tests/                   # 1000+ 项自动化测试套件（覆盖 Runner、Evidence、角色导出等模块）
└── scripts/                 # 初始化/流转/门禁/度量/看板服务/PR解阻 CLI 引擎

# 初始化后在目标项目生成：
.yy-flow/user_data/          # 运行态数据（看板数据 board.json / 审计日志 / 并发锁）
docs/                        # D01-项目管理 ~ D06-文档模板 六分类工程文档骨架
```

---

## 📖 参考规约索引

- [技能主入口 SKILL.md](SKILL.md) — 指令契约、初始化 SOP 与动态流转
- [AI 团队协同索引](references/01-AI-Team-Workflow-Index.md) — 8 大角色职责矩阵与流转总表
- [状态流转与打回规范](references/02-State-Flow-Rules.md) — 8 状态定义、A-G 任务类型与三问判定
- [五层防错门控机制](references/03-Anti-Error-Mechanism.md) — 越权拦截与代行授权协议
- [分支与版本发布规范](references/04-Git-Workflow-Spec.md) — 三层分支模型与 SemVer 标签
- [项目文档管理规范](references/05-Document-Management-Spec.md) — 目录骨架与元数据 Frontmatter 标准

---

## License

MIT
