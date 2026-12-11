import asyncio
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta

import psycopg
import pytest
from procrastinate.exceptions import ConnectorException
from psycopg.rows import dict_row

from news_search.model import Article, FeedItem, FetchResponse
from news_search.storage.migrate import migrate, require_schema
from tests.storage_support import storing

NOW = datetime(2026, 12, 6, tzinfo=UTC)
FEED = "https://example.test/feed"
ITEM = FeedItem("https://example.test/story", FEED, NOW)
ARTICLE = Article(
    "Title", "Text", "https://example.test/canonical", "a" * 64, FEED, NOW
)


def test_fresh_repeated_and_concurrent_migrations(database: str) -> None:
    with ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(migrate, [database, database]))
    migrate(database)
    asyncio.run(require_schema(database, 3))
    with psycopg.connect(database) as connection:
        assert connection.execute("SELECT count(*) FROM articles").fetchone() == (0,)
        assert connection.execute(
            "SELECT count(*) FROM procrastinate_jobs"
        ).fetchone() == (0,)


def test_missing_or_newer_schema_has_a_remedy(database: str) -> None:
    with pytest.raises(RuntimeError, match="news migrate"):
        asyncio.run(require_schema(database, 3))
    migrate(database)
    with psycopg.connect(database) as connection:
        assert connection.execute(
            "UPDATE alembic_version SET version_num = 'future' WHERE starts_with(version_num, 'news_') RETURNING version_num"
        ).fetchall() == [("future",)]
    with pytest.raises(RuntimeError, match="schema"):
        asyncio.run(require_schema(database, 3))


def test_discoveries_and_validators_commit_with_fetch_jobs(database: str) -> None:
    migrate(database)

    async def run() -> None:
        async with storing(database) as store:
            response = FetchResponse(FEED, b"<rss/>", 200, "v1", "yesterday")
            await asyncio.gather(
                *(
                    store.record_discoveries(FEED, response, (ITEM, ITEM), "trace")
                    for _ in range(5)
                )
            )
            later = FeedItem(ITEM.discovered_url, FEED, NOW + timedelta(hours=1))
            await store.record_discoveries(FEED, response, (later,), "other")
            assert await store.load_feed_validators(FEED) == ("v1", "yesterday")
            with psycopg.connect(database, row_factory=dict_row) as connection:
                rows = connection.execute("SELECT * FROM discoveries").fetchall()
                assert len(rows) == 1 and rows[0]["first_seen_at"] == NOW
                jobs = connection.execute("SELECT * FROM procrastinate_jobs").fetchall()
                assert len(jobs) == 1
                assert jobs[0]["queue_name"] == "article_ingestion"
                assert jobs[0]["args"] == dict(
                    url=ITEM.discovered_url,
                    feed_url=FEED,
                    first_seen_at=NOW.isoformat(),
                    traceparent="trace",
                )

    asyncio.run(run())


def test_discovery_rollback_also_rolls_back_jobs_and_validators(database: str) -> None:
    migrate(database)
    with psycopg.connect(database) as connection:
        connection.execute(
            "CREATE FUNCTION reject_fetch() RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN RAISE EXCEPTION 'injected'; END $$"
        )
        connection.execute(
            "CREATE TRIGGER reject_fetch BEFORE INSERT ON procrastinate_jobs FOR EACH ROW EXECUTE FUNCTION reject_fetch()"
        )

    async def run() -> None:
        async with storing(database) as store:
            with pytest.raises(ConnectorException) as failure:
                await store.record_discoveries(
                    FEED, FetchResponse(FEED, b"", 200, "v2", None), (ITEM,), None
                )
            assert "injected" in str(failure.value.__cause__)
            assert await store.load_feed_validators(FEED) == (None, None)
            with psycopg.connect(database) as connection:
                assert connection.execute(
                    "SELECT count(*) FROM discoveries"
                ).fetchone() == (0,)

    asyncio.run(run())


