"""Serve the frozen corpus as local RSS feeds and article pages."""

import argparse
import json
import logging
import re
import sqlite3
from contextlib import closing
from html import escape
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import cast
from urllib.parse import urlsplit

from scripts.prepare_corpus import FAKE_SITE_COUNT, CorpusPlan


def article_page(title: str, body: str, canonical: str) -> str:
    title, body, canonical = (escape(value) for value in (title, body, canonical))
    return f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<title>{title}</title><link rel="canonical" href="{canonical}">
</head><body><main><article><h1>{title}</h1><p>{body}</p></article></main></body></html>"""


class CorpusServer(ThreadingHTTPServer):
    def __init__(self, address: tuple[str, int], bundle: Path) -> None:
        database = bundle / "articles.sqlite"
        if not database.is_file():
            raise ValueError(f"Missing prepared corpus database: {database}")
        plan = cast(CorpusPlan, json.loads((bundle / "manifest.json").read_bytes()))
        self.database = f"{database.resolve().as_uri()}?mode=ro"
        self.bulk_count = plan["bulk_count"]
        super().__init__(address, CorpusHandler)


class CorpusHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def do_GET(self) -> None:
        path = urlsplit(self.path).path
        if path == "/robots.txt":
            self.send_text("text/plain", "User-agent: *\nAllow: /\n")
            return
        feed = re.fullmatch(r"/feeds/([0-9])\.xml", path)
        page = re.fullmatch(r"/articles/([0-9]{1,6})", path)
        server = cast(CorpusServer, self.server)
        with closing(sqlite3.connect(server.database, uri=True)) as connection:
            if feed is not None and int(feed[1]) < FAKE_SITE_COUNT:
                self.feed(connection, int(feed[1]), server.bulk_count)
                return
            if page is not None:
                self.article(connection, int(page[1]))
                return
        self.send_error(404)

    def feed(self, connection: sqlite3.Connection, lane: int, bulk_count: int) -> None:
        rows = connection.execute(
            "SELECT fetch_url, title FROM articles WHERE lane = ? AND id <= ? ORDER BY id",
            (lane, bulk_count),
        )
        items = "".join(
            f"<item><title>{escape(title)}</title><link>{escape(url)}</link></item>"
            for url, title in rows
        )
        feed = f"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0"><channel><title>Newswire replay {lane}</title>
<link>http://corpus-{lane}:8080/feeds/{lane}.xml</link><description>Saved news</description>
{items}</channel></rss>
"""
        self.send_text("application/rss+xml", feed)

    def article(self, connection: sqlite3.Connection, article_id: int) -> None:
        row = connection.execute(
            "SELECT title, body, canonical_url FROM articles WHERE id = ?",
            (article_id,),
        ).fetchone()
        if row is None:
            self.send_error(404)
            return
        title, body, canonical = row
        self.send_text("text/html", article_page(title, body, canonical))

    def send_text(self, media_type: str, text: str) -> None:
        content = text.encode()
        self.send_response(200)
        self.send_header("Content-Type", f"{media_type}; charset=utf-8")
        self.send_header("Content-Length", str(len(content)))
        self.end_headers()
        self.wfile.write(content)

    def log_message(self, format: str, *args: object) -> None:
        logging.getLogger(__name__).debug(format, *args)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("bundle", type=Path, help="Directory from prepare_corpus")
    parser.add_argument("--host", default="127.0.0.1", help="Listen on this address")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    with CorpusServer((args.host, 8080), args.bundle) as server:
        logging.getLogger(__name__).info(
            "Serving frozen corpus on %s:8080 across %s RSS feeds",
            args.host,
            FAKE_SITE_COUNT,
        )
        server.serve_forever()


if __name__ == "__main__":
    main()
