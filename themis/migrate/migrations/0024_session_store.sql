-- 0024_session_store.sql -- the session store's tables and its login's grants (docs/design/session-store.md).
CREATE SCHEMA session_store;

CREATE TABLE session_store.sessions (
    analysis_id             text PRIMARY KEY,
    next_id                 bigint NOT NULL DEFAULT 2 CHECK (next_id >= 2),
    next_seq                bigint NOT NULL DEFAULT 1 CHECK (next_seq >= 1),
    -- the token of the commit that set next_seq, bounded in bytes as the contract bounds it
    last_commit_token       text CHECK (octet_length(last_commit_token) BETWEEN 1 AND 64),
    -- a released lease keeps lease_holder and has no lease_expires_at
    lease_epoch             bigint NOT NULL DEFAULT 0 CHECK (lease_epoch >= 0),
    lease_holder            text,
    lease_expires_at        timestamptz,
    storage_format          integer NOT NULL DEFAULT 0 CHECK (storage_format >= 0),
    timer_at                timestamptz,
    outcome_kind            text CHECK (outcome_kind IN ('START_FAILED', 'WORKSPACE_NOT_SAVED')),
    outcome_detail          text,
    starts_without_progress integer NOT NULL DEFAULT 0 CHECK (starts_without_progress >= 0),
    start_answered_at       timestamptz,
    CHECK ((lease_holder IS NULL) = (lease_epoch = 0)),
    CHECK (lease_expires_at IS NULL OR lease_holder IS NOT NULL),
    CHECK ((outcome_kind IS NULL) = (outcome_detail IS NULL))
);
CREATE INDEX sessions_unreleased_lease ON session_store.sessions (lease_expires_at)
    WHERE lease_expires_at IS NOT NULL;
CREATE INDEX sessions_timer ON session_store.sessions (timer_at) WHERE timer_at IS NOT NULL;

CREATE TABLE session_store.inbound_messages (
    analysis_id text NOT NULL REFERENCES session_store.sessions (analysis_id) ON DELETE CASCADE,
    -- arrival order within a session, given that the writer holds the session's row lock
    id          bigint GENERATED ALWAYS AS IDENTITY,
    -- a bound in bytes keeps an indexed text under the size limit of a B-tree entry
    request_id  text NOT NULL CHECK (octet_length(request_id) <= 512),
    kind        text NOT NULL CHECK (kind IN ('kickoff', 'steer', 'interrupt')),
    text        text,
    model_id    text,
    effort      text,
    appended_at timestamptz NOT NULL DEFAULT now(),
    -- unread while acked_at is NULL; acknowledged as failed when failure holds the reason
    acked_at    timestamptz,
    failure     text,
    PRIMARY KEY (analysis_id, id),
    UNIQUE (analysis_id, request_id),
    CHECK ((kind = 'interrupt') = (text IS NULL)),
    CHECK ((kind = 'kickoff') = (model_id IS NOT NULL)),
    CHECK (effort IS NULL OR kind = 'kickoff'),
    CHECK (failure IS NULL OR acked_at IS NOT NULL)
);
CREATE INDEX inbound_messages_unread ON session_store.inbound_messages (analysis_id, id)
    WHERE acked_at IS NULL;
CREATE INDEX inbound_messages_failed ON session_store.inbound_messages (analysis_id, id)
    WHERE failure IS NOT NULL;

CREATE TABLE session_store.record_ids (
    analysis_id text NOT NULL REFERENCES session_store.sessions (analysis_id) ON DELETE CASCADE,
    id          bigint NOT NULL,
    record_type text NOT NULL
        CHECK (record_type IN ('conversation', 'entry', 'task', 'submission', 'document')),
    PRIMARY KEY (analysis_id, id),
    -- what each record table refers to, so that a record has the kind that took its id
    UNIQUE (analysis_id, id, record_type)
);

