# Saved HTTP responses

These small synthetic responses use the reserved `.test` domain. They exercise fetching without network access.
`article.html` is a successful HTML response. `robots.txt` covers user-agent selection, longest matches, wildcards and a longer crawl delay.
`empty.html` has no article text. It checks that an extraction failure ends its job without another download.
Tests supply HTTP headers, status codes, redirects and streamed chunks through HTTPX's mock transport.
