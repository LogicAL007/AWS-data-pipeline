-- The run's row, built by plugins/run_log.py (client-side %(name)s binding).
INSERT INTO {{CLICKHOUSE_DATABASE}}.dag_run_log (
    dag_id, run_id, run_type, state, start_date, end_date, duration_sec, failed_tasks
)
VALUES (
    %(dag_id)s,
    %(run_id)s,
    %(run_type)s,
    %(state)s,
    %(start_date)s,
    %(end_date)s,
    %(duration_sec)s,
    %(failed_tasks)s
);