-- record and content columns are text: jsonb refuses the \u0000 escape that a tool result can hold
CREATE TABLE session_store.conversations (
    analysis_id           text NOT NULL,
    id                    bigint NOT NULL,
    record_type           text NOT NULL DEFAULT 'conversation' CHECK (record_type = 'conversation'),
    owner_conversation_id bigint,
    owner_task_id         bigint,
    record                text NOT NULL,
    PRIMARY KEY (analysis_id, id),
    CHECK ((owner_conversation_id IS NULL) = (owner_task_id IS NULL)),
    FOREIGN KEY (analysis_id, id, record_type)
        REFERENCES session_store.record_ids (analysis_id, id, record_type) ON DELETE CASCADE
);
CREATE INDEX conversations_by_owner_conversation
    ON session_store.conversations (analysis_id, owner_conversation_id, id)
    WHERE owner_conversation_id IS NOT NULL;
CREATE INDEX conversations_by_owner_task
    ON session_store.conversations (analysis_id, owner_task_id, id)
    WHERE owner_task_id IS NOT NULL;

CREATE TABLE session_store.entries (
    analysis_id     text NOT NULL,
    id              bigint NOT NULL,
    record_type     text NOT NULL DEFAULT 'entry' CHECK (record_type = 'entry'),
    conversation_id bigint NOT NULL,
    head            bigint,
    commit_seq      bigint NOT NULL,
    record          text NOT NULL,
    PRIMARY KEY (analysis_id, id),
    FOREIGN KEY (analysis_id, id, record_type)
        REFERENCES session_store.record_ids (analysis_id, id, record_type) ON DELETE CASCADE
);
CREATE INDEX entries_by_conversation ON session_store.entries (analysis_id, conversation_id, id);
CREATE INDEX entries_heads_by_conversation ON session_store.entries (analysis_id, conversation_id, id)
    WHERE head IS NOT NULL;

CREATE TABLE session_store.tasks (
    analysis_id     text NOT NULL,
    id              bigint NOT NULL,
    record_type     text NOT NULL DEFAULT 'task' CHECK (record_type = 'task'),
    conversation_id bigint NOT NULL,
    kind            text NOT NULL CHECK (octet_length(kind) <= 256),
    status          text NOT NULL CHECK (octet_length(status) <= 64),
    abort_requested boolean NOT NULL,
    background      boolean NOT NULL,
    record          text NOT NULL,
    PRIMARY KEY (analysis_id, id),
    FOREIGN KEY (analysis_id, id, record_type)
        REFERENCES session_store.record_ids (analysis_id, id, record_type) ON DELETE CASCADE
);
CREATE INDEX tasks_by_status ON session_store.tasks (analysis_id, status, id);
CREATE INDEX tasks_by_conversation ON session_store.tasks (analysis_id, conversation_id, id);
CREATE INDEX tasks_by_kind ON session_store.tasks (analysis_id, kind, id);

CREATE TABLE session_store.submissions (
    analysis_id     text NOT NULL,
    id              bigint NOT NULL,
    record_type     text NOT NULL DEFAULT 'submission' CHECK (record_type = 'submission'),
    conversation_id bigint NOT NULL,
    request_id      text CHECK (octet_length(request_id) <= 512),
    status          text NOT NULL CHECK (octet_length(status) <= 64),
    record          text NOT NULL,
    PRIMARY KEY (analysis_id, id),
    FOREIGN KEY (analysis_id, id, record_type)
        REFERENCES session_store.record_ids (analysis_id, id, record_type) ON DELETE CASCADE
);
CREATE INDEX submissions_by_request
    ON session_store.submissions (analysis_id, request_id, conversation_id, id)
    WHERE request_id IS NOT NULL;
CREATE INDEX submissions_by_conversation ON session_store.submissions (analysis_id, conversation_id, id);
CREATE INDEX submissions_by_status ON session_store.submissions (analysis_id, status, id);

