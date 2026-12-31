-- Added on top of schema.sql in the full version: one history for each business.

create table if not exists businesses (
  id serial primary key,
  tax_id text not null unique check (tax_id ~ '^\d{9}$'),   -- what a business is matched by
  name text not null,
  created_at timestamptz not null default now()
);

alter table submissions add column if not exists business_id int references businesses(id);
alter table submissions add column if not exists business_link text check (business_link in ('tax_id','person'));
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
