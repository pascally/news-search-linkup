from alembic import op

revision = "news_004"
down_revision = "news_003"
branch_labels = None
depends_on = "procrastinate_0024"


def upgrade() -> None:
    op.execute("""
        UPDATE procrastinate_jobs SET priority = 1
        WHERE queue_name = 'article_indexing' AND task_name = 'index_article' AND priority = 0
          AND status IN ('todo', 'doing', 'failed')
    """)


def downgrade() -> None:
    op.execute("""
        UPDATE procrastinate_jobs SET priority = 0
        WHERE queue_name = 'article_indexing' AND task_name = 'index_article' AND priority = 1
          AND status IN ('todo', 'doing', 'failed')
    """)
