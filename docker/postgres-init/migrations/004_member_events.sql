-- GuardianBot stage 3: service events (joins/leaves/chat member updates) for participant status
-- Migration 004: member service events

CREATE TABLE IF NOT EXISTS member_events (
    id            BIGSERIAL PRIMARY KEY,
    chat_id       BIGINT NOT NULL,
    user_id       BIGINT,
    event_type    TEXT NOT NULL,
    event_date    TIMESTAMPTZ NOT NULL DEFAULT now(),
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (chat_id, user_id, event_type, event_date)
);

CREATE INDEX IF NOT EXISTS idx_member_events_user_date ON member_events (user_id, event_date DESC);
CREATE INDEX IF NOT EXISTS idx_member_events_created_at ON member_events (created_at);
