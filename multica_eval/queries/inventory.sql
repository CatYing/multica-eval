WITH wanted(name) AS (
    VALUES ('agent'),('issue'),('agent_task_queue'),('comment'),('activity_log'),('task_message'),
           ('task_usage'),('chat_session'),('chat_message'),('squad'),('agent_skill'),('agent_skill_bindings'),
           ('skill'),('skill_file'),('issue_workflow_progress'),('workflow_snapshots'),('backfill_jobs'),
           ('platform_extension_release'),('platform_extension_instance'),('platform_squad_publish'),
           ('e2e_session'),('corealm_version_code_repo'),('issue_pull_request'),('github_pull_request'),
           ('github_pull_request_check_suite'),('project_resource')
)
SELECT w.name AS requested_name,to_regclass(w.name) AS resolved_relation,
       (SELECT string_agg(att.attname::text, ', ' ORDER BY att.attnum)
          FROM pg_attribute att WHERE att.attrelid=to_regclass(w.name)
          AND att.attnum>0 AND NOT att.attisdropped) AS physical_columns
FROM wanted w ORDER BY w.name;
