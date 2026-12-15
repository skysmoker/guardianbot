-- GuardianBot stage 3: indexes for retention cleanup and duplicate summary
-- Migration 002: retention/cleanup indexes

CREATE INDEX IF NOT EXISTS idx_messages_created_at ON messages (created_at);
CREATE INDEX IF NOT EXISTS idx_message_hashes_last_seen_at ON message_hashes (last_seen_at);
