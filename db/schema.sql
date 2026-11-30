CREATE TABLE IF NOT EXISTS public.stem_jobs (
  id UUID PRIMARY KEY,
  original_name TEXT NOT NULL,
  status TEXT NOT NULL CHECK (status IN ('queued','processing','completed','failed')),
  progress SMALLINT NOT NULL DEFAULT 0 CHECK (progress BETWEEN 0 AND 100),
  message TEXT NOT NULL DEFAULT '',
  input_key TEXT NOT NULL,
  result_key TEXT,
  source_duration_seconds DOUBLE PRECISION,
  model TEXT NOT NULL DEFAULT 'htdemucs_6s',
  result_manifest JSONB,
  error TEXT,
  attempt_count INTEGER NOT NULL DEFAULT 0,
  created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  completed_at TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS stem_jobs_status_created_idx ON public.stem_jobs (status, created_at);
CREATE INDEX IF NOT EXISTS stem_jobs_created_at_idx ON public.stem_jobs (created_at DESC);

-- Private studio project library. Audio bytes live in the private object bucket;
-- project metadata and ownership live in PostgreSQL.
CREATE TABLE IF NOT EXISTS public.stem_users (
  id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  username TEXT NOT NULL UNIQUE,
  password_salt TEXT NOT NULL,
  password_hash TEXT NOT NULL,
  created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE TABLE IF NOT EXISTS public.stem_sessions (
  id BIGSERIAL PRIMARY KEY,
  user_id UUID NOT NULL REFERENCES public.stem_users(id) ON DELETE CASCADE,
  token_hash TEXT NOT NULL UNIQUE,
  expires_at TIMESTAMPTZ NOT NULL,
  created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS stem_sessions_expiry_idx ON public.stem_sessions (expires_at);
CREATE TABLE IF NOT EXISTS public.stem_projects (
  id UUID PRIMARY KEY,
  owner_id UUID NOT NULL REFERENCES public.stem_users(id) ON DELETE CASCADE,
  name TEXT NOT NULL,
  metadata JSONB NOT NULL DEFAULT '{}'::jsonb,
  created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE TABLE IF NOT EXISTS public.stem_project_assets (
  id BIGSERIAL PRIMARY KEY,
  project_id UUID NOT NULL REFERENCES public.stem_projects(id) ON DELETE CASCADE,
  owner_id UUID NOT NULL REFERENCES public.stem_users(id) ON DELETE CASCADE,
  object_key TEXT NOT NULL UNIQUE,
  file_name TEXT NOT NULL,
  content_type TEXT NOT NULL,
  size_bytes BIGINT NOT NULL,
  track_index INTEGER NOT NULL
);
