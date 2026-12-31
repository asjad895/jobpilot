-- Idempotent migration: rename AgentCampaign -> ResearchSession (hard rename)
-- Run against Postgres before starting the updated API/worker:
--   psql "$DATABASE_URL" -f jobpilot/storage/migrations/rename_campaign_to_session.sql

BEGIN;

DO $$
BEGIN
    IF EXISTS (
        SELECT 1 FROM information_schema.tables
        WHERE table_name = 'agentcampaign'
    ) AND NOT EXISTS (
        SELECT 1 FROM information_schema.tables
        WHERE table_name = 'researchsession'
    ) THEN
        ALTER TABLE agentcampaign RENAME TO researchsession;
    END IF;

    IF EXISTS (
        SELECT 1 FROM information_schema.tables
        WHERE table_name = 'researchsession'
    ) AND NOT EXISTS (
        SELECT 1 FROM information_schema.columns
        WHERE table_name = 'researchsession' AND column_name = 'title'
    ) THEN
        ALTER TABLE researchsession ADD COLUMN title VARCHAR;
    END IF;

    IF EXISTS (
        SELECT 1 FROM information_schema.columns
        WHERE table_name = 'sourcedopportunity' AND column_name = 'campaign_id'
    ) AND NOT EXISTS (
        SELECT 1 FROM information_schema.columns
        WHERE table_name = 'sourcedopportunity' AND column_name = 'session_id'
    ) THEN
        ALTER TABLE sourcedopportunity RENAME COLUMN campaign_id TO session_id;
    END IF;
END $$;

COMMIT;
