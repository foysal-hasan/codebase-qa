"""Codebase QA: projects, their newest files, pieces with words and embeddings, and questions."""

from alembic import op

revision = "codebase_qa_01"
down_revision = "0001"

TABLES = ("codebase_qa_projects", "codebase_qa_files", "codebase_qa_pieces", "codebase_qa_questions")


def upgrade() -> None:
    op.execute("""
    CREATE TABLE codebase_qa_projects (
        id uuid PRIMARY KEY DEFAULT uuidv7(),
        org_id uuid NOT NULL REFERENCES organizations ON DELETE CASCADE,
        name text NOT NULL,
        status text NOT NULL DEFAULT 'indexing' CHECK (status IN ('indexing', 'ready', 'failed')),
        version int NOT NULL DEFAULT 1,
        error text,
        files int NOT NULL DEFAULT 0,
        characters bigint NOT NULL DEFAULT 0,
        skipped int NOT NULL DEFAULT 0,
        redacted int NOT NULL DEFAULT 0,
        changes jsonb NOT NULL DEFAULT '{}',
        pieces int NOT NULL DEFAULT 0,
        embedded int NOT NULL DEFAULT 0,
        average_length float8 NOT NULL DEFAULT 0,
        updated_by text NOT NULL,
        updated_at timestamptz NOT NULL DEFAULT now()
    );
    CREATE INDEX ON codebase_qa_projects (org_id, id DESC);
    CREATE TABLE codebase_qa_files (
        id uuid PRIMARY KEY DEFAULT uuidv7(),
        org_id uuid NOT NULL REFERENCES organizations ON DELETE CASCADE,
        project_id uuid NOT NULL REFERENCES codebase_qa_projects ON DELETE CASCADE,
        path text NOT NULL,
        language text NOT NULL,
        digest text NOT NULL,
        content text NOT NULL,
        cut boolean NOT NULL DEFAULT false,
        UNIQUE (project_id, path)
    );
    CREATE INDEX ON codebase_qa_files (org_id);
    CREATE INDEX ON codebase_qa_files (project_id, id) WHERE NOT cut;
    CREATE TABLE codebase_qa_pieces (
        id uuid PRIMARY KEY DEFAULT uuidv7(),
        org_id uuid NOT NULL REFERENCES organizations ON DELETE CASCADE,
        project_id uuid NOT NULL REFERENCES codebase_qa_projects ON DELETE CASCADE,
        file_id uuid NOT NULL REFERENCES codebase_qa_files ON DELETE CASCADE,
        kind text NOT NULL,
        name text NOT NULL,
        short_name text NOT NULL,
        first_line int NOT NULL,
        last_line int NOT NULL,
        signature text NOT NULL,
        doc text NOT NULL,
        content text NOT NULL,
        calls text[] NOT NULL,
        terms text[] NOT NULL,
        weights float8[] NOT NULL,
        length int NOT NULL,
        embedding vector(384)
    );
    CREATE INDEX ON codebase_qa_pieces (org_id, project_id, id);
    CREATE INDEX ON codebase_qa_pieces (project_id, short_name);
    CREATE INDEX ON codebase_qa_pieces (file_id);
    CREATE INDEX ON codebase_qa_pieces (project_id, id) WHERE embedding IS NULL;
    CREATE TABLE codebase_qa_questions (
        id uuid PRIMARY KEY DEFAULT uuidv7(),
        org_id uuid NOT NULL REFERENCES organizations ON DELETE CASCADE,
        project_id uuid NOT NULL REFERENCES codebase_qa_projects ON DELETE CASCADE,
        text text NOT NULL,
        explain boolean NOT NULL,
        status text NOT NULL DEFAULT 'working' CHECK (status IN ('working', 'ready', 'failed')),
        result jsonb NOT NULL DEFAULT '{}',
        error text,
        asked_by text NOT NULL,
        created_at timestamptz NOT NULL DEFAULT now()
    );
    CREATE INDEX ON codebase_qa_questions (org_id, project_id, id DESC);
    CREATE INDEX ON codebase_qa_questions (project_id);
    """)
    for table in TABLES:
        op.execute(f"""
        ALTER TABLE {table} ENABLE ROW LEVEL SECURITY;
        CREATE POLICY own_organization ON {table} TO app
            USING (org_id = nullif(current_setting('app.org_id', true), '')::uuid)
            WITH CHECK (org_id = nullif(current_setting('app.org_id', true), '')::uuid);
        """)


def downgrade() -> None:
    op.execute(f"DROP TABLE {', '.join(reversed(TABLES))}")
