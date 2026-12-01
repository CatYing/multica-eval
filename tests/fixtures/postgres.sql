-- Synthetic relations for diagnostic SQL. All tables are local to one connection.
CREATE TEMP TABLE agent (
    id uuid, workspace_id uuid
);
CREATE TEMP TABLE issue (
    id uuid, workspace_id uuid, parent_issue_id uuid, origin_id uuid, creator_id uuid,
    origin_type text, creator_type text, created_at timestamptz
);
CREATE TEMP TABLE agent_task_queue (
    id uuid, agent_id uuid, issue_id uuid, chat_session_id uuid, squad_id uuid,
    trigger_comment_id uuid, parent_task_id uuid, autopilot_run_id uuid, runtime_id uuid,
    chat_input_task_id uuid, attempt integer DEFAULT 1, max_attempts integer DEFAULT 2,
    is_leader_task boolean DEFAULT false, force_fresh_session boolean DEFAULT false,
    coalesced_comment_ids uuid[] DEFAULT '{}', delivered_comment_ids uuid[] DEFAULT '{}',
    created_at timestamptz, dispatched_at timestamptz, started_at timestamptz,
    completed_at timestamptz, status text, failure_reason text, error text, result jsonb
);
CREATE TEMP TABLE comment (
    id uuid, issue_id uuid, workspace_id uuid, source_task_id uuid, author_id uuid,
    parent_id uuid, author_type text, content text, created_at timestamptz, updated_at timestamptz
);
CREATE TEMP TABLE activity_log (
    workspace_id uuid, issue_id uuid, actor_id uuid, actor_type text,
    action text, details jsonb, created_at timestamptz
);
CREATE TEMP TABLE task_message (
    id uuid, task_id uuid, seq integer, type text, tool text, input jsonb, output text, content text
);
CREATE TEMP TABLE task_usage (
    task_id uuid, input_tokens bigint, output_tokens bigint,
    cache_read_tokens bigint, cache_write_tokens bigint
);
CREATE TEMP TABLE chat_session (id uuid, workspace_id uuid);
CREATE TEMP TABLE chat_message (id uuid, task_id uuid, chat_session_id uuid, role text, content text);
CREATE TEMP TABLE issue_workflow_progress (
    issue_id uuid, squad_id uuid, last_task_id uuid, step_id text, declaration_type text,
    lifecycle_id timestamptz, workflow_version text
);
CREATE TEMP TABLE platform_extension_release (
    id uuid, workspace_id uuid, extension_key text, version text, digest text
);
CREATE TEMP TABLE platform_extension_instance (
    squad_id uuid, release_id uuid, created_at timestamptz
);
CREATE TEMP TABLE platform_squad_publish (
    workspace_id uuid, squad_id uuid, source_key text, source_version text,
    last_published_at timestamptz, digest text
);
CREATE TEMP TABLE e2e_session (
    id uuid, workspace_id uuid, node_id text, created_at timestamptz, exited_at timestamptz,
    cli_session_id text, extension_key text, extension_version text, extension_channel text,
    status text, error_message text
);
CREATE TEMP TABLE issue_pull_request (
    issue_id uuid, pull_request_id uuid, reference_only boolean, close_intent boolean
);
CREATE TEMP TABLE github_pull_request (
    id uuid, workspace_id uuid, repo_owner text, repo_name text, pr_number integer,
    state text, head_sha text, merged_at timestamptz
);
CREATE TEMP TABLE github_pull_request_check_suite (
    pr_id uuid, suite_id bigint, app_id bigint, head_sha text, updated_at timestamptz,
    status text, conclusion text
);

-- Named fixture UUIDs are deterministic so test failures point to specific tasks.
INSERT INTO pg_temp.agent VALUES
    (md5('agent-a')::uuid, md5('workspace')::uuid),
    (md5('agent-b')::uuid, md5('workspace')::uuid),
    (md5('unrelated-agent')::uuid, md5('other-workspace')::uuid);
INSERT INTO pg_temp.issue (id, workspace_id) VALUES (md5('issue')::uuid, md5('workspace')::uuid);

-- A → B → A → B, with the comment of each run triggering the next.
INSERT INTO pg_temp.agent_task_queue
    (id, agent_id, issue_id, squad_id, trigger_comment_id, created_at, dispatched_at,
     started_at, completed_at, status, is_leader_task)
