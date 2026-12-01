-- Same leader run creates a child issue and explicitly mentions the same worker
-- on its parent. The child assignment is inferred from its first, immediate,
-- commentless task. The task goal must still be reviewed on both issues.
WITH created_children AS (
    SELECT child.workspace_id, child.id AS child_issue, child.parent_issue_id AS parent_issue,
           child.created_at AS child_created_at, lead.id AS leader_task,
           lead.agent_id AS leader_agent, lead.squad_id
    FROM issue AS child
    JOIN issue AS parent ON parent.id = child.parent_issue_id
                        AND parent.workspace_id = child.workspace_id
    JOIN agent_task_queue AS lead ON lead.id = child.origin_id
                                 AND lead.issue_id = parent.id
                                 AND lead.agent_id = child.creator_id
                                 AND lead.is_leader_task
    WHERE (%(workspace_id)s::uuid IS NULL OR child.workspace_id = %(workspace_id)s::uuid)
      AND child.created_at >= %(start_at)s::timestamptz
      AND child.created_at < %(end_at)s::timestamptz
      AND child.origin_type = 'agent_create' AND child.creator_type = 'agent'
), first_child_task AS (
    SELECT c.*, t.id AS child_task, t.agent_id AS worker_agent,
           t.created_at AS child_task_created, t.started_at AS child_start,
           t.completed_at AS child_end
    FROM created_children AS c
    CROSS JOIN LATERAL (
        SELECT q.* FROM agent_task_queue AS q
        WHERE q.issue_id = c.child_issue
        ORDER BY q.created_at, q.id
        LIMIT 1
    ) AS t
    WHERE NOT t.is_leader_task AND t.parent_task_id IS NULL AND t.attempt = 1
      AND t.trigger_comment_id IS NULL AND cardinality(t.coalesced_comment_ids) = 0
      AND t.created_at BETWEEN c.child_created_at AND c.child_created_at + interval '1 minute'
      AND t.started_at < %(end_at)s::timestamptz
)
SELECT f.workspace_id, f.parent_issue, f.child_issue, f.squad_id, f.leader_task, f.worker_agent,
       c.id AS mention_comment, mt.id AS parent_mention_task, f.child_task,
       mt.started_at AS parent_work_start, f.child_start,
       CASE WHEN mt.completed_at < %(end_at)s::timestamptz
                 AND f.child_end < %(end_at)s::timestamptz
            THEN greatest(0, extract(epoch FROM
                   least(mt.completed_at, f.child_end) - greatest(mt.started_at, f.child_start)))
       END AS observed_overlap_s
FROM first_child_task AS f
JOIN comment AS c ON c.workspace_id = f.workspace_id AND c.issue_id = f.parent_issue AND c.source_task_id = f.leader_task
                 AND c.author_type = 'agent' AND c.author_id = f.leader_agent
JOIN agent_task_queue AS mt ON mt.issue_id = f.parent_issue AND mt.agent_id = f.worker_agent
                           AND mt.trigger_comment_id = c.id
WHERE NOT mt.is_leader_task AND mt.parent_task_id IS NULL AND mt.attempt = 1
  AND mt.started_at < %(end_at)s::timestamptz AND c.updated_at <= mt.dispatched_at
  AND mt.delivered_comment_ids = ARRAY[c.id] AND cardinality(mt.coalesced_comment_ids) = 0
  AND c.content ~* ('\[[^\n]+\]\(mention://agent/' || f.worker_agent::text || '\)')
ORDER BY observed_overlap_s DESC NULLS LAST, f.child_created_at, mt.id;
