# Restart replay inputs

`feed.xml` is a synthetic RSS feed with sixteen distinct test URLs. For each URL, the replay script serves the saved NASA response from `../pages/nasa.html` after replacing its original metadata URL with that test URL. The article text stays the same. Its source and capture details are in `../pages/README.md`.

`expected.json` lists the test URLs, original metadata URL and expected SHA-256 text hash. The hash was computed from the independently specified `NASA_TEXT` in `tests/extraction_support.py`, rather than by running extraction. This small corpus tests queue recovery and duplicate handling. It is not a throughput or publisher-diversity corpus.
