-- Inner deployment. Four started, non-retry tasks in the requested window.
-- Return A1 -> B1 -> A2 -> B2 only along explicit primary agent-comment edges.
-- All nodes must carry observed self declarations in the same workflow lifecycle.
-- This sample excludes coalesced-only edges, fallback/backfill and cross-window paths.
-- Overlapping sequences may share tasks. Use distinct b2 when counting candidates.
WITH step_groups AS (
    SELECT i.workspace_id, t.id AS task_id, t.agent_id, t.issue_id, t.squad_id,
           t.trigger_comment_id, t.started_at, p.lifecycle_id, p.workflow_version,
           array_agg(DISTINCT p.step_id ORDER BY p.step_id) AS steps,
           bool_and(p.declaration_type IS NOT DISTINCT FROM 'self'
                    AND p.step_id IS NOT NULL) AS observed,
           count(*) OVER (PARTITION BY i.workspace_id, t.id) AS lifecycle_versions
    FROM agent_task_queue t
    JOIN issue i ON i.id = t.issue_id
    JOIN issue_workflow_progress p ON p.last_task_id = t.id
                                  AND p.issue_id = t.issue_id
                                  AND p.squad_id = t.squad_id
    WHERE (%(workspace_id)s::uuid IS NULL OR i.workspace_id = %(workspace_id)s::uuid)
      AND t.started_at >= %(start_at)s::timestamptz
      AND t.started_at < %(end_at)s::timestamptz
      AND t.parent_task_id IS NULL
      AND p.lifecycle_id IS NOT NULL
    GROUP BY i.workspace_id, t.id, t.agent_id, t.issue_id, t.squad_id, t.trigger_comment_id,
             t.started_at, p.lifecycle_id, p.workflow_version
), task_steps AS (
    SELECT * FROM step_groups WHERE observed AND lifecycle_versions = 1
), edges AS (
    SELECT dst.workspace_id, src.task_id AS src, dst.task_id AS dst, c.id AS comment_id,
           regexp_replace(btrim(c.content), '[[:space:]]+', ' ', 'g') AS request_text,
           c.updated_at > c.created_at AS comment_updated
    FROM task_steps dst
    JOIN comment c ON c.id = dst.trigger_comment_id
                  AND c.issue_id = dst.issue_id
                  AND c.workspace_id = dst.workspace_id
                  AND c.author_type = 'agent'
    JOIN task_steps src ON src.task_id = c.source_task_id
                       AND src.workspace_id = dst.workspace_id
                       AND src.agent_id = c.author_id
                       AND src.issue_id = dst.issue_id
                       AND src.squad_id = dst.squad_id
                       AND src.lifecycle_id = dst.lifecycle_id
                       AND src.workflow_version IS NOT DISTINCT FROM dst.workflow_version
                       AND src.started_at <= dst.started_at
    WHERE src.agent_id <> dst.agent_id
)
SELECT a1.workspace_id, a1.issue_id, a1.squad_id, a1.lifecycle_id, a1.workflow_version,
       a1.task_id AS a1, b1.task_id AS b1, a2.task_id AS a2, b2.task_id AS b2,
       a1.agent_id AS agent_a, b1.agent_id AS agent_b,
       a1.steps AS a_steps, b1.steps AS b_steps,
       ab1.comment_id AS first_dispatch_comment,
       ba.comment_id AS return_comment, ab2.comment_id AS redispatch_comment,
       (ab1.request_text <> '' AND ab1.request_text = ab2.request_text)
           AS same_recorded_dispatch_text,
       (ab1.comment_updated OR ab2.comment_updated) AS dispatch_comment_updated,
       b2.started_at AS redispatch_started_at
FROM edges ab1
JOIN edges ba ON ba.src = ab1.dst AND ba.workspace_id = ab1.workspace_id
JOIN edges ab2 ON ab2.src = ba.dst AND ab2.workspace_id = ba.workspace_id
JOIN task_steps a1 ON a1.task_id = ab1.src AND a1.workspace_id = ab1.workspace_id
JOIN task_steps b1 ON b1.task_id = ab1.dst AND b1.workspace_id = ab1.workspace_id
JOIN task_steps a2 ON a2.task_id = ba.dst AND a2.workspace_id = ba.workspace_id
JOIN task_steps b2 ON b2.task_id = ab2.dst AND b2.workspace_id = ab2.workspace_id
WHERE a1.agent_id = a2.agent_id AND b1.agent_id = b2.agent_id
  AND a1.task_id <> a2.task_id AND b1.task_id <> b2.task_id
  AND a1.steps = a2.steps AND b1.steps = b2.steps
ORDER BY a1.workspace_id, b2.started_at, b2.task_id;
