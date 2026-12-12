# devloop-skills

跨编码 Agent 通用研发闭环技能套件，适用于 Antigravity、Claude Code、Codex、OpenCode 与 Pi。

## 安装与更新

```bash
npx skills add gzy31007/devloop-skills -g
npx skills add gzy31007/devloop-skills
```

重复执行上述命令可整套同步更新全部技能；Codex CLI 使用 `$loop-*` 前缀触发，其余常见宿主使用 `/loop-*`。

## 技能清单

| 技能 | 职责 |
| --- | --- |
| `agent-docs` | 面向 Coding Agent 的文档与注释写作规范 |
| `grilling` | 跨场景通用决策树深度追问与结构化共识摘要 |
| `hakimi` | 只读侦察仓库现状并给出下一阶段斜杠命令 |
| `loop-init` | 幂等初始化工作区配置、模板与索引块（自研与客串双模式） |
| `loop-plan` | 前置调研、路线对比与文档边界收敛 |
| `loop-build` | 分支编码、缺陷先红后绿、真实结果自测与交接 |
| `loop-review` | 独立盲审、不可覆盖裁决落盘、文档指纹核验与附带门禁脚本 |
| `loop-ship` | 人工抽检摘要、两阶段发版门禁、快进合主干打标或 PR 交接凭据 |
| `loop-retro` | 四路输入工作环境诊断、分级提案受控落地与抗崩溃审查归档 |
| `loop-roadmap` | 主链外可选项目长期路线图讨论、现状对账与受控单文件维护 |
| `loop-ui-audit` | 主链外可选单界面只读 UI 审计与 `DESIGN.md` 受控维护 |
