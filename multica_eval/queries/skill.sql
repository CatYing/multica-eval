-- 已派出的任务 attempt 中，哪些在启动 Agent 之前就因技能包供应链失败？
-- 基座 v0.4.0。按任务创建时间半开区间选样，含 issue 和 chat。
-- dispatched_attempts_in_cohort 只用于总体暴露规模；并非技能调用成功率分母。
-- 不连接今天的 agent_skill，不用 HTTP 请求数推断调用，也不输出可能含内部路径的原始错误。
WITH dispatched AS (
    SELECT a.workspace_id, t.id, t.issue_id, t.chat_session_id, t.agent_id, t.runtime_id,
           t.attempt, t.parent_task_id, t.created_at, t.started_at,
           t.status, t.failure_reason, t.error
    FROM agent_task_queue AS t
    JOIN agent AS a ON a.id = t.agent_id
    WHERE (%(workspace_id)s::uuid IS NULL OR a.workspace_id = %(workspace_id)s::uuid)
      AND t.created_at >= %(start_at)s::timestamptz
      AND t.created_at < %(end_at)s::timestamptz
      AND t.dispatched_at IS NOT NULL
), classified AS (
    SELECT d.*,
           COUNT(*) OVER (PARTITION BY d.workspace_id) AS dispatched_attempts_in_cohort,
           CASE
               WHEN d.error LIKE 'resolve skill bundles: store skill bundle cache:%%' THEN 'bundle_cache_store'
               WHEN d.error LIKE 'resolve skill bundles: resolve skill bundle returned wrong skill:%%' THEN 'bundle_identity_mismatch'
               WHEN d.error LIKE 'resolve skill bundles: resolve skill bundle returned invalid bundle:%%' THEN 'bundle_integrity'
               WHEN d.error LIKE 'skill bundle missing after resolve:%%' THEN 'bundle_missing_after_resolve'
               WHEN d.error LIKE 'resolve skill bundles:%%' THEN 'bundle_resolution_other'
           END AS observed_stage
    FROM dispatched AS d
)
SELECT workspace_id, id AS task_id, issue_id, chat_session_id, agent_id, runtime_id,
       attempt, parent_task_id, created_at, failure_reason, observed_stage,
       COUNT(*) OVER (PARTITION BY workspace_id, observed_stage) AS matched_attempts_in_stage,
       dispatched_attempts_in_cohort
FROM classified
WHERE status = 'failed' AND started_at IS NULL AND observed_stage IS NOT NULL
ORDER BY created_at, task_id;
