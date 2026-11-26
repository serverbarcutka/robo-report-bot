-- Выполни в Supabase: SQL Editor -> New query -> Run

create table if not exists reports (
  id uuid primary key default gen_random_uuid(),
  created_at timestamptz default now(),
  tg_user_id bigint,
  author text,
  title text,
  body text,
  photos_count int,
  pdf_path text,
  docx_path text
);

insert into storage.buckets (id, name, public)
values ('reports', 'reports', false)
on conflict do nothing;
