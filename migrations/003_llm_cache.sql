-- Re-extraction creates new change rows, so caching by change_id would never hit.
-- Key on what was actually sent to the model instead: identical text + model + prompt
-- version means the answer is already known, whatever row it is attached to now.
create table if not exists llm_cache (
  k          text primary key,
  data       jsonb not null,
  model      text,
  tokens_in  int,
  tokens_out int,
  cost_usd   numeric(10,6),
  hits       int not null default 0,
  created_at timestamptz not null default now()
);
