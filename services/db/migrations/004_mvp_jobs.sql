CREATE TABLE mvp_jobs (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    request_key text NOT NULL UNIQUE,
    learner_id bigint NOT NULL,
    chat_id bigint,
    request jsonb NOT NULL,
    result jsonb,
    state text NOT NULL DEFAULT 'queued'
        CHECK (state IN ('queued', 'running', 'ready', 'sending', 'done', 'failed')),
    run_after timestamptz NOT NULL DEFAULT now(),
    lease_until timestamptz,
    attempts integer NOT NULL DEFAULT 0,
    failure text
);

CREATE INDEX mvp_jobs_pending_idx ON mvp_jobs (run_after, id)
    WHERE state IN ('queued', 'running', 'ready', 'sending');

CREATE TABLE mvp_private_chats (
    learner_id bigint PRIMARY KEY,
    chat_id bigint NOT NULL UNIQUE
);
