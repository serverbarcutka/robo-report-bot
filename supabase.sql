-- Выполни в Supabase: SQL Editor -> New query -> Run

create table if not exists reports (
  id uuid primary key default gen_random_uuid(),
  created_at timestamptz default now(),
  tg_user_id bigint,
  author text,
  title text,
  body text,
  photos_count int,
  lang text,
  files jsonb
);

create table if not exists settings (
  user_id bigint primary key,
  data jsonb not null default '{}'::jsonb
);

-- закрываем таблицы от публичного доступа (бот ходит через секретный ключ, ему это не мешает)
alter table reports enable row level security;
alter table settings enable row level security;

insert into storage.buckets (id, name, public)
values ('reports', 'reports', false)
on conflict do nothing;
