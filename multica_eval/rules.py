"""PostgreSQL checks for the Multica v0.4.0 baseline and internal extensions."""

from dataclasses import dataclass
from typing import Tuple


@dataclass(frozen=True)
class Rule:
    key: str
    title: str
    filename: str
    required_tables: Tuple[str, ...]
    interpretation: str
    evidence_level: str
    scope: str


RULES = {
    rule.key: rule
    for rule in (
        Rule(
            "inventory", "Q00 表与列盘点", "inventory.sql", (),
            "列出当前 search_path 可解析的表及物理列。先核对内部迁移使用的表名与版本。",
            "coverage", "inventory",
        ),
        Rule(
            "coverage", "Q01 任务及证据覆盖", "coverage.sql",
            ("agent_task_queue", "agent", "task_message", "task_usage"),
            "按任务创建时间统计各来源的执行尝试、终态、消息和用量覆盖。每项计数以任务为单位；序号连续仍可能有未上报的尾部事件。",
            "coverage", "window",
        ),
        Rule(
            "retry", "Q02 有父子链接的重试", "retry.sql",
            ("agent_task_queue", "agent", "task_usage"),
            "每行对应窗口内创建的一次子尝试。按子任务去重累计已上报的成本，结合父任务失败原因区分自动恢复和待复核的重试。",
            "observed", "window",
        ),
        Rule(
            "tools", "Q03 相同输入和故障的连续工具调用", "tools.sql",
            ("agent_task_queue", "issue", "chat_session", "task_message"),
            "筛出串行可配对的连续三次或更多相同 shell 调用与错误文本。用 seq 回查目标路径、权限或依赖是否改变，核实有无有效进展。",
            "candidate", "window",
        ),
        Rule(
            "double", "Q04 同一 leader 的父子任务双派", "double.sql",
            ("issue", "agent_task_queue", "comment"),
            "同一轮 leader 在父 issue 点名一名成员，又创建子 issue，该成员在两处均开始执行。对照两份验收目标与产物，判断工作是否重叠。",
            "candidate", "window",
        ),
        Rule(
            "delivery", "Q05 用户评论的计划与交付差异", "delivery.sql",
            ("agent_task_queue", "issue", "comment"),
            "评论进入计划但未出现于该次非空回执。查看后续是否下发，以及该缺口是否导致用户重复说明；旧客户端的空回执不进入样本。",
            "observed", "window",
        ),
        Rule(
            "leader", "Q06 重复播报后的 leader 唤醒", "leader.sql",
            ("agent_task_queue", "issue", "comment", "activity_log"),
            "同一成员任务重复发送相同正文，两次独立唤醒均记录 no_action。复核相隔期间的状态、附件和风险，再判断能否合并唤醒。",
            "candidate", "window",
        ),
        Rule(
            "skill", "Q07 Agent 启动前的技能包准备故障", "skill.sql",
            ("agent_task_queue", "agent"),
            "固定错误前缀可定位包解析、身份、完整性或缓存环节。计数单位是已派出的任务尝试。具体包与底层故障须以当时的日志和清单核实。",
            "observed", "window",
        ),
        Rule(
            "explicit", "Q08 用户显式点名技能的聊天输入", "explicit.sql",
            ("agent_task_queue", "chat_session", "chat_message", "task_message"),
            "按根输入批次与编辑器标记的 skill ID 归并用户点名。首条任意工具事件用于定位日志；技能是否实际使用及产物是否达标需独立验收。",
            "context", "window",
        ),
        Rule(
            "workflow", "Q09 同一工作流的 A→B→A→B 交接", "workflow.sql",
            ("agent_task_queue", "issue", "issue_workflow_progress", "comment"),
            "四个已启动任务通过主触发评论相连，并在同一生命周期重访相同步骤集合。对照回传证据及两轮验收，检测第二次派工是否仍有必要。",
            "candidate", "window",
        ),
        Rule(
            "extension", "Q10 扩展来源和版本可追溯性", "extension.sql",
            ("agent_task_queue", "issue", "platform_extension_instance",
             "platform_extension_release", "platform_squad_publish"),
            "按可映射的导入实例与发布来源汇总任务，区分可判版本、历史未知和一项任务对应多个映射的情况。仅在版本可靠时比较版本表现。",
            "context", "window",
        ),
        Rule(
            "e2e", "Q11 E2E 出错后短期重开", "e2e.sql", ("e2e_session",),
            "同一用户故事及扩展版本的前次会话出错退出，无登记 CLI ID，随后 30 分钟内重开。需要桌面启动日志确认故障阶段、操作者及是否漏回填。",
            "candidate", "window",
        ),
        Rule(
            "pr", "Q12 工作 PR 和当前 head 的 CI", "pr.sql",
            ("issue", "agent_task_queue", "issue_pull_request", "github_pull_request",
             "github_pull_request_check_suite"),
            "显示运行过的 issue 所关联工作 PR 的当前状态和各 app 最新检查。归因人工返工还需 Agent 交付快照、实际落地补丁及评审记录。",
            "context", "window",
        ),
        Rule(
            "trace_task", "Q13 任务时间与交付回执", "trace_task.sql",
            ("agent_task_queue", "agent"),
            "按工作区和任务 ID 查看当前状态、失败原因、评论回执及有限的完成摘要，供人工复核。",
            "detail", "task",
        ),
        Rule(
            "trace_events", "Q13 工具与错误的事件序列", "trace_events.sql",
            ("task_message", "agent_task_queue", "agent"),
            "返回指定任务的工具输入和截取的结果或错误。用 seq 对照候选记录，基座日志的截断与同名工具并发可能限制配对。",
            "detail", "task",
        ),
    )
}
