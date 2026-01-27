# Architecture Review — January 2026

## Critical (Do First)

1. **API Key exposed in `.env.example`** — Contains a real `sk-ant-api03-...` key instead of a placeholder. Should be replaced and the key rotated immediately.

2. **`sys.exit(1)` in `portraits.py`** — When the API key is missing, `extract_names()` calls `sys.exit(1)`, which kills the entire web server process instead of returning a graceful error.

## High Impact, Low Complexity

3. **`httpx.AsyncClient` created per Wikipedia request** — Each portrait lookup creates a new client with its own TCP/TLS handshake. A chapter mentioning 10 people = 10 separate connections to `en.wikipedia.org`. Connection pooling would cut latency significantly.

4. **Anthropic client re-instantiated every request** — `anthropic.AsyncAnthropic()` is created fresh on every Augur call. Should be created once and reused.

5. **No error handling on `/api/augur` endpoint** — If `process_text()` throws (network error, API failure), FastAPI returns a 500 with an HTML stack trace, which breaks the client's `response.json()` parse.

## Code Consistency

6. **Duplicate image-serving routes** — `/read/{book_id}/images/` and `/book/{book_id}/images/` have identical function bodies. Should share a helper.

7. **Heading detection duplicated with divergent logic** — `server.py:_get_heading_level` and `reader3.py:is_heading_element` detect headings differently (different tag sets, different class lists). The copy-text feature may return wrong text boundaries when they disagree.

8. **`import re` inside functions** — `slugify()` and `_normalize_title()` import `re` locally instead of at module top.

## Frontend Robustness

9. **`highlightNames()` uses `innerHTML` replacement** — Regex replaces on raw HTML strings can corrupt tags if a name appears inside an attribute (e.g., `<a title="Caesar's note">Caesar</a>`). Should use `TreeWalker` to only modify text nodes.

10. **Portrait list replaces on each scroll stop** — Scrolling from paragraph A (Caesar) to B (Brutus) discards Caesar. Scrolling back triggers a fresh API call. Accumulating portraits per chapter would be more natural.

## Low Priority Cleanup

11. **`enrich_toc_with_headings` silently mutates spine content** — The name and return type suggest it only modifies the TOC, but it also rewrites `chapter.content` to inject heading IDs.

12. **Orphaned SVG files** — `arrow_left.svg`, `arrow_right.svg`, `portrait_icon.svg` in the project root are never referenced (SVGs are inlined in templates).

13. **Linear scan for chapter in `copy_text`** — Uses a loop instead of the dict-based lookup pattern used elsewhere.

## Execution Order

1. **Critical Safety** (items 1, 2) — API key placeholder, remove sys.exit
2. **Augur Reliability** (items 3, 4, 5) — Connection pooling, client reuse, error handling
3. **Code Consistency** (items 6, 7, 8) — Shared helpers, unified heading detection, imports
4. **Frontend Robustness** (items 9, 10) — TreeWalker highlights, portrait accumulation
5. **Low Priority** (items 11, 12, 13) — Naming, orphaned files, dict lookup
