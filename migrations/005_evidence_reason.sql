-- "EVID" with no reason recorded is a black box: for a product whose promise is that nothing
-- unsupported reaches a user, the safety net firing must itself be auditable.
alter table judgments add column if not exists evidence_reason text;
