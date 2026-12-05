# Article pages used by the tests

These are saved copies of real article responses. Both returned HTTP 200 on 2026-12-05 at 22:30 UTC. Tests parse them offline. Trailing whitespace was removed so the fixtures pass the diff check. Article text, navigation, footers and reader comments were kept.

| File | Source | SHA-256 of saved response |
|---|---|---|
| `nasa.html` | [Liftoff of NASA's Europa Clipper!](https://science.nasa.gov/blogs/europa-clipper/2024/10/14/liftoff-of-nasas-europa-clipper-2/) | `0e59c9e6c504cc3df89a53b43a02b50233b7e4206b32a6dcbbcbd79c2c204842` |
| `schneier.html` | [A Three-Point Plan for AI Regulation](https://www.schneier.com/blog/archives/2026/12/a-three-point-plan-for-ai-regulation.html) | `0be5f26920782b4b35d77f9b4645ce7d3c828cfabbee0e9bee5906c97a5674b1` |

The NASA test spells out the expected article text from its heading and three paragraphs. The Schneier test checks passages from the article and excludes a distinct reader comment, navigation and tags. Small synthetic inputs cover missing text and metadata URL cases.

These responses are test inputs, not a corpus for republishing articles. Their content belongs to the publishers and authors. Tests do not fetch images, scripts, links or any other resource referenced by the HTML.