SELECT md5('run' || n)::uuid, md5(CASE WHEN n % 2=1 THEN 'agent-a' ELSE 'agent-b' END)::uuid,
       md5('issue')::uuid, md5('squad')::uuid, md5('comment' || n)::uuid,
       stamp, stamp, stamp, stamp + interval '1 minute', 'completed', n % 2=1
FROM generate_series(1,4) AS run(n)
CROSS JOIN LATERAL (SELECT timestamptz '2026-11-01 00:00Z' + n * interval '2 minutes' AS stamp) AS clock;

INSERT INTO pg_temp.comment (id, issue_id, workspace_id, source_task_id, author_id, author_type, content)
SELECT md5('comment' || n)::uuid, md5('issue')::uuid, md5('workspace')::uuid,
       md5('run' || (n-1))::uuid,
       md5(CASE WHEN n % 2=1 THEN 'agent-b' ELSE 'agent-a' END)::uuid,
       'agent', 'Synthetic task update'
FROM generate_series(2,4) AS step(n);

INSERT INTO pg_temp.issue_workflow_progress
SELECT md5('issue')::uuid, md5('squad')::uuid, md5('run' || n)::uuid,
       CASE WHEN n % 2=1 THEN 'review' ELSE 'prepare' END, 'self', '2026-11-01 00:00Z', NULL
FROM generate_series(1,4) AS step(n);

-- Three identical input/output pairs in run1. run2 succeeds at the third call.
INSERT INTO pg_temp.task_message (id, task_id, seq, type, tool, input, output)
SELECT md5('tool-' || n || '-' || seq)::uuid, md5('run' || n)::uuid, seq,
       CASE WHEN seq % 2=1 THEN 'tool_use' ELSE 'tool_result' END, 'Bash',
       CASE WHEN seq % 2=1 THEN '{"command":"read-fixture"}'::jsonb END,
       CASE WHEN seq % 2=0 THEN
         CASE WHEN n=2 AND seq=6 THEN 'success' ELSE 'no such file or directory' END END
FROM generate_series(1,2) AS run(n) CROSS JOIN generate_series(1,6) AS event(seq);

INSERT INTO pg_temp.task_usage VALUES
    (md5('run1')::uuid,12,4,0,0),
    (md5('run1')::uuid,8,2,0,0);

-- An automatic runtime recovery, an independent pre-launch bundle failure,
-- and an otherwise similar attempt belonging to another workspace.
INSERT INTO pg_temp.agent_task_queue
    (id, agent_id, issue_id, parent_task_id, attempt, created_at, dispatched_at,
     started_at, completed_at, status, failure_reason, error)
VALUES
    (md5('parent')::uuid,md5('agent-a')::uuid,md5('issue')::uuid,NULL,1,
     '2026-11-02 00:00Z','2026-11-02 00:00Z','2026-11-02 00:00Z','2026-11-02 00:01Z',
     'failed','runtime_recovery','Synthetic recovery'),
    (md5('retry')::uuid,md5('agent-a')::uuid,md5('issue')::uuid,md5('parent')::uuid,2,
     '2026-11-02 00:02Z','2026-11-02 00:02Z','2026-11-02 00:02Z','2026-11-02 00:03Z',
     'completed',NULL,NULL),
    (md5('bundle')::uuid,md5('agent-a')::uuid,md5('issue')::uuid,NULL,1,
     '2026-11-02 00:04Z','2026-11-02 00:04Z',NULL,'2026-11-02 00:05Z',
     'failed','agent_error','resolve skill bundles: store skill bundle cache: fixture'),
    (md5('unrelated')::uuid,md5('unrelated-agent')::uuid,NULL,NULL,1,
     '2026-11-02 00:02Z',NULL,NULL,NULL,'queued',NULL,NULL);

INSERT INTO pg_temp.chat_session VALUES (md5('chat')::uuid,md5('workspace')::uuid);
INSERT INTO pg_temp.agent_task_queue
    (id, agent_id, chat_session_id, chat_input_task_id, created_at, status)
VALUES (md5('input-root')::uuid,md5('agent-a')::uuid,md5('chat')::uuid,
        md5('input-root')::uuid,'2026-11-03 00:00Z','queued');
INSERT INTO pg_temp.chat_message VALUES
    (md5('user-msg')::uuid,md5('input-root')::uuid,md5('chat')::uuid,'user',
     '[/fixture](slash://skill/fixture-id) [/again](slash://skill/fixture-id)');

-- The newest publish postdates every squad run, so its version must remain unknown.
INSERT INTO pg_temp.platform_squad_publish VALUES
    (md5('workspace')::uuid,md5('squad')::uuid,'example','v2','2026-12-03 00:00Z','fixture-digest');

