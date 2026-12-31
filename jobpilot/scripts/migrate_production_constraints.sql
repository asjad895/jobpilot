-- Production constraints/indexes (also defined in schema/models.py).
-- Run on existing Neon DBs when create_all cannot alter tables in place.
--
-- Prerequisites:
--   1. Dedupe sourcedopportunity: keep one row per (campaign_id, url)
--   2. Dedupe candidateprofile: at most one is_active=true per user_id
--
-- Dedupe helper (review before running):
--   DELETE FROM sourcedopportunity a
--   USING sourcedopportunity b
--   WHERE a.campaign_id = b.campaign_id
--     AND a.url = b.url
--     AND a.created_at < b.created_at;

CREATE UNIQUE INDEX IF NOT EXISTS uq_sourcedopportunity_campaign_url
  ON sourcedopportunity (campaign_id, url);

CREATE UNIQUE INDEX IF NOT EXISTS uq_candidateprofile_one_active
  ON candidateprofile (user_id) WHERE is_active IS TRUE;

CREATE INDEX IF NOT EXISTS ix_agentcampaign_user_created
  ON agentcampaign (user_id, created_at DESC);

-- Column added in earlier release (safe if already applied):
ALTER TABLE sourcedopportunity ADD COLUMN IF NOT EXISTS search_job_id TEXT;
CREATE INDEX IF NOT EXISTS ix_sourcedopportunity_search_job_id ON sourcedopportunity (search_job_id);
