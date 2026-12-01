-- Repeated no_action leader wakes from the same worker run and same message.
-- Deliberately narrow cohort. Multiple replies, retries, mixed decisions and
-- comments modified after dispatch are excluded. Each result is a review pair.
WITH wakes AS (
    SELECT i.workspace_id, t.id AS leader_task_id, t.issue_id, t.squad_id, t.agent_id AS leader_id,
           c.source_task_id AS worker_task_id, c.id AS comment_id, c.parent_id,
           btrim(c.content) AS trigger_text, t.started_at, t.completed_at
    FROM agent_task_queue AS t
    JOIN issue AS i ON i.id = t.issue_id
    JOIN comment AS c ON c.workspace_id = i.workspace_id AND c.id = t.trigger_comment_id AND c.issue_id = i.id
    JOIN agent_task_queue AS w
      ON w.id = c.source_task_id AND w.issue_id = i.id AND w.agent_id = c.author_id
    WHERE (%(workspace_id)s::uuid IS NULL OR i.workspace_id = %(workspace_id)s::uuid)
      AND t.started_at >= %(start_at)s::timestamptz
      AND t.completed_at < %(end_at)s::timestamptz
      AND t.status = 'completed' AND t.is_leader_task AND t.squad_id IS NOT NULL
      AND t.attempt = 1 AND t.parent_task_id IS NULL
      AND NOT w.is_leader_task AND c.author_type = 'agent'
      AND c.updated_at <= t.dispatched_at AND btrim(c.content) <> ''
      AND t.delivered_comment_ids = ARRAY[c.id]
      AND cardinality(t.coalesced_comment_ids) = 0
), confirmed AS (
    SELECT w.*
    FROM wakes AS w
    CROSS JOIN LATERAL (
        SELECT bool_and(COALESCE(a.details->>'outcome' = 'no_action', false)) AS all_no_action
        FROM activity_log AS a
        WHERE a.workspace_id = w.workspace_id AND a.issue_id = w.issue_id
          AND a.actor_type = 'agent' AND a.actor_id = w.leader_id
          AND a.action = 'squad_leader_evaluated'
          AND a.details->>'task_id' = w.leader_task_id::text
          AND a.details->>'squad_id' = w.squad_id::text
          AND a.created_at < %(end_at)s::timestamptz
    ) AS ev
    WHERE ev.all_no_action
), pairs AS (
    SELECT f.*,
           lag(f.leader_task_id) OVER same_trigger AS prior_leader_task,
           lag(f.comment_id) OVER same_trigger AS prior_comment,
           lag(f.started_at) OVER same_trigger AS prior_start,
           lag(f.completed_at) OVER same_trigger AS prior_end
    FROM confirmed AS f
    WINDOW same_trigger AS (
        PARTITION BY f.workspace_id, f.issue_id, f.squad_id, f.leader_id, f.worker_task_id,
                     f.parent_id, f.trigger_text
        ORDER BY f.started_at, f.leader_task_id
    )
)
SELECT workspace_id, issue_id, squad_id, worker_task_id, prior_leader_task, leader_task_id,
       prior_comment, comment_id, prior_start, started_at, completed_at,
       EXTRACT(EPOCH FROM completed_at - started_at) AS later_task_wall_seconds
FROM pairs
WHERE prior_comment <> comment_id
  AND started_at >= prior_end
  AND started_at <= prior_end + interval '15 minutes'
ORDER BY later_task_wall_seconds DESC, issue_id, started_at;
