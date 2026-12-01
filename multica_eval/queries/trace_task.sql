-- 对命中样本按 task_id 复核。原始输出已由服务端按其脱敏逻辑处理；这里只选择动作、工具返回与错误。
SELECT a.workspace_id,t.id,t.issue_id,t.chat_session_id,t.parent_task_id,t.trigger_comment_id,
       t.coalesced_comment_ids,t.delivered_comment_ids,t.agent_id,t.runtime_id,t.status,
       t.failure_reason,t.error,t.created_at,t.dispatched_at,t.started_at,t.completed_at,
       left(t.result->>'output',800) AS completion_output
FROM agent_task_queue t JOIN agent a ON a.id=t.agent_id
WHERE t.id=%(task_id)s::uuid AND (%(workspace_id)s::uuid IS NULL OR a.workspace_id=%(workspace_id)s::uuid);
