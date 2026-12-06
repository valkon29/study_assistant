CREATE TABLE mvp_review_attempts (
    id uuid PRIMARY KEY,
    goal_id uuid NOT NULL REFERENCES mvp_goals(id) ON DELETE CASCADE,
    request_key text NOT NULL,
    reviewed_at timestamptz NOT NULL,
    record_order bigint GENERATED ALWAYS AS IDENTITY,
    payload jsonb NOT NULL,
    UNIQUE (goal_id, request_key)
);
CREATE INDEX mvp_review_attempts_goal_order ON mvp_review_attempts (goal_id, record_order);