def test_article_change_detection_and_concurrent_repeated_delivery(
    database: str,
) -> None:
    migrate(database)

    async def run() -> None:
        async with storing(database) as store:
            outcomes = await asyncio.gather(
                *(store.save_article(ARTICLE, "trace") for _ in range(5))
            )
            assert outcomes.count(True) == 1
            changed = Article(
                "New title",
                "Changed",
                ARTICLE.canonical_url,
                "b" * 64,
                FEED,
                NOW + timedelta(days=1),
            )
            assert await store.save_article(changed, "new-trace")
            assert not await store.save_article(changed, None)
            earlier = Article(
                changed.title,
                changed.text,
                changed.canonical_url,
                changed.content_hash,
                FEED,
                NOW - timedelta(hours=1),
            )
            assert not await store.save_article(earlier, None)
            with psycopg.connect(database, row_factory=dict_row) as connection:
                rows = connection.execute("SELECT * FROM articles").fetchall()
                assert len(rows) == 1
                row = rows[0]
                assert (row["text"], row["content_hash"], row["first_seen_at"]) == (
                    "Changed",
                    "b" * 64,
                    NOW - timedelta(hours=1),
                )
                jobs = connection.execute(
                    "SELECT * FROM procrastinate_jobs ORDER BY id"
                ).fetchall()
                assert [job["queue_name"] for job in jobs] == [
                    "article_indexing",
                    "article_indexing",
                ]
                assert [job["args"] for job in jobs] == [
                    dict(
                        article_id=row["id"], content_hash="a" * 64, traceparent="trace"
                    ),
                    dict(
                        article_id=row["id"],
                        content_hash="b" * 64,
                        traceparent="new-trace",
                    ),
                ]
                assert {job["status"] for job in jobs} == {"todo"}

    asyncio.run(run())


def test_article_rolls_back_when_index_job_cannot_be_saved(database: str) -> None:
    migrate(database)
    with psycopg.connect(database) as connection:
        connection.execute(
            "CREATE FUNCTION reject_index() RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN RAISE EXCEPTION 'injected'; END $$"
        )
        connection.execute(
            "CREATE TRIGGER reject_index BEFORE INSERT ON procrastinate_jobs FOR EACH ROW EXECUTE FUNCTION reject_index()"
        )

    async def run() -> None:
        async with storing(database) as store:
            with pytest.raises(ConnectorException) as failure:
                await store.save_article(ARTICLE, None)
            assert "injected" in str(failure.value.__cause__)
            with psycopg.connect(database) as connection:
                assert connection.execute(
                    "SELECT count(*) FROM articles"
                ).fetchone() == (0,)

    asyncio.run(run())


def test_old_fetch_delivery_cannot_overwrite_a_later_canonical_article(
    database: str,
) -> None:
    migrate(database)

    async def run() -> None:
        async with storing(database) as store:
            second = FeedItem(
                "https://example.test/other-url", FEED, NOW + timedelta(hours=1)
            )
            await store.record_discoveries(
                FEED, FetchResponse(FEED, b"", 200, None, None), (ITEM, second), None
            )
            changed = Article(
                "Updated",
                "New text",
                ARTICLE.canonical_url,
                "b" * 64,
                FEED,
                second.first_seen_at,
            )
            assert await store.save_article(
                ARTICLE, None, discovered_url=ITEM.discovered_url
            )
            assert await store.save_article(
                changed, None, discovered_url=second.discovered_url
            )
            assert not await store.save_article(
                ARTICLE, None, discovered_url=ITEM.discovered_url
            )
            with psycopg.connect(database) as connection:
                assert connection.execute(
                    "SELECT text, first_seen_at FROM articles"
                ).fetchone() == ("New text", NOW)
                assert connection.execute(
                    "SELECT count(*) FROM procrastinate_jobs WHERE queue_name = 'article_indexing'"
                ).fetchone() == (2,)

    asyncio.run(run())


@pytest.mark.parametrize("already_stored", [False, True])
def test_overlapping_polls_preserve_the_earliest_observation(
    database: str, already_stored: bool
) -> None:
    migrate(database)

    async def run() -> None:
        async with storing(database) as store:
            response = FetchResponse(FEED, b"", 200, None, None)
            later = FeedItem(ITEM.discovered_url, FEED, NOW + timedelta(minutes=1))
            late_article = Article(
                ARTICLE.title,
                ARTICLE.text,
                ARTICLE.canonical_url,
                ARTICLE.content_hash,
                FEED,
                later.first_seen_at,
            )
            await store.record_discoveries(FEED, response, (later,), None)
            if already_stored:
                await store.save_article(
                    late_article, None, discovered_url=ITEM.discovered_url
                )
            await store.record_discoveries(FEED, response, (ITEM,), None)
            if not already_stored:
                await store.save_article(
                    late_article, None, discovered_url=ITEM.discovered_url
                )
            with psycopg.connect(database) as connection:
                assert connection.execute(
                    "SELECT first_seen_at FROM discoveries"
                ).fetchone() == (NOW,)
                assert connection.execute(
                    "SELECT first_seen_at FROM articles"
                ).fetchone() == (NOW,)
                assert connection.execute(
                    "SELECT count(*) FROM procrastinate_jobs WHERE queue_name = 'article_ingestion'"
                ).fetchone() == (1,)
                assert connection.execute(
                    "SELECT count(*) FROM procrastinate_jobs WHERE queue_name = 'article_indexing'"
                ).fetchone() == (1,)

    asyncio.run(run())


