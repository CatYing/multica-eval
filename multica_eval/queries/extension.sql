-- 汇总可定位到来源的执行。导入实例和覆盖发布是两条来源渠道。
-- 旧执行若没有当时的发布摘要，version/digest 返回 NULL，保留当前找得到的来源。
WITH runs AS (
    SELECT i.workspace_id,t.id,t.issue_id,t.squad_id,t.started_at
    FROM agent_task_queue t JOIN issue i ON i.id=t.issue_id
    WHERE (%(workspace_id)s::uuid IS NULL OR i.workspace_id=%(workspace_id)s::uuid)
      AND t.squad_id IS NOT NULL
      AND t.started_at>=%(start_at)s::timestamptz AND t.started_at<%(end_at)s::timestamptz
), mapped AS (
    SELECT t.workspace_id,t.id,t.issue_id,'import' AS channel,r.extension_key AS source_key,
           r.version::text AS observed_version,r.digest,'immutable_release' AS version_evidence
    FROM runs t JOIN platform_extension_instance x ON x.squad_id=t.squad_id AND x.created_at<=t.started_at
    JOIN platform_extension_release r ON r.id=x.release_id AND r.workspace_id=t.workspace_id
    UNION ALL
    SELECT t.workspace_id,t.id,t.issue_id,'publish',p.source_key,
           CASE WHEN p.last_published_at<=t.started_at THEN p.source_version::text END,
           CASE WHEN p.last_published_at<=t.started_at THEN p.digest END,
           CASE WHEN p.last_published_at<=t.started_at THEN 'last_publish_precedes_start'
                ELSE 'historical_version_unknown' END
    FROM runs t JOIN platform_squad_publish p ON p.squad_id=t.squad_id AND p.workspace_id=t.workspace_id
), checked AS (
    SELECT mapped.*, count(*) OVER (PARTITION BY workspace_id,id) AS candidate_mappings FROM mapped
)
SELECT workspace_id,channel,source_key,observed_version,digest,version_evidence,
       count(*) FILTER (WHERE candidate_mappings=1) AS unambiguous_attempts,
       count(DISTINCT issue_id) FILTER (WHERE candidate_mappings=1) AS issues,
       count(DISTINCT id) FILTER (WHERE candidate_mappings>1) AS ambiguous_attempts_in_group
FROM checked GROUP BY workspace_id,channel,source_key,observed_version,digest,version_evidence
ORDER BY workspace_id,unambiguous_attempts DESC,source_key;
