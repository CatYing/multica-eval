-- 同一任务中，连续三次相同 shell 调用得到相同故障文本（严格候选）。
-- 时间窗按任务创建时间。覆盖带 issue 或 chat_session 的已结束任务。
-- 序号用于定位证据，不能换算工具耗时。
WITH cohort AS (
    SELECT COALESCE(i.workspace_id, cs.workspace_id) AS workspace_id,
           t.id, t.issue_id, t.chat_session_id, t.agent_id
    FROM agent_task_queue t
    LEFT JOIN issue i ON i.id = t.issue_id
    LEFT JOIN chat_session cs ON cs.id = t.chat_session_id
    WHERE COALESCE(i.workspace_id, cs.workspace_id) IS NOT NULL
      AND (%(workspace_id)s::uuid IS NULL OR COALESCE(i.workspace_id, cs.workspace_id) = %(workspace_id)s::uuid)
      AND t.created_at >= %(start_at)s::timestamptz
      AND t.created_at < %(end_at)s::timestamptz
      AND t.completed_at IS NOT NULL
), observed AS (
    SELECT m.task_id, m.seq, m.type, m.tool, m.input, m.output
    FROM task_message m JOIN cohort c ON c.id = m.task_id
), contiguous_tasks AS (
    SELECT task_id FROM observed GROUP BY task_id
    HAVING min(seq) = 1 AND count(*) = max(seq)
       AND count(*) = count(DISTINCT seq)
), tool_stream AS (
    SELECT m.task_id, m.seq, m.type, m.tool, m.input,
           row_number() OVER w AS pos,
           lead(m.seq) OVER w AS result_seq,
           lead(m.tool) OVER w AS result_tool,
           lead(m.output) OVER w AS result_output
    FROM observed m JOIN contiguous_tasks t USING (task_id)
    WHERE m.type IN ('tool_use', 'tool_result')
    WINDOW w AS (PARTITION BY m.task_id ORDER BY m.seq)
), serial_tasks AS (
    SELECT task_id FROM tool_stream GROUP BY task_id
    HAVING count(*) %% 2 = 0
       AND bool_and(CASE WHEN pos %% 2 = 1
                         THEN type = 'tool_use' AND tool IS NOT NULL
                              AND result_tool IS NOT NULL AND tool = result_tool
                         ELSE type = 'tool_result' END)
), repeated_errors AS (
    SELECT s.task_id, s.seq, s.result_seq, s.tool, s.input,
           btrim(s.result_output) AS observed_output,
           s.pos - 2 * row_number() OVER (
               PARTITION BY s.task_id, s.tool, s.input, btrim(s.result_output)
               ORDER BY s.pos
           ) AS streak
    FROM tool_stream s JOIN serial_tasks t USING (task_id)
    WHERE s.type = 'tool_use'
      AND lower(s.tool) IN ('bash', 'exec_command', 'shell', 'shell_command',
                            'run_shell_command', 'powershell')
      AND COALESCE(NULLIF(btrim(s.input->>'command'), ''),
                   NULLIF(btrim(s.input->>'cmd'), ''),
                   NULLIF(btrim(s.input->>'script'), '')) IS NOT NULL
      AND s.input::text NOT ILIKE '%%[REDACTED%%'
      AND octet_length(s.result_output) < 8192
      AND s.result_output NOT ILIKE '%%[REDACTED%%'
      AND s.result_output ~* '(command not found|executable file not found|no such file or directory|permission denied)'
), findings AS (
    SELECT task_id, tool, md5(input::text) AS input_fp,
           md5(observed_output) AS output_fp,
           CASE WHEN observed_output ~* '(command not found|executable file not found)'
                    THEN 'command_lookup'
                WHEN observed_output ILIKE '%%no such file or directory%%' THEN 'path_lookup'
                ELSE 'access_denied' END AS observed_symptom,
           count(*) AS same_calls,
           array_agg(seq ORDER BY seq) AS call_seqs,
           array_agg(result_seq ORDER BY seq) AS result_seqs
    FROM repeated_errors
    GROUP BY task_id, tool, input, observed_output, streak
    HAVING count(*) >= 3
)
SELECT c.workspace_id, c.issue_id, c.chat_session_id, c.agent_id, f.*,
       f.call_seqs[3] AS review_call_seq
FROM findings f JOIN cohort c ON c.id = f.task_id
ORDER BY f.same_calls DESC, f.task_id, f.call_seqs[1];
