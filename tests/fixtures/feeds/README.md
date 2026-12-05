# Feed responses used by the tests

These are saved responses from public feeds. Tests read these files without network access.

| File | Source | Captured in UTC | Format | Entries |
|---|---|---|---|---|
| `bbc-world.xml` | https://feeds.bbci.co.uk/news/world/rss.xml | 2026-12-05 15:54 | RSS | 28 |
| `register-headlines.xml` | https://www.theregister.com/headlines.atom | 2026-12-05 15:54 | RSS, despite the URL suffix | 50 |
| `npr-news.xml` | https://feeds.npr.org/1001/rss.xml | 2026-12-05 15:54 | RSS | 10 |
| `schneier.xml` | https://www.schneier.com/feed/atom/ | 2026-12-05 15:57 | Atom | 10 |

The BBC response is unchanged. Full article bodies were removed from the Register and NPR responses by dropping their `content:encoded` elements. The Schneier response was trimmed by dropping its `content` elements. Its trailing whitespace was also removed. Every entry, link, title, date and summary was kept. `expected-urls.json` is unchanged.

These files are test inputs, not a corpus for republishing articles. Their content belongs to the publishers.

`expected-urls.json` lists every article URL in these responses. The lists were read from the XML with Python's standard-library XML parser, independently of the parser under test.

The other files are small synthetic responses:

- `two-entries.xml` has two valid links and an old publication date. It checks that discovery uses the caller's time.
- `empty.xml` is a valid feed without articles.
- `flagged-recovered.xml` has an unescaped `&`, two usable links, a missing link and an FTP link. It checks recovery and the combined warning.
- `flagged-empty.html` is an unfinished HTML error page. It checks that a response with no usable entries warns and returns no items.
