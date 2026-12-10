# Poteto Long-Run v3 架构设计与 Verifier 对照手册（中文版）

本文档专门解释 `poteto-longrun` v3 的每一个架构节点、状态文件与确定性 Verifier（校验器），是如何 1 对 1 落地你提出的每一条核心思路的。

> 英文机器契约与注册表见 [ARCHITECTURE.md](./ARCHITECTURE.md)。任何结构性改动都必须同步更新注册表，并通过 `python3 scripts/poteto_runner.py --check-arch` 校验。

---

## 一、全局架构双视图（信任边界图 + 状态机图）

把架构拆成“空间边界”和“时间状态机”两张清爽视图，避免线条交叉，一眼看清谁在信任边界内、谁在信任边界外。

### 视图 1：空间拓扑与信任边界（为什么 Agent 无法作弊）

```mermaid
flowchart LR
    OP["操作者 / 每小时定时触发"] --> A1["[A1] run.sh\n薄引导壳 (36行)"]

    subgraph CONTROL["不可变控制面（仓外 $POTETO_SKILL_HOME）"]
        direction TB
        G0["[G0] ARCHITECTURE.md\n架构契约与双向注册表"]
        A2["[A2] poteto_runner.py\nA2.1 互斥锁与崩溃对账\nA2.2 Round-0 计划校验器\nA2.3 进程组与实时流投影\nA2.4 5类失败分类与看门狗\nA2.5 内置状态归档器"]
        A3["[A3] verify_gate.sh\n独立外部裁判门禁"]
        A4["[A4] init_workspace.sh\n纯数据铺设器"]
    end

    subgraph TARGET["可变目标业务仓库（Agent 可写区域）"]
        direction TB
        E0["[E0] 用完即弃 Worker CLI\nagy / pi / claude / codex"]
        S0["[S0] .poteto/ 持久化状态契约\nSPEC / INVARIANTS / HANDOFF\nTASKS.json / decisions.tsv\ngate.env / immutable.sha256"]
        S1["[S1] .poteto/runs/ (gitignore)\nrunner.lock / control.json\nSTATUS.json / 原始黑匣子日志"]
    end

    A1 -->|"exec 并切断 stdin"| A2
    A2 -.->|"--check-arch 自检"| G0
    A2 -->|"初始化铺设"| A4
    A4 -->|"仅写纯数据模板"| S0
    A2 -->|"独立进程组拉起"| E0
    E0 -->|"NDJSON 实时事件流"| A2
    E0 -->|"原子 Git Commit"| S0
    A2 <-->|"flock 锁 + 原子 JSON"| S1
    A2 -->|"先验锁定哈希再裁决"| A3
    A3 -->|"只读审计与实跑测试"| S0
```

### 视图 2：单轮执行与 5 类失败状态机（为什么随时停开不丢进度、不死循环）

```mermaid
flowchart TD
    S(["启动一轮 / 每小时触发"]) --> L["[A2.1] 获取 flock runner.lock\n并执行崩溃恢复对账"]
    L -->|"尚无 TASKS.json"| R0["[A2.2] Round #0 规划\n+ Plan Validator 硬验收"]
    R0 -->|"计划合格并封存哈希"| PICK["选取下一个无阻塞 pending 任务"]
    L -->|"已有 TASKS.json"| PICK

    PICK -->|"队列已空"| FIN["终态 Milestone Gate 与总结"]
    PICK -->|"选中原子任务"| SUP["[A2.3] 拉起零历史新会话\n实时语义时间线 + STATUS.json"]

    SUP -->|"Ctrl+C / SIGTERM"| F1["OPERATOR_INTERRUPT\n杀进程组 -> 回滚 -> 0惩罚 -> 退出 130"]
    SUP -->|"结构化认证/权限报错"| F2["CONFIG_FATAL\n杀进程组 -> 回滚 -> 秒停退出 3"]
    SUP -->|"SSE 断流 / 轮次超时"| F3["INFRA_TRANSIENT\n回滚 -> 仅计 infra_retries (不扣逻辑次数)"]
    SUP -->|"标为 needs_human"| ESC["先清干净脏文件 -> 提交 BLOCKED.md\n跳过下游依赖 -> 继续独立任务"]
    SUP -->|"正常退出"| GATE["[A3] 外部不可变裁判 (verify_gate.sh)"]

    GATE -->|"退出码 42"| F4["TAMPER_42\n强制硬回滚 -> 立即熔断任务"]
    GATE -->|"退出码 1"| F5["LOGIC_GATE_FAIL\n回滚 -> 注入 last_error_excerpt\n同构报错或超限即熔断"]
    GATE -->|"退出码 0"| OK["[A2.5] 绿灯提交 -> 超阈值自动归档\n周期 Milestone Gate"]

    F3 --> PICK
    F4 --> PICK
    F5 --> PICK
    ESC --> PICK
    OK -->|"按 --every 节拍进入下一轮"| PICK
```

---

## 二、你的 7 条核心思路如何 1 对 1 变成确定性 Verifier

这套系统不靠“求模型自觉遵守提示词”，而是把你的每条思路翻译成了**跑在模型外部、失败即阻断的机器校验器**：

