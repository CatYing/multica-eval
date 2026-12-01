-- 基座 v0.4.0，有明确输入归属的直接聊天。每行：一个根输入批次 × 一个用户点名的 skill ID。
-- 以输入根任务创建时间选样；其名下已有重试与工具证据跟踪到本次查询快照。
-- 只查编辑器生成的 [/显示名](slash://skill/ID) 标记；同名不同 ID 分开，同 ID 在同批次反复提及只计一次。
-- 已知输入根不含 legacy/channel。裸 /name、模型自然选用及手工粘贴/引用意图，请另抽样核实。
-- first_tool_* 指该输入链上首个可复核的任意 tool_use；不能用它或 completed 推断 skill 已被调用或验收。
WITH input_roots AS (
    SELECT c.workspace_id, t.id, t.chat_session_id, t.agent_id, t.created_at, t.status
    FROM agent_task_queue AS t
    JOIN chat_session AS c ON c.id = t.chat_session_id
    WHERE (%(workspace_id)s::uuid IS NULL OR c.workspace_id = %(workspace_id)s::uuid)
      AND t.chat_input_task_id = t.id
      AND t.created_at >= %(start_at)s::timestamptz
      AND t.created_at < %(end_at)s::timestamptz
), selections AS (
    SELECT r.id AS input_task_id, (hit.parts)[2] AS requested_skill_id,
           ARRAY_AGG(DISTINCT m.id ORDER BY m.id) AS user_message_ids
    FROM input_roots AS r
    JOIN chat_message AS m ON m.task_id = r.id
                          AND m.chat_session_id = r.chat_session_id AND m.role = 'user'
    CROSS JOIN LATERAL regexp_matches(
        m.content, $pattern$\[/((?:[^\]\\]|\\.)+)\]\(slash://skill/([^)]+)\)$pattern$, 'g'
    ) AS hit(parts)
    GROUP BY r.id, (hit.parts)[2]
), selected_roots AS (
    SELECT DISTINCT s.input_task_id, r.chat_session_id FROM selections s
    JOIN input_roots r ON r.id = s.input_task_id
), attempts AS (
    SELECT t.chat_input_task_id AS input_task_id, t.id, t.attempt, t.created_at
    FROM agent_task_queue AS t
    JOIN selected_roots AS r ON r.input_task_id = t.chat_input_task_id
                            AND r.chat_session_id = t.chat_session_id
), attempts_per_input AS (
    SELECT input_task_id, COUNT(*) AS queued_attempts,
           ARRAY_AGG(id ORDER BY attempt, created_at, id) AS attempt_ids
    FROM attempts
    GROUP BY input_task_id
), first_observed_tool AS (
    SELECT DISTINCT ON (a.input_task_id)
           a.input_task_id, a.id AS task_id, m.seq, m.tool
    FROM attempts AS a
    JOIN task_message AS m ON m.task_id = a.id AND m.type = 'tool_use'
    ORDER BY a.input_task_id, a.attempt, a.created_at, a.id, m.seq, m.id
)
SELECT r.workspace_id, s.requested_skill_id,
       COUNT(*) OVER (PARTITION BY r.workspace_id, s.requested_skill_id) AS explicitly_requested_inputs,
       r.id AS input_task_id, r.chat_session_id, r.agent_id, r.created_at,
       r.status AS first_task_status_now, s.user_message_ids, a.queued_attempts, a.attempt_ids,
       f.task_id AS first_tool_task_id, f.seq AS first_tool_seq, f.tool AS first_tool_name
FROM selections AS s
JOIN input_roots AS r ON r.id = s.input_task_id
JOIN attempts_per_input AS a ON a.input_task_id = s.input_task_id
LEFT JOIN first_observed_tool AS f ON f.input_task_id = s.input_task_id
ORDER BY r.workspace_id, s.requested_skill_id, r.created_at, r.id;
