CREATE TABLE mvp_resources (
    id uuid PRIMARY KEY,
    learner_id bigint NOT NULL,
    goal_id uuid NOT NULL,
    origin text NOT NULL CHECK (origin IN ('upload', 'added_url', 'discovered')),
    course_material boolean NOT NULL DEFAULT false,
    kind text NOT NULL CHECK (kind IN ('pdf', 'web', 'text')),
    title text NOT NULL,
    file_name text NOT NULL,
    status text NOT NULL DEFAULT 'queued'
        CHECK (status IN ('queued', 'processing', 'ready', 'failed')),
    object_key text,
    content_sha256 text,
    canonical_url text,
    resolved_url text,
    content_type text,
    error_code text,
    retryable boolean NOT NULL DEFAULT false,
    created_at timestamptz NOT NULL DEFAULT now(),
    FOREIGN KEY (goal_id, learner_id) REFERENCES mvp_goals (id, learner_id) ON DELETE CASCADE
);

CREATE INDEX mvp_resources_goal ON mvp_resources (learner_id, goal_id, created_at);
CREATE UNIQUE INDEX mvp_resources_url ON mvp_resources (learner_id, goal_id, canonical_url);
CREATE UNIQUE INDEX mvp_resources_upload ON mvp_resources (learner_id, goal_id, content_sha256)
    WHERE origin = 'upload';

CREATE TABLE mvp_chunks (
    id uuid PRIMARY KEY,
    resource_id uuid NOT NULL REFERENCES mvp_resources (id) ON DELETE CASCADE,
    ordinal integer NOT NULL,
    text text NOT NULL,
    page integer CHECK (page > 0),
    heading text,
    anchor text,
    search_vector tsvector GENERATED ALWAYS AS (
        to_tsvector('simple'::regconfig, coalesce(heading, '') || ' ' || text)
    ) STORED,
    UNIQUE (resource_id, ordinal)
);

CREATE INDEX mvp_chunks_search ON mvp_chunks USING gin (search_vector);
