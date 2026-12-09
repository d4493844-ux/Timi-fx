-- TIMI Supabase size report and pruning.
-- Run each block in the Supabase SQL editor. Read the report first, prune second.

-- 1. Which tables take the space (database size is capped at 500 MB on Free).
select c.relname                                   as table_name,
       pg_size_pretty(pg_total_relation_size(c.oid)) as total_size,
       pg_total_relation_size(c.oid)               as bytes,
       s.n_live_tup                                as approx_rows
from pg_class c
join pg_namespace n on n.oid = c.relnamespace
left join pg_stat_user_tables s on s.relid = c.oid
where n.nspname = 'public' and c.relkind = 'r'
order by bytes desc;

-- 2. How big each model payload is when sent over the wire (text size, not disk size).
--    Before the cache fix, timi-trader downloaded every row of ml_models on each run.
select 'ml_models' as tbl, symbol, round(octet_length(model_json::text) / 1048576.0, 2) as mb
from ml_models
order by mb desc;

select 'specialist_models' as tbl, symbol, round(octet_length(model_json::text) / 1048576.0, 2) as mb
from specialist_models
order by mb desc;

-- 3. Preview what pruning would remove (signal_log has a created_at column).
select count(*) as signal_log_rows_older_than_14_days
from signal_log
where created_at < now() - interval '14 days';

-- 4. Prune. Uncomment and run once you are happy with the preview.
-- delete from signal_log where created_at < now() - interval '14 days';
--
-- Deleted rows do not shrink the database until the table is rewritten:
-- vacuum full public.signal_log;
--
-- To keep it small automatically, schedule a daily prune (needs the pg_cron extension, already used by timi-retrain):
-- select cron.schedule('prune-signal-log', '17 3 * * *',
--   $$delete from signal_log where created_at < now() - interval '14 days'$$);

-- 5. Other tables worth checking after step 1 (column names not confirmed from code):
--    mt5_signals, training_queue, retrain_log, signal_audit. If one of them is large,
--    prune it the same way on its own timestamp column. Keep trades; it is your history.
