# multica-eval

从 Multica 运行数据定位重复执行、技能供应故障和用户补工，并用独立验收记录比较改动前后的结果。基座为 Multica v0.4.0（45ff98451），内网小队、扩展和桌面 E2E 按项目的改动说明适配。

## 内网运行

需要 Python 3.9+。在仓库根目录可以直接运行。规则列表和四个离线分析命令只用标准库，本地仓库对比还用到 git。

```bash
python -m multica_eval rules
python -m multica_eval e2e-log examples/e2e.jsonl
python -m multica_eval skill-rates examples/skill_reviews.csv
python -m multica_eval compare-trials examples/trials.csv
```

仅 PostgreSQL 扫描需要 psycopg 3。可用内网 PyPI 安装，也可在与内网主机系统、架构和 Python 版本一致的联网机器上下载 wheel，再把 wheelhouse 随仓库带入内网。

```bash
# 在可以访问软件源的同平台机器执行
python -m pip download --only-binary=:all: -d wheelhouse 'psycopg[binary]>=3.1,<4'
# 在内网机器执行
python -m pip install --no-index --find-links wheelhouse 'psycopg[binary]>=3.1,<4'
```

连接可使用已有的 `PGSERVICE` 或 `PGHOST`、`PGPORT`、`PGDATABASE`、`PGUSER`、`.pgpass`，也可通过环境变量 `MULTICA_DATABASE_URL` 指定连接。配置只读连接后，执行一次全量扫描：

```bash
export PGSERVICE=my_multica_readonly
python -m multica_eval scan --out runs/full
```

默认扫描当前数据库账号能看到的所有工作区及全部历史时间，执行表结构盘点和 12 项批量诊断。每次运行使用一个新的输出目录。规则按数据集整体执行，工作区标识保留在每条诊断记录中。同名技能的分母、扩展汇总和 E2E 前后会话配对都在各自工作区内计算。

需要缩小范围或查看具体任务时再加参数：

```bash
python -m multica_eval scan --rules inventory --out runs/schema

python -m multica_eval scan \
  --start '2026-11-01T00:00:00+08:00' --end '2026-12-01T00:00:00+08:00' \
  --rules coverage double delivery skill tools explicit --out runs/first

python -m multica_eval scan --task-id "$TASK" \
  --rules trace --out runs/one-task
```

可选的 `--workspace UUID` 只筛选一个工作区。`--start` 和 `--end` 支持单独使用，窗口含起点、不含终点。所有查询共用一个 PostgreSQL 只读可重复读快照，通过服务端游标流式输出。各规则的时间锚点写在 SQL 内。窗口限定所选事件，PR 或任务状态取快照时的值。盘点清单展示当前 search_path 可解析的表及物理列。上游实际绑定表是 agent_skill，有些内网文档称 agent_skill_bindings，应按部署核对。

## 输出和判读

- 先读 `report.md` 和 `summary.json`，核对扫描范围、规则状态、输出行数和缺表/查询错误。`workspace_scope: "all"` 表示全工作区，`start_at` / `end_at` 为 null 表示该端无限制。每个成功规则有一个同名 JSONL。盘点记录按表输出，其余记录带有 `workspace_id`。不同规则的行数单位不同。
- `explicit` 成功时还生成 `skill_review.csv`。每行是“根输入批次 × 被点名技能”；把表复制到工作目录，核实版本、适用性、执行和验收结果后运行 `skill-rates`。空标签为未知。
- `trace` 会导出指定任务的工具输入、错误及部分输出。结果仅写入本地目录；默认的 runs/ 已加入 .gitignore。仓库中的 examples/ 均为合成样例。
- 命令退出码：0 为完成（允许部分规则因缺表而跳过），2 为参数、依赖、连接或文件等错误，3 为单项查询报错或全部规则跳过；后者仍保留报告。

