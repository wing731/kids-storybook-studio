# AI 儿童绘本动画专家团 — DSH 通用版

> 本目录是 WorkBuddy 专家团 `kids-storybook-studio`（v7.1.1）的 **DeepSeek Harness (DSH) 原生移植版**。
> 五阶段管线、确定性引擎、Gate 契约与熔断铁律**原样保留**；编排原语从 WorkBuddy 映射到 DSH。

## 与 WorkBuddy 版的差异

| 维度 | WorkBuddy 版 | DSH 版（本目录） |
|---|---|---|
| 载体 | `plugin.json` + `agents/*.md`（Team 型） | `SKILL.md` + `references/members/`（skill 目录 bundle） |
| 建团原语 | `TeamCreate` | 本 skill 即团队入口，成员用 `subagent` spawn |
| 成员回传 | `SendMessage` | subagent 最终回答回传，团长 `send_message` 续派 |
| 成员禁直连 | 团长 Gate 中转 | 同（成员间不互相 spawn） |
| 轮次预算 | `maxTurns` frontmatter | DSH subagent 无此字段，由团长调度节奏控制 |
| 工具链 | `studio_toolkit/`（纯 Python） | **原样复用**（跨环境零依赖） |
| 运维 | workbuddy 注册/打包三脚本 | `guard-expert-pack` 自检 + 直接放入 skill 根目录 |

## 目录结构

```
kids-storybook-studio-dsh/
├── SKILL.md                          # 团长入口（调度 + 5 阶段管线 + Gate + 熔断）
├── references/
│   ├── members/                      # 5 位成员卡（完整自包含 subagent prompt）
│   │   ├── story-channel-architect.md   # 1号 林分镜
│   │   ├── visual-style-director.md     # 2号 苏美术
│   │   ├── audio-rhythm-designer.md     # 3号 周声音
│   │   ├── hybrid-animation-engineer.md # 4号 陈动画
│   │   └── mastering-compositor.md      # 5号 郑合成
│   └── contracts/
│       ├── stage_contracts.md        # Stage/Gate 契约 + decision_log 纪律
│       └── series_bible.schema.json  # 项目设定 schema
├── studio_toolkit/                   # 16 个确定性引擎（纯 Python，原样复用）
└── templates/                        # 阶段模板 + 模型模板 + 禁词表 + 节拍骨架
```

## 安装（DSH）

把整个 `kids-storybook-studio-dsh` 目录复制到 DSH 的 skill 根目录（如 `~/.agents/skills/`），并重命名为 `kids-storybook-studio`（目录名与 skill name 一致）：

```powershell
Copy-Item "D:\AI项目\dsh_project\kids-storybook-studio-dsh" "$env:USERPROFILE\.agents\skills\kids-storybook-studio" -Recurse -Force
```

## 使用

1. **自动触发**：直接说「帮我做一个睡前治愈绘本动画：小主角发现星星不见了……」。
2. **手动加载**：`/kids-storybook-studio`。
3. 团长会读 `series_bible.json` → 路由 Mode A/B → 按 Stage 0→5 spawn 成员。

## 验证

```bash
# 编译器自检
python studio_toolkit/prompt_compiler.py --self-test
# 专家包门禁（零 IP 泄漏 + SOP 结构 + 防膨胀）
python studio_toolkit/studio_cli.py guard-expert-pack --pack .
```

## 与 WorkBuddy 版的同步关系

本版工具链（`studio_toolkit/`）与 WorkBuddy 版**同源**，但 BOM 容错等修复需两处同步。当前 DSH 版已含 `utf-8-sig` BOM 容错修复。