CREATE TABLE session_store.documents (
    analysis_id text NOT NULL,
    id          bigint NOT NULL,
    record_type text NOT NULL DEFAULT 'document' CHECK (record_type = 'document'),
    kind        text NOT NULL CHECK (octet_length(kind) <= 256),
    -- a document without a key has key_value '', and one of the session's scope has owner_id 0
    key_value   text NOT NULL CHECK (octet_length(key_value) <= 1024),
    scope_kind  text NOT NULL CHECK (scope_kind IN ('session', 'conversation', 'task')),
    owner_id    bigint NOT NULL,
    created_seq bigint NOT NULL,
    retired_seq bigint,
    record      text NOT NULL,
    PRIMARY KEY (analysis_id, id),
    CHECK (scope_kind <> 'session' OR owner_id = 0),
    FOREIGN KEY (analysis_id, id, record_type)
        REFERENCES session_store.record_ids (analysis_id, id, record_type) ON DELETE CASCADE
);
CREATE INDEX documents_by_address
    ON session_store.documents (analysis_id, kind, scope_kind, owner_id, key_value, created_seq);
CREATE UNIQUE INDEX documents_current
    ON session_store.documents (analysis_id, kind, scope_kind, owner_id, key_value)
    WHERE retired_seq IS NULL;
CREATE INDEX documents_by_scope ON session_store.documents (analysis_id, scope_kind, owner_id, id);
CREATE INDEX documents_by_scope_kind
    ON session_store.documents (analysis_id, scope_kind, owner_id, kind, id);

CREATE TABLE session_store.document_revisions (
    analysis_id text NOT NULL,
    document_id bigint NOT NULL,
    seq         bigint NOT NULL,
    kind        text NOT NULL CHECK (kind IN ('base', 'delta')),
    version     integer NOT NULL,
    content     text NOT NULL,
    PRIMARY KEY (analysis_id, document_id, seq),
    FOREIGN KEY (analysis_id, document_id)
        REFERENCES session_store.documents (analysis_id, id) ON DELETE CASCADE
);
CREATE INDEX document_revisions_bases
    ON session_store.document_revisions (analysis_id, document_id, seq)
    WHERE kind = 'base';

GRANT USAGE ON SCHEMA session_store TO "${SESSION_STORE_DB_USER}";
GRANT SELECT (id, session_id) ON public.analyses TO "${SESSION_STORE_DB_USER}";
GRANT SELECT, INSERT, UPDATE ON session_store.sessions TO "${SESSION_STORE_DB_USER}";
GRANT SELECT, INSERT ON session_store.inbound_messages TO "${SESSION_STORE_DB_USER}";
GRANT UPDATE (acked_at, failure) ON session_store.inbound_messages TO "${SESSION_STORE_DB_USER}";
GRANT SELECT, INSERT ON session_store.record_ids TO "${SESSION_STORE_DB_USER}";
GRANT SELECT, INSERT ON session_store.conversations TO "${SESSION_STORE_DB_USER}";
GRANT SELECT, INSERT ON session_store.entries TO "${SESSION_STORE_DB_USER}";
GRANT SELECT, INSERT, UPDATE ON session_store.tasks TO "${SESSION_STORE_DB_USER}";
GRANT SELECT, INSERT, UPDATE ON session_store.submissions TO "${SESSION_STORE_DB_USER}";
GRANT SELECT, INSERT ON session_store.documents TO "${SESSION_STORE_DB_USER}";
GRANT UPDATE (retired_seq, record) ON session_store.documents TO "${SESSION_STORE_DB_USER}";
GRANT SELECT, INSERT, DELETE ON session_store.document_revisions TO "${SESSION_STORE_DB_USER}";

-- last, so that its lock on analyses is held for one statement
ALTER TABLE session_store.sessions
    ADD FOREIGN KEY (analysis_id) REFERENCES public.analyses (id) ON DELETE CASCADE;