| 你的原始思路 | 落地的架构节点 | 对应的确定性 Verifier 实现 | 违规时的硬结果 |
| --- | --- | --- | --- |
| **1. 每小时/连续跑都不爆上下文，不丢目标** | `[S0]` + `[A2.3]` + `[A2.5]` + `[A3]` | 每次任务独立拉起零历史子进程（退出即物理 GC）；`verify_gate.sh` 用 Python `splitlines()` 硬卡 `HANDOFF.md` 1..100 行、`INVARIANTS.md` <=30 行；`maybe_compact_state()` 定期把 `done` 任务归档进 `TASKS.archive.json` 保留 `completed_ids` | 超行直接 Gate 拒绝回滚，从源头锁死冷启动 $O(1)$ 体积 |
| **2. 一行公开命令免登录随处启动，兼容 `agy` 和 `pi`** | `[A1] run.sh` + `[A2]` | `run.sh` 通过公开 HTTPS 原子克隆到临时目录再 `mv`，并以 `exec python3 -B -u ... </dev/null` 彻底隔离 `curl \| bash` 管道 `stdin`；`poteto_runner.py` 统一驱动 `agy`（默认 `--dangerously-skip-permissions --output-format stream-json`）与 `pi`（`-p --no-session`） | 零登录、不泄漏管道输入、断网半克隆不会卡死下次启动 |
| **3. 过程不能像黑盒一样傻等，要知道正在干嘛** | `[A2.3]` + `[S1] STATUS.json` | 同进程直接消费 `agy --output-format stream-json` 的全部 NDJSON 事件（含 `init`、`tool ACTIVE/DONE`、`agent_response DONE/ERROR`、`error_message`、`result`、`usage`），实时投影工具/耗时/上下文/缓存命中率，并原子覆写 `.poteto/runs/STATUS.json` | 实时看到每步文件读写、命令耗时、报错重试与卡顿预警 |
| **4. 随时 `Ctrl+C` 停止、随时重开保持同一进度** | `[A2.1]` + `[A2.4]` | 独立永不替换的 `runner.lock`（`fcntl.flock` 防每小时重叠）；`control.json` 记录 `in_flight_baseline` 与 `worker_pgid`；`SIGINT` 先 `SIGTERM -> wait -> SIGKILL` 清理整组子进程再 `git reset` 且 **0 惩罚**；崩溃重启时若 `HEAD != baseline` 先跑 `verify_gate.sh`，已过门禁则保留提交 | 绝不把 `Ctrl+C` 误判为失败熔断，也不误删手工未提交代码或已绿灯提交 |
| **5. 防止模型偷偷作弊、改测试、改规则** | `[A3] verify_gate.sh` + `[A4]` | 执行器与裁判全部留在仓外 `$POTETO_SKILL_HOME`，目标仓 `.poteto/` 只放纯数据；`verify_gate.sh` 在 `source .poteto/gate.env` **之前**先验锁定 SHA-256、`.poteto/immutable.sha256` 本身以及基线 `TASKS.json` 的不可变字段（`protected_paths`、`allow_modify_gate`、`acceptance_cmd`、`depends_on`）；扫描 `git diff` 拦截新增 `.skip`/`xit`/`pytest.mark.skip`/`@ts-ignore` | 任何篡改直接退出码 `42`，立即硬回滚并熔断该任务 |
| **6. 避免烂计划和过早耦合把后面全部带偏** | `[A2.2] validate_plan()` | Round #0 结束后过确定性 Plan Validator：验非模板、任务 ID 唯一、DAG 无环、无悬空 `depends_on`、非空字符串 `acceptance_cmd`、`target_files <= 4`、`gate.env` 语法合法且无占位符，并用 Python AST 拦截未落盘本地模块 import（放行标准库与已装包） | 计划不合规自动打回重规划（最多 2 次），失败则清理 `.poteto/` 退出，不污染基线 |
| **7. 所有改动必须在架构图上留痕，并让别人遵守同一规则** | `[G0] ARCHITECTURE.md` + `--check-arch` + `templates/SPEC.md` | `check_architecture_bijection()` 解析 `ARCHITECTURE.md` 中的组件注册表集合 `R`，对比磁盘文件集合 `A`（排除 `.git`/`__pycache__`），校验 `A - R == ∅` 且 `R - A == ∅`；同时把精简 `Architecture Map` 与 `arch_nodes` 内嵌进下游 `templates/SPEC.md` 和 `TASKS.json` | 仓库里多出未登记文件或文档里残留僵尸路径，`--check-arch` 直接返回退出码 `1` 拦截 |

---

## 三、如何把这套规则交给其他人（或下游 Agent）复用

1. **改本仓库（`poteto-longrun` 自身）**：
   - 先改 [ARCHITECTURE.md](./ARCHITECTURE.md) 的图与组件注册表，再改代码；
   - 提交信息带节点 ID（例如 `fix(A2.4): ...`）；
   - 提交前执行校验，必须看到 `[ARCH PASS]`：
     ```bash
     python3 scripts/poteto_runner.py --check-arch
     ```
2. **用本仓库跑下游业务项目**：
   - Round #0 自动在目标项目的 `.poteto/SPEC.md` 写出模块架构表（`[M1]`、`[T1]`...），在 `TASKS.json` 给每个任务标明 `arch_nodes` 与 `target_files`；
   - 后续每轮 Agent 提交时必须在 `.poteto/decisions.tsv` 记录所改动的节点 ID 与实测工件路径，由外环裁判与决策日志共同保真。
