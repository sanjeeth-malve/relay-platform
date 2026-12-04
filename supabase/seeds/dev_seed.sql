-- Guarded Development Seed Data for RELAY
-- Executed strictly via `python -m scripts.seed_dev` under dev-only schema and auth guards.
-- Schema-agnostic DML only (no DDL, no DB UUID defaults, no transaction wrappers).

INSERT INTO clients (
    id,
    name,
    gstin,
    state_code,
    business_type,
    filing_frequency,
    is_active,
    created_at,
    updated_at
)
VALUES (
    '22222222-2222-4222-8222-222222222222',
    'Sharma Traders Pvt Ltd',
    '29AABCS1429B1ZS',
    '29',
    'pvt_ltd',
    'monthly',
    TRUE,
    '2026-12-01T00:00:00Z'::timestamptz,
    '2026-12-01T00:00:00Z'::timestamptz
)
ON CONFLICT (id) DO NOTHING;


INSERT INTO user_profiles (
    id,
    organization_id,
    role,
    display_name,
    email,
    is_active,
    created_at,
    updated_at
)
VALUES
    (
        '11111111-1111-4111-8111-111111111111',
        '22222222-2222-4222-8222-222222222222',
        'client',
        'Dev Client (Sharma Traders)',
        'dev.client@relay.local',
        TRUE,
        '2026-12-01T00:00:00Z'::timestamptz,
        '2026-12-01T00:00:00Z'::timestamptz
    ),
    (
        '11111111-1111-4111-8111-111111111112',
        NULL,
        'reviewer',
        'Dev Reviewer',
        'dev.reviewer@relay.local',
        TRUE,
        '2026-12-01T00:00:00Z'::timestamptz,
        '2026-12-01T00:00:00Z'::timestamptz
    ),
    (
        '11111111-1111-4111-8111-111111111113',
        NULL,
        'admin',
        'Dev Admin',
        'dev.admin@relay.local',
        TRUE,
        '2026-12-01T00:00:00Z'::timestamptz,
        '2026-12-01T00:00:00Z'::timestamptz
    )
ON CONFLICT (id) DO NOTHING;
