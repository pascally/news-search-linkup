from alembic import op

revision = "news_003"
down_revision = "news_002"
branch_labels = None
depends_on = "procrastinate_0000"


def upgrade() -> None:
    op.execute("""
        ALTER TABLE procrastinate_jobs SET (
            autovacuum_analyze_threshold = 25,
            autovacuum_analyze_scale_factor = 0.01
        )
    """)


def downgrade() -> None:
    op.execute("""
        ALTER TABLE procrastinate_jobs RESET (
            autovacuum_analyze_threshold,
            autovacuum_analyze_scale_factor
        )
    """)
