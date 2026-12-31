-- The whole database, safe to run more than once. Applied on first use (see db.py).

create table if not exists users (
  id serial primary key,
  name text not null,
  title text not null,
  email text not null unique,
  role text not null check (role in ('assistant','underwriter','authority','super')),
  tiv_limit numeric,                       -- total insured value the person may decide; null = no limit
  active boolean not null default true,
  created_at timestamptz not null default now()
);

alter table users add column if not exists password_hash text;               -- scrypt, never the password itself
alter table users add column if not exists demo boolean not null default false; -- a shared login published in the README

create table if not exists login_failures (who text not null, at timestamptz not null default now());
create index if not exists lf_who on login_failures(who, at);

create table if not exists sessions (
  token_hash text primary key,
  user_id int not null references users(id),
  expires_at timestamptz not null,
  flash text not null default ''
);

create table if not exists settings (key text primary key, value jsonb not null, updated_at timestamptz not null default now());

create table if not exists brokers (
  id serial primary key, name text not null, domain text not null unique
);

create table if not exists guide_versions (
  version int primary key,
  published_at timestamptz not null default now(),
  published_by int references users(id),
  note text not null,
  rules jsonb not null,
  clauses jsonb not null
);

create table if not exists emails (
  id serial primary key,
  provider_id text not null unique,
  source text not null check (source in ('email','upload','sample')),
  sample_key text,
  from_name text not null default '',
  from_addr text not null,
  to_addr text not null default '',
  reply_to text not null default '',
  subject text not null default '',
  body text not null default '',
  html text not null default '',
  message_id text not null default '',
  auth jsonb not null default '{}',
  received_at timestamptz not null default now(),
  verdict text not null default 'pending' check (verdict in ('pending','clear','held','released','rejected')),
  critical boolean not null default false,
  score int,
  signals jsonb not null default '[]',
  opinion jsonb,
  checked_at timestamptz,
  lease_until timestamptz,
  attempts int not null default 0,
  reviewed_by int references users(id),
  reviewed_reason text,
  reviewed_at timestamptz,
  submission_id int
);

-- One history for each business, matched by its federal tax ID.
create table if not exists businesses (
  id serial primary key,
  tax_id text not null unique check (tax_id ~ '^\d{9}$'),   -- what a business is matched by
  name text not null,
  created_at timestamptz not null default now()
);

create table if not exists submissions (
  id serial primary key,
  ref text not null unique,
  email_id int not null references emails(id),
  insured text not null default 'Reading…',
  broker_name text not null default '',
  broker_email text not null default '',
  state text,
  status text not null default 'preparing'
    check (status in ('preparing','assistant','waiting_broker','underwriter','referred','quoted','declined')),
  stage text not null default 'read' check (stage in ('read','analyse','review','done','failed')),
  round int not null default 1,
  lease_until timestamptz,
  attempts int not null default 0,
  last_error text,
  tiv numeric,
  need_by date,
  guide_version int references guide_versions(version),
  owner_id int references users(id),
  received_at timestamptz not null default now(),
  first_response_at timestamptz,
  prepared_at timestamptz,
  policy_sync jsonb,
  business_id int references businesses(id),
  business_link text check (business_link in ('tax_id','person')),
  sample_key text
);

alter table submissions add column if not exists effective date;         -- when the cover should start
alter table submissions add column if not exists closed_reason text;     -- set when another broker's submission was chosen
alter table submissions drop constraint if exists submissions_status_check;
alter table submissions add constraint submissions_status_check
  check (status in ('preparing','assistant','waiting_broker','underwriter','referred','quoted','declined','closed'));

create table if not exists documents (
  id serial primary key,
  email_id int not null references emails(id),
  submission_id int references submissions(id),
  filename text not null,
  mime text not null,
  size int not null,
  sha256 text not null,
  content bytea not null,
  kind text,
  readable text not null default 'text' check (readable in ('text','image','none')),
  flags jsonb not null default '[]',
  created_at timestamptz not null default now()
);

create table if not exists document_pages (
  document_id int not null references documents(id),
  page int not null,
  label text not null,
  text text not null,
  cells jsonb,
  primary key (document_id, page)
);

create table if not exists agent_runs (
  id serial primary key,
  submission_id int references submissions(id),
  email_id int references emails(id),
  round int,
  agent text not null,
  model text,
  prompt_version text not null,
  prompt text not null,
  steps jsonb not null default '[]',
  output jsonb,
  tokens_in int, tokens_out int,
  status text not null default 'running' check (status in ('running','ok','failed')),
  error text,
  started_at timestamptz not null default now(),
  finished_at timestamptz
);

create table if not exists extracted_values (
  id serial primary key,
  submission_id int not null references submissions(id),
  round int not null,
  field text not null,
  value text,
  document_id int references documents(id),
  page int,
  quote text,
  check_result text not null default 'missing' check (check_result in ('verified','unverified','image','missing','person')),
  current boolean not null default true,
  set_by int references users(id),
  note text,
  created_at timestamptz not null default now()
);
create index if not exists ev_sub on extracted_values(submission_id) where current;

create table if not exists locations (
  id serial primary key,
  submission_id int not null references submissions(id),
  round int not null,
  n int not null, address text, state text, construction text, year_built int, occupancy text,
  sprinklered boolean, building_value numeric, contents_value numeric, other_value numeric,
  document_id int references documents(id), page int, quote text, check_result text not null
);

create table if not exists claims (
  id serial primary key,
  submission_id int not null references submissions(id),
  round int not null,
  loss_date text, line text, description text, paid numeric, reserved numeric, status text,
  document_id int references documents(id), page int, quote text, check_result text not null
);

