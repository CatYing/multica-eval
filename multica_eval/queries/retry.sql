-- 自动故障重试：每行一对有持久父子链接的 attempt。时间窗按子任务创建时刻。
-- 覆盖各类绑定到本工作区 agent 的任务；不依赖 issue 存在。
-- reported token 是已上报的消耗；NULL=无用量行。只对每个 child_id 加总 child 消耗。
-- 链中前一个 child 可成为下一个 parent；父子两侧的 token 不可跨行相加。
WITH retry_edges AS (
    SELECT a.workspace_id, c.id AS child_id, c.parent_task_id AS parent_id,
           c.issue_id, c.chat_session_id, c.squad_id, c.agent_id,
           c.runtime_id, c.attempt AS child_attempt, p.attempt AS parent_attempt,
           p.max_attempts, c.created_at AS child_created_at,
           c.status AS child_status, p.status AS parent_status,
           p.failure_reason AS parent_reason, c.failure_reason AS child_reason,
           c.force_fresh_session, p.started_at AS parent_started_at,
           p.completed_at AS parent_completed_at, c.started_at AS child_started_at,
           c.completed_at AS child_completed_at, p.autopilot_run_id
    FROM agent_task_queue c
    JOIN agent a ON a.id = c.agent_id
    JOIN agent_task_queue p ON p.id = c.parent_task_id AND p.agent_id = c.agent_id
    WHERE (%(workspace_id)s::uuid IS NULL OR a.workspace_id = %(workspace_id)s::uuid)
      AND c.created_at >= %(start_at)s::timestamptz
      AND c.created_at < %(end_at)s::timestamptz
), relevant_tasks AS (
    SELECT child_id AS id FROM retry_edges
    UNION
    SELECT parent_id FROM retry_edges
), usage_by_task AS (
    SELECT u.task_id,
           SUM(u.input_tokens) AS input_tokens,
           SUM(u.output_tokens) AS output_tokens,
           SUM(u.cache_read_tokens) AS cache_read_tokens,
           SUM(u.cache_write_tokens) AS cache_write_tokens
    FROM task_usage u
    JOIN relevant_tasks r ON r.id = u.task_id
    GROUP BY u.task_id
)
SELECT e.workspace_id, e.issue_id, e.chat_session_id, e.squad_id, e.agent_id, e.runtime_id,
       e.parent_id, e.parent_attempt, e.parent_status, e.parent_reason,
       e.child_id, e.child_attempt, e.child_status, e.child_reason,
       e.child_created_at, e.force_fresh_session,
       CASE WHEN e.parent_status = 'failed'
                  AND e.parent_reason IN ('runtime_offline','runtime_recovery',
                                          'timeout','codex_semantic_inactivity')
                  AND e.child_attempt = e.parent_attempt + 1
                  AND e.parent_attempt < e.max_attempts
                  AND e.autopilot_run_id IS NULL
                  AND (e.issue_id IS NOT NULL OR e.chat_session_id IS NOT NULL)
            THEN 'v040_auto_retry_pattern'
            ELSE 'parent_link_review'
       END AS evidence,
       e.parent_completed_at - e.parent_started_at AS parent_run_elapsed,
       e.child_completed_at - e.child_started_at AS child_run_elapsed,
       pu.input_tokens AS parent_input_tokens,
       pu.output_tokens AS parent_output_tokens,
       pu.cache_read_tokens AS parent_cache_read_tokens,
       pu.cache_write_tokens AS parent_cache_write_tokens,
       cu.input_tokens AS child_input_tokens,
       cu.output_tokens AS child_output_tokens,
       cu.cache_read_tokens AS child_cache_read_tokens,
       cu.cache_write_tokens AS child_cache_write_tokens
FROM retry_edges e
LEFT JOIN usage_by_task pu ON pu.task_id = e.parent_id
LEFT JOIN usage_by_task cu ON cu.task_id = e.child_id
ORDER BY e.child_created_at, e.child_id;
