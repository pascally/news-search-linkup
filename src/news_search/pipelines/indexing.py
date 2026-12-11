from collections.abc import Callable
from datetime import datetime

from news_search.embed.contract import Embedder
from news_search.index.contract import Index
from news_search.storage.articles import Store
from news_search.telemetry import Telemetry


class Indexing:
    def __init__(
        self,
        *,
        store: Store,
        embedder: Embedder,
        index: Index,
        telemetry: Telemetry,
        utcnow: Callable[[], datetime],
    ) -> None:
        self.store, self.embedder, self.index = store, embedder, index
        self.telemetry, self.utcnow = telemetry, utcnow

    async def index_article(self, article_id: int, expected_hash: str) -> None:
        article = await self.store.load_article_for_indexing(article_id)
        if article is None or article.content_hash != expected_hash:
            return
        if article.has_embedding:
            return
        title = "" if article.title is None else article.title
        with self.telemetry.stage("embed", article.canonical_url):
            vectors = await self.embedder.embed((title + "\n" + article.text,))
        with self.telemetry.stage("index", article.canonical_url):
            changed = await self.index.write_embedding(
                article_id, expected_hash, vectors[0]
            )
        if changed:
            self.telemetry.record_article_indexed(article.first_seen_at, self.utcnow())
