-- 查一条用户评论是否从当次 claim 的交付回执里缺失，以及稍后是否下发给了同一 agent。
-- 优先核查有非空回执的已完成任务；旧客户端全空回执、未计划但后来新到的评论不在此范围。
WITH missed AS (
    SELECT DISTINCT i.workspace_id, t.id AS task_id, t.agent_id, t.issue_id, t.started_at, t.completed_at,
           c.id AS comment_id
    FROM agent_task_queue t JOIN issue i ON i.id=t.issue_id
    CROSS JOIN LATERAL unnest(array_append(t.coalesced_comment_ids,t.trigger_comment_id)) AS planned(id)
    JOIN comment c ON c.workspace_id=i.workspace_id AND c.id=planned.id AND c.issue_id=i.id AND c.author_type='member'
    WHERE (%(workspace_id)s::uuid IS NULL OR i.workspace_id = %(workspace_id)s::uuid) AND t.status='completed'
      AND t.started_at IS NOT NULL AND cardinality(t.delivered_comment_ids)>0
      AND t.completed_at >= %(start_at)s::timestamptz AND t.completed_at < %(end_at)s::timestamptz
      AND NOT (c.id=ANY(t.delivered_comment_ids))
)
SELECT m.workspace_id,m.issue_id,m.task_id,m.agent_id,m.comment_id,m.completed_at,
       next_delivery.id AS later_task_receipt, next_delivery.started_at AS later_start
FROM missed m LEFT JOIN LATERAL (
    SELECT t.id,t.started_at FROM agent_task_queue t
    WHERE t.issue_id=m.issue_id AND t.agent_id=m.agent_id AND t.id<>m.task_id
      AND t.started_at>=m.completed_at AND t.started_at<%(end_at)s::timestamptz
      AND m.comment_id=ANY(t.delivered_comment_ids)
    ORDER BY t.started_at,t.id LIMIT 1
) next_delivery ON true ORDER BY m.completed_at,m.task_id,m.comment_id;
