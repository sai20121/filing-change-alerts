-- phase 2: rank the top changes per comparison so alerts and reports are deterministic
alter table judgments add column if not exists rank smallint;
alter table judgments add column if not exists comparison_id bigint references comparisons(id) on delete cascade;
create index if not exists judgments_cmp_rank on judgments(comparison_id, rank);

-- a judging pass per comparison, so a failure is visible and re-runnable
alter table comparisons add column if not exists judged_at timestamptz;
