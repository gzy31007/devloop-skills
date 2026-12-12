# loop-build · Swarm 并行编码扩展指南

本指南为 `loop-build` 的按需扩展，在宿主具备 `swarm` 协作工具集、任务包含多个可并行独立模块且用户开启并行开发时加载。

## 一、适用范围与宿主协议

| 维度 | 约定 |
| --- | --- |
| 宿主协议 | 对齐 `swarm`、`post_message`、`read_board`、`swarm_wait` 工具集，兼容 Pi `kahme247/PI-SWARM` 与原生 `/swarm` |
| 开启条件 | 日常人工交互下存在多个可并行独立模块，或 `/loop-review` 打回多个独立模块 P1 且用户显式要求并行 |
| 维持单人主干 | 单模块改动、无人值守自动任务，或当前宿主缺少 `swarm` 工具集时停下说明或退回 `loop-build` 单人主干 |
| 正式独立审查 | `/loop-review` 维持干净新会话，优先使用高阶异构模型独立盲审 |

## 二、纯会话入口与模型校验

并行参数仅通过当前会话口令传入，严禁向 `.loop/config.json` 写入本机私有模型配置。

| 会话参数 | 默认值 | 说明 |
| --- | --- | --- |
| worker 模型 | 无默认（必填） | 由用户在会话口令中显式指定，须精确匹配宿主模型列表 |
| `verifier` 模型 | 用户指定或与强编码模型一致 | 只读验证工位模型，同样须经精确标识校验 |
| 并发上限 | 2~3 名编码 worker + 1 名只读 `verifier` | 按独立模块数收束，避免跨片文件耦合 |
| 直跑开关 | 关闭（默认先出分配表确认） | 口令含「直跑」时跳过分配表确认直接派单 |

派单前 Coordinator 先调用 `swarm{action:"models"}` 核对精确模型标识：

- 若用户开启 swarm 却未指定 worker 模型，Coordinator 须停下并列出可用模型请用户确认。
- 若指定模型在返回列表中无精确匹配，或当前宿主缺少 `models` 查询动作，Coordinator 须停下并说明可用项请用户确认。
- 严禁模糊猜测模型名，严禁省略 `model` 字段静默回退至 Coordinator 自身模型。

## 三、基线准备、现场拆片与分配确认

`loop-plan` 保持不变。Coordinator 读取 `DECISIONS.md`、`FEATURE_MAP.md` 与 `.loop/handoff.md`（兼容规划后清空上下文），现场拆分子任务与互斥文件归属；耦合复杂的老仓可先派 1 名本地只读侦察核对真实导入与调用链。

切出 `feat/<版本>-<主题>` 并记录 `<split_base_sha>`，按接入模式准备 worktree 共享上下文：

| 接入模式 | 派单前基线处理 | worktree 共享与脚本参数 |
| --- | --- | --- |
| 自研（`own`） | 先提交规划文档（`DECISIONS.md`、`FEATURE_MAP.md`、`.loop/handoff.md`）至源分支，再拉 `workspace:"share"` worktree（规划前锁定的 `baseline_sha` 保持严格祖先） | 各 worktree 自动继承提交后的规划文档 |
| 客串（`external`） | 保持 `.loop/` 严格未跟踪，将契约、接口、测试命令及参数内联进各 worker 公开 `brief` | `external` worktree 缺少未跟踪 `.loop/config.json` 与 `.env`，调用 `reap_and_run.py` 传 `--state-root <主工作区>`，`arch_gate.py` 传 `--config <主工作区>/.loop/config.json` |

派单前默认输出极简分配表供用户快速确认；口头带「直跑」跳过停顿。仅在用户明确要求脱手双审时，另开同级强模型做冷上下文只读审片，严禁用弱模型审强模型拆分。

| Worker | 切片目标 | 独占文件 | 冻结接口与端口 | 模型 |
| --- | --- | --- | --- | --- |
| `<worker-1>` | `<独立模块目标>` | `<互斥路径集合>` | `<冻结契约 / 独占端口或 none>` | `<精确模型标识>` |

## 四、隔离开发、端口锁与零 MCP 浏览器 CLI

编码 worker 一律使用 `workspace:"share"`，仅修改各自独占文件并在各自 worktree 内提交，严禁修改公共账本与清单（`DECISIONS.md`、`FEATURE_MAP.md`、`.loop/handoff.md`、`package.json`、`pyproject.toml` 等）。

并发调用 `reap_and_run.py` 须显式声明端口边界：

| 并发验证场景 | `--ports` 参数要求 | 目的 |
| --- | --- | --- |
| 纯单测、静态检查与 CLI 进程 | 必传 `--ports none` | Windows 下按 `cwd` 加锁，避免多 worker 争抢默认端口段 |
| 启动本地服务或浏览器端到端验证 | 必传 `--ports <该worker独占端口>` | 与服务绑定端口一一对应、各 worker 互不重叠；禁止共用默认端口段，禁止对后台服务传 `--ports none` 以防端口漏回收或兄弟进程误杀 |

