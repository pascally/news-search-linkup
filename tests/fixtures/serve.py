"""Serve the saved replay corpus to container checks without publisher traffic."""

import json
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import urlsplit

FIXTURES = Path(__file__).resolve().parent


class SavedResponses(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        origin = "http://fixtures:8000"
        path = urlsplit(self.path).path
        if path == "/robots.txt":
            content = b"User-agent: *\nAllow: /\n"
            content_type = "text/plain"
        elif path == "/feed":
            content = (
                (FIXTURES / "replay/feed.xml")
                .read_bytes()
                .replace(b"https://replay.test", origin.encode())
            )
            content_type = "application/rss+xml"
        else:
            original = json.loads((FIXTURES / "replay/expected.json").read_text())[
                "original_url"
            ]
            content = (
                (FIXTURES / "pages/nasa.html")
                .read_bytes()
                .replace(original.encode(), (origin + path).encode())
            )
            content_type = "text/html"
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.end_headers()
        self.wfile.write(content)


if __name__ == "__main__":
    HTTPServer(("0.0.0.0", 8000), SavedResponses).serve_forever()
