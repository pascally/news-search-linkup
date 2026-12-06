from alembic import op

revision = "news_002"
down_revision = "news_001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE EXTENSION IF NOT EXISTS vector;
        ALTER TABLE articles
            ADD COLUMN word_index tsvector GENERATED ALWAYS AS
                (to_tsvector('english', coalesce(title, '') || ' ' || text)) STORED,
            ADD COLUMN embedding vector(384),
            ADD COLUMN embedding_model text,
            ADD COLUMN embedding_dimension integer,
            ADD CONSTRAINT embedding_metadata CHECK (
                (embedding IS NULL AND embedding_model IS NULL AND embedding_dimension IS NULL)
                OR (embedding IS NOT NULL AND embedding_model IS NOT NULL AND embedding_dimension IS NOT NULL AND embedding_dimension = 384)
            );
        CREATE INDEX articles_words ON articles USING gin (word_index);
        CREATE INDEX articles_vectors ON articles USING hnsw (embedding vector_cosine_ops);
    """)


def downgrade() -> None:
    op.execute("""
        DROP INDEX articles_vectors, articles_words;
        ALTER TABLE articles DROP CONSTRAINT embedding_metadata,
            DROP COLUMN embedding, DROP COLUMN embedding_model,
            DROP COLUMN embedding_dimension, DROP COLUMN word_index;
    """)