def test_poll_and_article_storage_take_locks_without_a_cycle(database: str) -> None:
    migrate(database)

    async def run() -> None:
        async with storing(database, db_timeout_seconds=5) as store:
            first = FeedItem("https://a.test/story", FEED, NOW)
            second = FeedItem("https://b.test/story", FEED, NOW)
            response = FetchResponse(FEED, b"", 200, None, None)
            await store.record_discoveries(FEED, response, (first, second), None)
            await store.save_article(ARTICLE, None, discovered_url=first.discovered_url)
            earlier = FeedItem(first.discovered_url, FEED, NOW - timedelta(minutes=1))
            changed = Article(
                "Updated", "New text", ARTICLE.canonical_url, "b" * 64, FEED, NOW
            )
            async with await psycopg.AsyncConnection.connect(
                database, autocommit=True
            ) as monitor:

                async def waiting(count: int) -> None:
                    async with asyncio.timeout(3):
                        while True:
                            row = await (
                                await monitor.execute(
                                    "SELECT count(*) FROM pg_stat_activity WHERE datname = current_database() AND wait_event_type = 'Lock'"
                                )
                            ).fetchone()
                            if row is not None and row[0] >= count:
                                return
                            await asyncio.sleep(0.01)

                async with await psycopg.AsyncConnection.connect(database) as barrier:
                    await barrier.execute("SELECT id FROM articles FOR UPDATE")
                    poll = asyncio.create_task(
                        store.record_discoveries(
                            FEED, response, (earlier, second), None
                        )
                    )
                    await waiting(1)
                    save = asyncio.create_task(
                        store.save_article(
                            changed, None, discovered_url=second.discovered_url
                        )
                    )
                    await waiting(2)
                    await barrier.commit()
                    await asyncio.gather(poll, save)
            with psycopg.connect(database) as connection:
                assert connection.execute(
                    "SELECT text, first_seen_at FROM articles"
                ).fetchone() == ("New text", earlier.first_seen_at)

    asyncio.run(run())


def test_store_reuses_a_database_session_across_calls(database: str) -> None:
    migrate(database)
    with psycopg.connect(database) as connection:
        connection.execute(
            "CREATE TABLE connection_audit (backend_pid integer NOT NULL)"
        )
        connection.execute("""CREATE FUNCTION audit_connection() RETURNS trigger LANGUAGE plpgsql AS $$
            BEGIN INSERT INTO connection_audit VALUES (pg_backend_pid()); RETURN NEW; END $$""")
        connection.execute(
            "CREATE TRIGGER audit_feeds AFTER INSERT OR UPDATE ON feeds FOR EACH ROW EXECUTE FUNCTION audit_connection()"
        )
        connection.execute(
            "CREATE TRIGGER audit_articles AFTER INSERT OR UPDATE ON articles FOR EACH ROW EXECUTE FUNCTION audit_connection()"
        )

    async def run() -> None:
        async with storing(database) as store:
            response = FetchResponse(FEED, b"", 200, "v1", None)
            await store.record_discoveries(FEED, response, (ITEM,), None)
            assert await store.load_feed_validators(FEED) == ("v1", None)
            assert await store.save_article(
                ARTICLE, None, discovered_url=ITEM.discovered_url
            )
            await store.update_feed_validators(
                FEED, FetchResponse(FEED, b"", 304, "v2", None)
            )
            assert await store.load_feed_validators(FEED) == ("v2", None)
            with psycopg.connect(database) as connection:
                assert connection.execute(
                    "SELECT count(*), count(DISTINCT backend_pid) FROM connection_audit"
                ).fetchone() == (3, 1)

    asyncio.run(run())
