-- ============================================================
-- Etsy Listing Auditor — Phase 1 schema
-- Keys on listings, not ads. Dedup by shop name.
-- ============================================================

create extension if not exists "pgcrypto";

-- Every Etsy shop we've ever considered.
create table if not exists shops (
  id            uuid primary key default gen_random_uuid(),
  shop_name     text not null unique,          -- dedup key
  shop_url      text,
  niche         text,
  total_sales   int,
  listing_count int,
  contact_email text,
  first_seen_at timestamptz not null default now()
);

-- One row per candidate listing we've pulled.
create table if not exists listings (
  id              uuid primary key default gen_random_uuid(),
  shop_id         uuid not null references shops(id) on delete cascade,
  listing_id      text not null,               -- Etsy's listing id
  listing_url     text,
  title           text not null,
  price_cents     int,
  image_urls      jsonb not null default '[]', -- array of photo URLs
  favorites       int,
  in_carts        int,
  bought_last_24h int,
  flaw_score      int not null default 0,
  flaw_flags      jsonb not null default '[]',
  status          text not null default 'new'
                  check (status in ('new','audited','sent','skipped')),
  created_at      timestamptz not null default now(),
  unique (shop_id, listing_id)
);

create index if not exists listings_status_idx on listings(status);
create index if not exists listings_shop_idx   on listings(shop_id);

create table if not exists listing_benchmarks (
  id                        uuid primary key default gen_random_uuid(),
  listing_id                uuid not null references listings(id) on delete cascade,
  benchmark_title           text not null,
  benchmark_url             text,
  benchmark_shop            text,
  benchmark_price_cents     int,
  benchmark_favorites       int,
  benchmark_in_carts        int,
  benchmark_bought_last_24h int,
  benchmark_score           numeric,
  created_at                timestamptz not null default now()
);
create index if not exists listing_benchmarks_listing_idx
  on listing_benchmarks (listing_id);
alter table listing_benchmarks enable row level security;

-- Gemini output, one per listing.
create table if not exists audits (
  id                uuid primary key default gen_random_uuid(),
  listing_id        uuid not null unique references listings(id) on delete cascade,
  diagnosis         text not null,

  fix1_name         text not null,
  fix1_problem      text not null,
  fix1_new_title    text not null,
  fix1_new_photo    text not null,
  fix1_new_opening  text not null,

  fix2_name         text not null,
  fix2_problem      text not null,
  fix2_new_title    text not null,
  fix2_new_photo    text not null,
  fix2_new_opening  text not null,

  chat_subject      text not null,
  chat_body         text not null,

  model             text not null,
  regenerated_count int not null default 0,
  created_at        timestamptz not null default now()
);

-- Send log — powers the 50-send metric.
create table if not exists sends (
  id          uuid primary key default gen_random_uuid(),
  listing_id  uuid not null references listings(id) on delete cascade,
  sent_at     timestamptz not null default now()
);

-- Job runs — observability.
create table if not exists jobs (
  id           uuid primary key default gen_random_uuid(),
  kind         text not null,                  -- 'weekly_pull' or 'daily_push'
  started_at   timestamptz not null default now(),
  finished_at  timestamptz,
  shops_found  int default 0,
  listings_found int default 0,
  audits_made  int default 0,
  error        text
);

-- Persisted, self-contained before-and-after pages.
create table if not exists audit_pages (
  slug                       text primary key,
  listing_id                 uuid not null references listings(id) on delete cascade,
  html                       text not null,
  created_at                 timestamptz not null default now(),
  after_image_url            text,
  thumbnail_layout_blueprint text
);
alter table audit_pages add column if not exists after_image_url text;
alter table audit_pages add column if not exists thumbnail_layout_blueprint text;

-- RLS: locked down. Service role bypasses.
alter table shops    enable row level security;
alter table listings enable row level security;
alter table audits   enable row level security;
alter table sends    enable row level security;
alter table jobs     enable row level security;
alter table audit_pages enable row level security;
-- (no policies = anon key sees nothing)