```bash
python <loop-review-dir>/scripts/reap_and_run.py --cwd . --ports none --timeout 300 -- <单测命令>
python <loop-review-dir>/scripts/reap_and_run.py --cwd . --ports <独占端口> --timeout 300 -- <服务或浏览器验证命令>
```

编码 worker 原生具备 Shell 与技能加载能力，未继承宿主 MCP 或第三方扩展，前端验证统一走零 MCP 的 Shell 浏览器 CLI：

- 优先探测本机轻量 Shell 浏览器 CLI：推荐 `agent-browser` 借 `--executable-path <浏览器可执行文件路径>` 复用系统 Edge 或 Chromium，其次 `@playwright/cli` 或项目内 Playwright 脚本。
- 每个前端 worker 绑定互斥端口与独立会话名（`--session <worker>` 或 `-s=<worker>`）。
- 全部快照与截图一律写至仓库外系统临时目录，严禁写入工作树内以防临时残留或脏树拦截；提交前关闭浏览器会话并清理临时文件与 `.playwright-cli/`。
- 无渲染引擎（如 Lightpanda、jsdom）仅限纯 DOM 与逻辑冒烟；涉及布局、Canvas 或截图核验必用真实浏览器内核；纯视觉审美核验留给带视觉模型（Coordinator 或正式 `/loop-review`）。
- 确无 CLI 替代的纯 MCP 任务留在 Coordinator 处理。

## 五、两阶段只读 `verifier` 与单写者合流收尾

内部 `verifier` 保持只读身份，分两阶段执行客观验证，避免与正式 `/loop-review` 重复做主观架构与风格全审。

### 阶段 A：合流前切片预检（编码 worker 仍在场）

- 编码 worker 在各自 worktree 提交并通过切片级自检后，附新鲜命令与通过退出码汇报结果，严禁无实证空口 `[done]`。
- 只读 `verifier` 对各切片执行客观验证：切片运行测试、`arch_gate.py`、脏输入与属性检查、客观故障注入。
- 发现缺陷时，`verifier` 仅凭具体失败命令与退出码直接打回对应编码 worker；缺陷收敛时持续返工。
- 连续两轮出现相同故障、触及跨切片契约冲突或达到 5 轮上限时，升级交回 Coordinator 介入。

### 阶段 B：单写者合流、工位销毁与合流后整仓验真

阶段 B 严格按以下顺序由 Coordinator 主导推进：

| 顺序 | 环节 | 执行细则 |
| --- | --- | --- |
| 1 | 合流前洁净与越界核验 | 核查每个编码 worker worktree 满足 `git status --porcelain` 为空（未提交改动先补提交，严禁直接销毁丢失代码），按显式范围 `git diff --name-status <split_base_sha>..<worker_head_sha>` 核验无越界修改 |
| 2 | 单写者合流与销毁编码工位 | Coordinator 作为唯一合流方将各切片提交整合至 `feat/<版本>-<主题>`、解决冲突并核实全部修改落库后，执行 `swarm{action:"kill"}` 销毁编码 worker，手动清理全部 `retained_workspace` 目录与临时分支（`git worktree remove` 与 `git branch -D`）并确认 `git worktree list` 干净 |
| 3 | 合流后整仓验真 | 在公共文档尚未写入、编码已合流的整仓工作树上，保留 `verifier` 单线程执行 1~2 轮整仓集成验真（全量测试、真实端口或浏览器主链路、`arch_gate.py --json .`、故障注入与临时残留核查）；集成失败时 `verifier` 附失败命令与退出码回报 Coordinator，单点小修由 Coordinator 就地修完重验，跨多模块大改按需从当前 `HEAD` 新建命名 worker 修复 |
| 4 | 公共写盘、预检与收尾 | 整仓集成全绿后，Coordinator 作为唯一写入方同步 `DECISIONS.md`、`FEATURE_MAP.md`、清单版本号与 `.loop/handoff.md`（写齐集成后新鲜命令、退出码与故障注入摘要），按 `own`/`external` 规则提交并运行 `devloop_ops.py preflight --cwd . --summary --json` 直到全绿（翻修源码须同步复核文档并重跑受影响检查），最后销毁 `verifier`、发 `[done]` 并提示用户新开干净会话执行正式 `/loop-review` |

```bash
git diff --name-status <split_base_sha>..<worker_head_sha>
git worktree list
python <loop-review-dir>/scripts/devloop_ops.py preflight --cwd . --summary --json
```

## 六、并行返工

正式 `/loop-review` 打回多个独立模块 P1 时，Coordinator 可沿用上述流程并行修复各独立 P1，同时维持 `loop-build` 四步返工中 `P1-1..N` 逐项销项；单模块修复维持单人主干。
