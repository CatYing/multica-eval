SELECT a.workspace_id,m.seq,m.id,m.type,m.tool,m.input,
       left(CASE WHEN m.type='error' THEN m.content ELSE m.output END,800) AS evidence_excerpt
FROM task_message m JOIN agent_task_queue t ON t.id=m.task_id JOIN agent a ON a.id=t.agent_id
WHERE m.task_id=%(task_id)s::uuid AND (%(workspace_id)s::uuid IS NULL OR a.workspace_id=%(workspace_id)s::uuid)
  AND m.type IN ('tool_use','tool_result','error')
ORDER BY m.seq,m.id;
