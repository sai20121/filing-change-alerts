-- Usage was written onto the rank=1 judgment, so a filing that produced no alert recorded no cost.
-- With a score floor that is now the common case for a quiet quarter, which made app.cost
-- under-report exactly the filings we expect to be silent. Usage belongs on the comparison.
alter table comparisons add column if not exists tokens_in  int     not null default 0;
alter table comparisons add column if not exists tokens_out int     not null default 0;
alter table comparisons add column if not exists cost_usd   numeric(10,6) not null default 0;