create table if not exists findings (
  id serial primary key,
  submission_id int not null references submissions(id),
  round int not null,
  source text not null check (source in ('rule','analyst','reviewer','security')),
  severity text not null check (severity in ('stop','check','note')),
  kind text not null,
  title text not null,
  detail text not null,
  clause text,
  evidence jsonb not null default '[]',
  resolved_by int references users(id),
  resolution text,
  resolved_at timestamptz,
  created_at timestamptz not null default now()
);

create table if not exists recommendations (
  id serial primary key,
  submission_id int not null references submissions(id),
  round int not null,
  outcome text not null check (outcome in ('quote','decline','refer','ask_broker')),
  summary text not null,
  reasons_for jsonb not null,
  reasons_against jsonb not null,
  revised boolean not null default false,
  review_note text,
  guide_version int not null references guide_versions(version),
  analysis jsonb,
  created_at timestamptz not null default now()
);

create table if not exists broker_requests (
  id serial primary key,
  submission_id int not null references submissions(id),
  round int not null,
  draft_subject text not null, draft_body text not null,
  final_subject text, final_body text,
  status text not null default 'draft' check (status in ('draft','sent','replied','dropped')),
  approved_by int references users(id),
  sent_at timestamptz,
  delivery jsonb,
  created_at timestamptz not null default now()
);

create table if not exists decisions (
  id serial primary key,
  submission_id int not null references submissions(id),
  user_id int not null references users(id),
  role text not null,
  outcome text not null check (outcome in ('quote','decline','refer','return')),
  reason text not null check (length(trim(reason)) >= 15),
  limit_at_time numeric,
  tiv_at_time numeric,
  guide_version int references guide_versions(version),
  recommendation_id int references recommendations(id),
  agreed boolean,
  snapshot jsonb not null,
  created_at timestamptz not null default now()
);

create table if not exists audit_events (
  id bigserial primary key,
  at timestamptz not null default now(),
  actor_type text not null check (actor_type in ('person','agent','system')),
  actor text not null,
  user_id int references users(id),
  submission_id int references submissions(id),
  email_id int references emails(id),
  action text not null,
  detail jsonb not null default '{}'
);
create index if not exists ae_sub on audit_events(submission_id);

-- The rules below hold even if the application has a bug. --------------------

create or replace function refuse_change() returns trigger language plpgsql as $$
begin
  if current_setting('app.demo_reset', true) = 'on' then return coalesce(new, old); end if;
  raise exception '% is append-only', tg_table_name;
end $$;

create or replace trigger audit_append_only before update or delete on audit_events for each row execute function refuse_change();
create or replace trigger decisions_append_only before update or delete on decisions for each row execute function refuse_change();
create or replace trigger guides_append_only before update or delete on guide_versions for each row execute function refuse_change();

create or replace function check_decision() returns trigger language plpgsql as $$
declare u users; s submissions;
begin
  select * into u from users where id = new.user_id;
  select * into s from submissions where id = new.submission_id;
  if not u.active or u.role not in ('underwriter','authority') then
    raise exception 'Only an underwriter or higher authority can decide a submission';
  end if;
  new.role := u.role; new.limit_at_time := u.tiv_limit; new.tiv_at_time := s.tiv;
  if u.role = 'underwriter' then
    if s.status <> 'underwriter' then raise exception 'This submission is not with an underwriter'; end if;
    if new.outcome in ('quote','decline') and u.tiv_limit is not null and (s.tiv is null or s.tiv > u.tiv_limit) then
      raise exception 'Above this underwriter''s authority limit: refer it instead';
    end if;
  else
    if s.status <> 'referred' then raise exception 'Higher authority can only decide referred submissions'; end if;
    if new.outcome = 'refer' then raise exception 'A referred submission cannot be referred again'; end if;
    if exists (select 1 from decisions d where d.submission_id = s.id and d.outcome = 'refer' and d.user_id = u.id
               and d.id = (select max(id) from decisions where submission_id = s.id and outcome = 'refer')) then
      raise exception 'The person who referred a submission cannot also decide it';
    end if;
  end if;
  return new;
end $$;
create or replace trigger decisions_check before insert on decisions for each row execute function check_decision();

create index if not exists sub_business on submissions(business_id);

-- What Tarnfield already knew before this app: earlier submissions, policies and how they ended.
create table if not exists past_records (
  id serial primary key,
  business_id int not null references businesses(id),
  on_date date not null,
  kind text not null check (kind in ('submission','policy')),
  title text not null,
  outcome text check (outcome in ('quoted','declined','cancelled','not renewed','left')),
  broker text not null default '',
  insured_value numeric,
  detail text not null default ''
);

create table if not exists past_claims (
  id serial primary key,
  business_id int not null references businesses(id),
  loss_date date not null,
  description text not null,
  amount numeric not null,
  source text not null
);

-- Stand-in for the client's policy system. Separate schema: the app only reaches it over HTTP. --
create schema if not exists policy_system_full;
create table if not exists policy_system_full.policies (
  policy_no text primary key, insured text not null, state text not null, line text not null,
  effective date not null, expires date not null, status text not null, note text not null default ''
);
create table if not exists policy_system_full.submissions (
  record_no serial primary key, external_ref text not null unique, insured text not null, status text not null,
  details jsonb not null, decided_by text, decision_reason text,
  created_at timestamptz not null default now(), updated_at timestamptz not null default now()
);
create table if not exists policy_system_full.api_log (
  id bigserial primary key, at timestamptz not null default now(), method text not null, path text not null,
  status int not null, note text not null default ''
);
