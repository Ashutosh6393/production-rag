"""Add an inverted word index over stored document passages."""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0010_lexical_search"
down_revision: str | Sequence[str] | None = "0009_document_cleanup"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "chunk_lexical",
        sa.Column("chunk_row_id", sa.Uuid(), sa.ForeignKey("document_chunks.id", ondelete="CASCADE"),
                  primary_key=True),
        sa.Column("token_count", sa.Integer(), nullable=False),
        sa.CheckConstraint("token_count >= 0", name="token_count_nonnegative"),
    )
    op.create_table(
        "chunk_terms",
        sa.Column("chunk_row_id", sa.Uuid(), sa.ForeignKey("chunk_lexical.chunk_row_id", ondelete="CASCADE"),
                  primary_key=True),
        sa.Column("term", sa.String(128), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("frequency", sa.Integer(), nullable=False),
        sa.CheckConstraint("frequency > 0", name="frequency_positive"),
    )
    op.create_index("ix_chunk_terms_tenant_term", "chunk_terms", ["tenant_id", "term"])
    # Keep identifiers such as XZ-410 and v2.3 whole and also index their parts.
    op.execute("""
        CREATE FUNCTION workspace_search_tokens(body text) RETURNS SETOF text
        LANGUAGE sql IMMUTABLE STRICT AS $$
            WITH words AS (
                SELECT token[1] AS word
                FROM regexp_matches(lower(normalize(body, NFKC)), '[[:alnum:]]+(?:[._-][[:alnum:]]+)*', 'g') AS token
            )
            SELECT word FROM words WHERE length(word) <= 128
            UNION ALL
            SELECT part FROM words
            CROSS JOIN LATERAL regexp_split_to_table(word, '[._-]') AS part
            WHERE word ~ '[._-]' AND length(part) <= 128
        $$
    """)
    op.execute("""
        CREATE FUNCTION index_workspace_chunk(chunk_uuid uuid, workspace_uuid uuid, body text) RETURNS void
        LANGUAGE sql AS $$
            WITH terms AS (
                SELECT token, count(*)::integer AS frequency
                FROM workspace_search_tokens(body) AS token GROUP BY token
            ), saved AS (
                INSERT INTO chunk_lexical(chunk_row_id, token_count)
                SELECT chunk_uuid, coalesce(sum(frequency), 0) FROM terms
                ON CONFLICT (chunk_row_id) DO NOTHING
                RETURNING chunk_row_id
            )
            INSERT INTO chunk_terms(chunk_row_id, tenant_id, term, frequency)
            SELECT saved.chunk_row_id, workspace_uuid, terms.token, terms.frequency FROM saved CROSS JOIN terms
        $$
    """)
    op.execute("""
        CREATE FUNCTION maintain_workspace_chunk_index() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF TG_OP = 'UPDATE' THEN
                DELETE FROM chunk_lexical WHERE chunk_row_id = NEW.id;
            END IF;
            PERFORM index_workspace_chunk(NEW.id, NEW.tenant_id, NEW.text);
            RETURN NEW;
        END
        $$
    """)
    op.execute("""
        CREATE TRIGGER maintain_workspace_chunk_index
        AFTER INSERT OR UPDATE OF text, tenant_id ON document_chunks
        FOR EACH ROW EXECUTE FUNCTION maintain_workspace_chunk_index()
    """)


def downgrade() -> None:
    op.execute("DROP TRIGGER maintain_workspace_chunk_index ON document_chunks")
    op.execute("DROP FUNCTION maintain_workspace_chunk_index()")
    op.execute("DROP FUNCTION index_workspace_chunk(uuid, uuid, text)")
    op.execute("DROP FUNCTION workspace_search_tokens(text)")
    op.drop_table("chunk_terms")
    op.drop_table("chunk_lexical")
