-- 取窗口内执行过的 issue 的工作 PR 和查询时所在 head 的 CI；包含没有可关联 PR 的 issue。
WITH issues AS (
    SELECT DISTINCT i.workspace_id,i.id FROM issue i JOIN agent_task_queue t ON t.issue_id=i.id
    WHERE (%(workspace_id)s::uuid IS NULL OR i.workspace_id=%(workspace_id)s::uuid)
      AND t.started_at>=%(start_at)s::timestamptz
      AND t.started_at<%(end_at)s::timestamptz
), working_prs AS (
    SELECT i.workspace_id,l.issue_id,p.id,p.repo_owner,p.repo_name,p.pr_number,p.state,p.head_sha,p.merged_at,l.close_intent
    FROM issues i JOIN issue_pull_request l ON l.issue_id=i.id AND NOT l.reference_only
    JOIN github_pull_request p ON p.id=l.pull_request_id AND p.workspace_id=i.workspace_id
)
SELECT i.workspace_id,i.id AS issue_id,p.id AS pr_id,p.repo_owner,p.repo_name,p.pr_number,p.state,
       p.head_sha,p.merged_at,p.close_intent,cs.app_count,cs.failed_app_count,cs.pending_app_count
FROM issues i LEFT JOIN working_prs p ON i.id=p.issue_id AND i.workspace_id=p.workspace_id
LEFT JOIN LATERAL (
    SELECT count(*) AS app_count,
           count(*) FILTER (WHERE status='completed' AND conclusion IN
               ('failure','cancelled','timed_out','action_required','startup_failure','stale')) AS failed_app_count,
           count(*) FILTER (WHERE status<>'completed' OR conclusion IS NULL) AS pending_app_count
    FROM (
        SELECT DISTINCT ON (s.app_id) s.status,s.conclusion
        FROM github_pull_request_check_suite s WHERE s.pr_id=p.id AND s.head_sha=p.head_sha AND p.head_sha<>''
        ORDER BY s.app_id,s.updated_at DESC,s.suite_id DESC
    ) latest
) cs ON p.id IS NOT NULL ORDER BY i.workspace_id,i.id,p.repo_owner,p.repo_name,p.pr_number;