-- One genuine E2E restart candidate followed by a restart after a successful CLI run.
INSERT INTO pg_temp.e2e_session VALUES
    (md5('session1')::uuid,md5('workspace')::uuid,'story','2026-11-04 00:00Z','2026-11-04 00:01Z',
     NULL,'example','v1','stable','failed','clone failed'),
    (md5('session2')::uuid,md5('workspace')::uuid,'story','2026-11-04 00:02Z','2026-11-04 00:03Z',
     'fixture-cli','example','v1','stable','completed',NULL),
    (md5('session3')::uuid,md5('workspace')::uuid,'story','2026-11-04 00:04Z',NULL,
     NULL,'example','v1','stable','starting',NULL);

INSERT INTO pg_temp.github_pull_request VALUES
    (md5('pr')::uuid,md5('workspace')::uuid,'example','fixture',1,'open','new-head',NULL);
INSERT INTO pg_temp.issue_pull_request VALUES (md5('issue')::uuid,md5('pr')::uuid,false,true);
INSERT INTO pg_temp.github_pull_request_check_suite VALUES
    (md5('pr')::uuid,1,1,'old-head','2026-11-03 09:00Z','completed','failure'),
    (md5('pr')::uuid,2,1,'new-head','2026-11-03 10:00Z','in_progress',NULL);

-- Beyond the scoped sample: one historical task plus a second tenant with a
-- shared extension key, explicit skill ID and interleaved E2E story lane.
INSERT INTO pg_temp.issue (id, workspace_id) VALUES (md5('other-issue')::uuid,md5('other-workspace')::uuid);

INSERT INTO pg_temp.agent_task_queue
    (id, agent_id, issue_id, squad_id, created_at, dispatched_at, started_at, completed_at, status)
VALUES
    (md5('archived-task')::uuid,md5('agent-a')::uuid,md5('issue')::uuid,NULL,
     '1969-11-01 00:00Z','1969-11-01 00:00Z','1969-11-01 00:01Z','1969-11-01 00:03Z','completed'),
    (md5('other-squad-task')::uuid,md5('unrelated-agent')::uuid,md5('other-issue')::uuid,md5('other-squad')::uuid,
     '2018-11-01 00:00Z','2018-11-01 00:00Z','2018-11-01 00:01Z','2018-11-01 00:03Z','completed');

INSERT INTO pg_temp.agent_task_queue
    (id, agent_id, issue_id, created_at, dispatched_at, completed_at, status, failure_reason, error)
SELECT md5('other-bundle-' || n)::uuid, md5('unrelated-agent')::uuid, md5('other-issue')::uuid,
       stamp, stamp, stamp + interval '1 minute', 'failed', 'agent_error',
       'resolve skill bundles: store skill bundle cache: fixture'
FROM generate_series(1,2) AS n
CROSS JOIN LATERAL (SELECT timestamptz '2018-11-01 00:00Z' + n * interval '2 hours' AS stamp) AS clock;

INSERT INTO pg_temp.platform_squad_publish VALUES
    (md5('other-workspace')::uuid,md5('other-squad')::uuid,'example','v2','2026-12-03 00:00Z','other-digest');

INSERT INTO pg_temp.chat_session VALUES (md5('other-chat')::uuid,md5('other-workspace')::uuid);
INSERT INTO pg_temp.agent_task_queue
    (id, agent_id, chat_session_id, chat_input_task_id, created_at, status)
SELECT md5('other-input-' || n)::uuid, md5('unrelated-agent')::uuid,md5('other-chat')::uuid,
       md5('other-input-' || n)::uuid, timestamptz '2018-11-01 00:00Z' + n * interval '1 day', 'queued'
FROM generate_series(1,2) AS n;

INSERT INTO pg_temp.chat_message
SELECT md5('other-msg-' || n)::uuid, md5('other-input-' || n)::uuid, md5('other-chat')::uuid,
       'user', '[/fixture](slash://skill/fixture-id)'
FROM generate_series(1,2) AS n;

INSERT INTO pg_temp.e2e_session VALUES
    (md5('other-session1')::uuid,md5('other-workspace')::uuid,'story','2026-11-04 00:01:20Z','2026-11-04 00:01:50Z',
     NULL,'example','v1','stable','failed','clone failed'),
    (md5('other-session2')::uuid,md5('other-workspace')::uuid,'story','2026-11-04 00:03:20Z','2026-11-04 00:03:40Z',
     'other-cli','example','v1','stable','completed',NULL);
