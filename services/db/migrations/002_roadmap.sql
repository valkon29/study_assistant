CREATE TABLE mvp_goals (
    id uuid PRIMARY KEY,
    learner_id bigint NOT NULL,
    status text NOT NULL CHECK (status IN ('draft', 'active', 'completed', 'archived')),
    version integer NOT NULL CHECK (version >= 0),
    revision integer NOT NULL CHECK (revision >= 0),
    payload jsonb NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (id, learner_id)
);

CREATE UNIQUE INDEX mvp_goals_one_current_per_learner
    ON mvp_goals (learner_id) WHERE status IN ('draft', 'active');

CREATE INDEX mvp_goals_learner_history ON mvp_goals (learner_id, created_at DESC);

CREATE TABLE mvp_lessons (
    id uuid PRIMARY KEY,
    goal_id uuid NOT NULL REFERENCES mvp_goals (id),
    position integer NOT NULL,
    payload jsonb NOT NULL,
    UNIQUE (id, goal_id)
);

CREATE INDEX mvp_lessons_goal_position ON mvp_lessons (goal_id, position);

CREATE TABLE mvp_lesson_prerequisites (
    goal_id uuid NOT NULL,
    prerequisite_lesson_id uuid NOT NULL,
    lesson_id uuid NOT NULL,
    PRIMARY KEY (goal_id, prerequisite_lesson_id, lesson_id),
    FOREIGN KEY (prerequisite_lesson_id, goal_id) REFERENCES mvp_lessons (id, goal_id),
    FOREIGN KEY (lesson_id, goal_id) REFERENCES mvp_lessons (id, goal_id),
    CHECK (prerequisite_lesson_id <> lesson_id)
);

CREATE TABLE mvp_checkpoints (
    id uuid PRIMARY KEY,
    goal_id uuid NOT NULL,
    lesson_id uuid NOT NULL,
    goal_revision integer NOT NULL,
    retry_of_attempt_id uuid,
    created_at timestamptz NOT NULL,
    payload jsonb NOT NULL,
    UNIQUE (id, goal_id),
    UNIQUE NULLS NOT DISTINCT (lesson_id, goal_revision, retry_of_attempt_id),
    FOREIGN KEY (lesson_id, goal_id) REFERENCES mvp_lessons (id, goal_id)
);

CREATE INDEX mvp_checkpoints_goal_created ON mvp_checkpoints (goal_id, created_at);

CREATE TABLE mvp_checkpoint_attempts (
    id uuid PRIMARY KEY,
    goal_id uuid NOT NULL,
    checkpoint_id uuid NOT NULL UNIQUE,
    request_key text NOT NULL,
    submitted_at timestamptz NOT NULL,
    record_order bigint GENERATED ALWAYS AS IDENTITY,
    payload jsonb NOT NULL,
    UNIQUE (id, goal_id),
    UNIQUE (goal_id, request_key),
    FOREIGN KEY (checkpoint_id, goal_id) REFERENCES mvp_checkpoints (id, goal_id)
);

CREATE INDEX mvp_attempts_goal_order ON mvp_checkpoint_attempts (goal_id, record_order);

ALTER TABLE mvp_checkpoints ADD CONSTRAINT mvp_retry_attempt_goal
    FOREIGN KEY (retry_of_attempt_id, goal_id) REFERENCES mvp_checkpoint_attempts (id, goal_id)
    DEFERRABLE INITIALLY DEFERRED;

CREATE TABLE mvp_study_events (
    id uuid PRIMARY KEY,
    goal_id uuid NOT NULL REFERENCES mvp_goals (id),
    lesson_id uuid,
    occurred_at timestamptz NOT NULL,
    record_order bigint GENERATED ALWAYS AS IDENTITY,
    payload jsonb NOT NULL,
    FOREIGN KEY (lesson_id, goal_id) REFERENCES mvp_lessons (id, goal_id)
);

CREATE INDEX mvp_events_goal_order ON mvp_study_events (goal_id, record_order);
