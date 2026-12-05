-- Migration 15: User profile extensions (job title, timezone, private avatar path, preferences)
-- Owner: sanjeet | Scope: Task 2 — Real Profile, Identity, Authentication & Security
-- Dependencies:
--   - Requires Migration 1 (clients, user_profiles).
-- Rollback considerations:
--   - Strictly additive forward-only DDL; never modifies or drops prior columns/constraints.
-- Policy notes:
--   - Schema-agnostic, PostgreSQL 11+-compatible unqualified DDL executed via scripts/migrate.py.
--   - `updated_at` timestamps are maintained explicitly in repository transactions (no DB triggers).
--   - `avatar_storage_path` stores only an internal private-bucket key (never public URLs or secrets);
--     the API mints short-lived signed URLs server-side on authorized profile reads.

ALTER TABLE user_profiles
    ADD COLUMN job_title TEXT NULL;

ALTER TABLE user_profiles
    ADD COLUMN timezone TEXT NOT NULL DEFAULT 'Asia/Kolkata';

ALTER TABLE user_profiles
    ADD COLUMN avatar_storage_path TEXT NULL;

ALTER TABLE user_profiles
    ADD COLUMN preferences_json JSONB NOT NULL DEFAULT '{}'::jsonb;

ALTER TABLE user_profiles
    ADD CONSTRAINT chk_user_profiles_job_title_len
        CHECK (job_title IS NULL OR (length(btrim(job_title)) BETWEEN 2 AND 80));

ALTER TABLE user_profiles
    ADD CONSTRAINT chk_user_profiles_timezone_nonempty
        CHECK (length(btrim(timezone)) BETWEEN 2 AND 64);

ALTER TABLE user_profiles
    ADD CONSTRAINT chk_user_profiles_avatar_path_len
        CHECK (
            avatar_storage_path IS NULL
            OR (length(btrim(avatar_storage_path)) BETWEEN 5 AND 512)
        );

ALTER TABLE user_profiles
    ADD CONSTRAINT chk_user_profiles_preferences_object
        CHECK (jsonb_typeof(preferences_json) = 'object');
