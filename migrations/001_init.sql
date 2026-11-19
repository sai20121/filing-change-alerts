create extension if not exists vector;

create table companies (
  cik         bigint primary key,
  ticker      text not null,
  name        text not null,
  sector      text,
  industry    text,
  in_universe boolean not null default true,
  updated_at  timestamptz not null default now()
);
create index on companies(ticker);

create table filings (
  id            bigserial primary key,
  cik           bigint not null references companies(cik),
  form          text not null,            -- 10-K, 10-Q, 10-K/A, 10-Q/A
  form_base     text not null,            -- 10-K, 10-Q
  is_amendment  boolean not null default false,
  amends_id     bigint references filings(id),
  amended_items text[],
  accession     text not null unique,
  period_end    date,
  filed_at      timestamptz,
  url           text,
  status        text not null default 'new',
    -- new | fetched | extracted | embedded | compared | judged | alerted | failed
  error         text,
  created_at    timestamptz not null default now()
);
create index on filings(cik, form_base, period_end);
create index on filings(status);

create table sections (
  id         bigserial primary key,
  filing_id  bigint not null references filings(id) on delete cascade,
  name       text not null,   -- business | risk_factors | legal | mda | liquidity | market_risk
  text       text,
  status     text not null,   -- ok | absent | extraction_failed | no_change_ref
  method     text,
  unique(filing_id, name)
);

create table paras (
  id         bigserial primary key,
  section_id bigint not null references sections(id) on delete cascade,
  idx        int not null,
  text       text not null,
  hash       text not null,
  emb        vector(384),
  emb_model  text,
  unique(section_id, idx)
);
create index on paras(hash);

create table comparisons (
  id         bigserial primary key,
  filing_id  bigint not null references filings(id) on delete cascade,
  prev_id    bigint not null references filings(id) on delete cascade,
  kind       text not null,  -- annual | prior_period | yoy_quarter
  alertable  boolean not null,
  status     text not null default 'new',  -- new | aligned | judged | failed
  error      text,
  created_at timestamptz not null default now(),
  unique(filing_id, prev_id, kind)
);

create table changes (
  id            bigserial primary key,
  comparison_id bigint not null references comparisons(id) on delete cascade,
  section       text not null,
  kind          text not null,  -- added | removed | modified
  old_para_id   bigint references paras(id) on delete cascade,
  new_para_id   bigint references paras(id) on delete cascade,
  old_text      text,
  new_text      text,
  diff          text,
  sim           real,
  review        boolean not null default false,
  noise         boolean not null default false,
  unique nulls not distinct (comparison_id, old_para_id, new_para_id)
);
create index on changes(comparison_id);

create table judgments (
  change_id   bigint primary key references changes(id) on delete cascade,
  label       text not null check (label in (
    'new_risk','removed_risk','risk_escalated','risk_softened','new_litigation',
    'litigation_update','guidance_change','going_concern','customer_concentration',
    'supply_chain','regulatory','other')),
  score       smallint not null check (score between 1 and 5),
  why         text not null,
  quote       text not null,
  quote_ok    boolean not null default false,
  evidence_ok boolean,
  model       text,
  tokens_in   int,
  tokens_out  int,
  cost_usd    numeric(10,6),
  created_at  timestamptz not null default now()
);

create table users (
  id         bigserial primary key,
  email      text not null unique,
  plan       text not null default 'free',
  verified   boolean not null default false,
  created_at timestamptz not null default now()
);

create table watch (
  user_id bigint not null references users(id) on delete cascade,
  cik     bigint not null references companies(cik),
  primary key (user_id, cik)
);

create table alerts (
  id          bigserial primary key,
  user_id     bigint not null references users(id) on delete cascade,
  filing_id   bigint not null references filings(id) on delete cascade,
  status      text not null default 'pending',  -- pending | sent | failed | unknown
  idem_key    text not null,
  provider_id text,
  tries       int not null default 0,
  last_try_at timestamptz,
  error       text,
  sent_at     timestamptz,
  unique(user_id, filing_id)
);

create table feedback (
  user_id   bigint not null references users(id) on delete cascade,
  change_id bigint not null references changes(id) on delete cascade,
  vote      text not null check (vote in ('up','down')),
  at        timestamptz not null default now(),
  primary key (user_id, change_id)
);

create table poll_state (
  name  text primary key,
  value text,
  at    timestamptz not null default now()
);
