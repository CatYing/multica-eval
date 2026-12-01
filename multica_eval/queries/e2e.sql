-- Inner deployment. A recorded exit/error without a registered CLI session,
-- immediately followed by another session for the same US and extension.
-- 30 minutes is a candidate-screening threshold. It does not identify an actor.
-- Read prior sessions so a restart just after start_at retains its predecessor.
WITH sessions AS (
    SELECT s.workspace_id, s.id, s.node_id, s.created_at, s.exited_at,
           s.extension_key, s.extension_version, s.extension_channel,
           s.status, NULLIF(btrim(s.cli_session_id::text), '') AS cli_id,
           NULLIF(btrim(s.error_message), '') IS NOT NULL AS has_error
    FROM e2e_session s
    WHERE (%(workspace_id)s::uuid IS NULL OR s.workspace_id = %(workspace_id)s::uuid)
      AND s.node_id IS NOT NULL
      AND s.created_at < %(end_at)s::timestamptz
      AND s.extension_key IS NOT NULL AND s.extension_version IS NOT NULL
), neighbors AS (
    SELECT s.*,
           lag(id) OVER lane AS previous_session,
           lag(exited_at) OVER lane AS previous_exit,
           lag(cli_id) OVER lane AS previous_cli,
           lag(has_error) OVER lane AS previous_had_error,
           lag(status) OVER lane AS previous_status
    FROM sessions s
    WINDOW lane AS (PARTITION BY workspace_id, node_id, extension_key, extension_version, extension_channel
                    ORDER BY created_at, id)
)
SELECT workspace_id, previous_session, id AS next_session, node_id, extension_key, extension_version,
       extension_channel, previous_status, previous_exit, created_at AS next_start,
       created_at - previous_exit AS gap_after_exit, status AS next_status
FROM neighbors
WHERE created_at >= %(start_at)s::timestamptz
  AND previous_exit IS NOT NULL AND previous_cli IS NULL AND previous_had_error
  AND created_at >= previous_exit AND created_at - previous_exit <= interval '30 minutes'
ORDER BY workspace_id, next_start, next_session;
