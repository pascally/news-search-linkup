from alembic import op

revision = "news_001"
down_revision = None
branch_labels = ("news",)
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE feeds (url text PRIMARY KEY, etag text, last_modified text);
        CREATE TABLE discoveries (
            url text PRIMARY KEY, feed_url text NOT NULL,
            first_seen_at timestamptz NOT NULL, article_id bigint
        );
        CREATE TABLE articles (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            canonical_url text NOT NULL UNIQUE,
            title text, text text NOT NULL, content_hash text NOT NULL,
            feed_url text NOT NULL, first_seen_at timestamptz NOT NULL
        );
        ALTER TABLE discoveries ADD FOREIGN KEY (article_id) REFERENCES articles(id);
    """)


def downgrade() -> None:
    op.execute("DROP TABLE articles, discoveries, feeds")
