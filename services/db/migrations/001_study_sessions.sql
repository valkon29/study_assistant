CREATE EXTENSION IF NOT EXISTS vector;

CREATE TABLE study_sessions (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    chat_id bigint NOT NULL,
    goal text NOT NULL,
    deadline date NOT NULL,
    quiz jsonb NOT NULL,
    selected_option smallint,
    remind_at timestamptz NOT NULL,
    reminder_sent_at timestamptz
);

CREATE INDEX study_sessions_chat_id_id_idx ON study_sessions (chat_id, id DESC);
