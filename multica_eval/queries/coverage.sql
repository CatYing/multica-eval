-- 每工作区按 task 的创建时间统计，保留没有 issue 的执行。消息和用量先按 task 聚合。
WITH cohort AS (
    SELECT a.workspace_id, t.id, t.started_at, t.status, t.parent_task_id,
           CASE WHEN t.squad_id IS NOT NULL THEN 'squad_marked'
                WHEN t.chat_session_id IS NOT NULL THEN 'chat'
                WHEN t.issue_id IS NOT NULL THEN 'other_issue'
                ELSE 'other_source' END AS source
    FROM agent_task_queue t JOIN agent a ON a.id = t.agent_id
    WHERE (%(workspace_id)s::uuid IS NULL OR a.workspace_id = %(workspace_id)s::uuid)
      AND t.created_at >= %(start_at)s::timestamptz AND t.created_at < %(end_at)s::timestamptz
), messages AS (
    SELECT m.task_id, count(*) AS n,
           count(*) FILTER (WHERE m.type='tool_use') AS calls,
           count(*) FILTER (WHERE m.type='tool_result') AS results,
           min(m.seq) = 1 AND count(*) = count(DISTINCT m.seq) AND count(*) = max(m.seq) AS seq_contiguous
    FROM task_message m JOIN cohort c ON c.id=m.task_id GROUP BY m.task_id
), metered AS (
    SELECT DISTINCT u.task_id FROM task_usage u JOIN cohort c ON c.id=u.task_id
)
SELECT c.workspace_id, c.source, count(*) AS attempts, count(c.started_at) AS started,
       count(*) FILTER (WHERE c.status='completed') AS platform_completed,
       count(*) FILTER (WHERE c.status='failed') AS failed,
       count(*) FILTER (WHERE c.status='cancelled') AS cancelled,
       count(c.parent_task_id) AS linked_retries, count(m.task_id) AS with_messages,
       count(*) FILTER (WHERE m.calls>0 AND m.results>0) AS with_both_tool_event_types,
       count(*) FILTER (WHERE NOT m.seq_contiguous) AS with_visible_sequence_anomaly,
       count(u.task_id) AS with_reported_usage
FROM cohort c LEFT JOIN messages m ON m.task_id=c.id LEFT JOIN metered u ON u.task_id=c.id
GROUP BY c.workspace_id, c.source ORDER BY c.workspace_id, c.source;