| 规则 | 关联的核心数据 | 输出及判别 |
|---|---|---|
| inventory / coverage | 物理目录；agent → agent_task_queue，分别聚合 task_message/task_usage | 基数、已启动数、消息/用量覆盖。没有记录的成本保持未知 |
| retry | child.parent_task_id → parent.id | 查自动恢复的前因和各次成本。用户点击 Rerun 及同一 task 内恢复会话需另查日志 |
| tools | task_message 按 task、seq 还原串行工具调用 | 三次相同 shell 输入与相同错误产生候选。复核 cwd、文件、权限和依赖状态。排除可见并发/缺口等有歧义情况 |
| double | 子 issue.origin_id、父评论.source_task_id 指同一 leader task，核对两边 worker 是否实际启动 | 同一人同时收到父评论和子 issue 两路工作。对照验收目标与交付对象再判断双派 |
| delivery | 计划的 trigger/coalesced_comment_ids 与该任务 delivered_comment_ids | 找有回执但漏掉用户评论的那一轮，并核查后续是否下发。回执不能证明模型理解 |
| leader | activity_log.squad_leader_evaluated、触发评论、上下游 task | 同一成员的重复内容触发两次 no_action 的严格候选；核对期间的状态/附件变化 |
| skill | 已派出且未启动的 agent_task_queue.error | 包解析、缓存写入、身份与校验故障。这个分母是任务 attempt |
| explicit | 直接聊天根输入 → chat_message.task_id → slash 技能 ID | 点名机会与复核位置。点名、读取技能、首次任意工具调用和最终验收分别取证 |
| workflow（内网） | issue_workflow_progress.last_task_id 与评论因果边 | 同一 lifecycle 的 A→B→A→B，只取真实自声明的步骤集合。复核第二次派工有没有新产物或失败断言 |
| extension（内网） | 小队实例、release、覆盖发布映射 | 可判版本、歧义与历史版本缺失。覆盖发布不能用当前 digest 倒推历史 |
| e2e（内网） | e2e_session 按工作区、US、扩展版本与渠道 | 无登记 CLI 的错误退出后短期重开。以桌面日志核实鉴权/克隆/安装/回填 |
| pr | issue_pull_request、github_pull_request、check_suite | 工作 PR 和当前 head 的 CI。失败数为零时还要看待完成检查与检查覆盖 |
| trace | 指定任务的状态、交付回执与 task_message | 回到原始任务及工具序号，补证候选，Q13 导出 task 与 events 两个文件 |

## 桌面日志、技能与对照实验

`e2e-log` 针对本地 UTF-8 JSONL。默认识别常见 assistant 消息封装，统计自报阶段名、skill 名和日志覆盖，并给出连续阶段的复核行号。未知格式可通过点路径适配，例如 `--role-path event.role --text-path event.content`。实际 CLI 若使用其它协议，请先检查输出中的未识别记录数量。阶段连续自报不足以证明 Agent 原地循环。

`skill-rates` 的 CSV 字段见 examples/skill_reviews.csv。一个独立子任务×一种 skill 是一个机会，selection_mode 填 natural 或 explicit，布尔列填 true、false 或留空。自然选择需要单独抽样，包含应当选却没选的机会和易误选负例。报告按技能、版本、选择方式分层，显示分母与观测覆盖。

`compare-trials` 读取已完成实验的结果 CSV。让基线与候选运行相同案例、模型、起始状态和验收规则，再录入各轮结果。variant 使用 baseline/candidate，失败与超时也要登记，elapsed_seconds 是到结束或观察截止的墙钟耗时。输出按案例等权的验收差、耗时差、未配对案例与缺失数据范围。程序不自动启动内网 Agent，不会把样例 CSV 的差异当作生产收益。

## 单仓与多仓 Git 对比

```bash
python -m multica_eval git-compare examples/repos.json
```

将 manifest 的 path 改成已存在的本地仓库根目录，路径相对 manifest 所在目录。每个 issue、repo 组合一条记录，base/agent 分别填开工及交接时的完整 commit/tree SHA，target_parent/landed 填对应 PR 实际落地的前后对象。快照应包括交接时应统计的未提交改动。示例填 null，缺少快照时结果为 unknown。

逐文件比较时会报告精确保留、改写、未合入、落地新增及基线漂移；多仓按 issue 汇总。仓外路径、当前 main 和提交者邮箱都不能还原 AI 交付。该命令使用本地 Git 对象，不拉取远端，不会自行采集历史快照。

## 验证

```bash
python -m unittest discover -s tests -v
```

若已安装 psycopg 和测试 PostgreSQL，可设置 MULTICA_TEST_DSN，运行同一条测试命令验证原生 SQL。集成测试使用独立连接中的临时表和合成数据。
