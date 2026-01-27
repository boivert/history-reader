# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Overview

A self-hosted EPUB reader designed for reading books alongside LLMs. Load EPUBs, read chapters, and easily copy text to your favorite LLM. Uses `uv` for dependency management (Python 3.10+).

## Commands

```bash
# Install dependencies
uv sync

# Process an EPUB into the library
uv run reader3.py <book.epub>

# Start the web server (port 8123)
uv run server.py

# Test portrait extraction from text
echo "Julius Caesar crossed the Rubicon." | uv run portraits.py
```

No test suite exists. To verify EPUB processing changes, re-process books and inspect the pickle output:
```bash
for f in *.epub; do uv run reader3.py "$f"; done
```

## Architecture

Two-phase EPUB reader with AI-powered portrait extraction (Augur).

### Phase 1: EPUB Processing (`reader3.py`)

Converts EPUB files into a pickled `Book` object stored in `*_data/` folders:
- Parses EPUB using `ebooklib`
- Extracts and sanitizes HTML content (strips scripts, styles, iframes, forms, comments)
- Rewrites image paths and extracts images to `images/`
- Builds TOC tree (supports nested structure)
- Enriches TOC with sub-headings extracted from chapter HTML (`enrich_toc_with_headings`)
- Deduplicates TOC entries by anchor and normalized title
- Outputs `book.pkl` with `Book`, `ChapterContent`, `TOCEntry` dataclasses

### Phase 2: Web Server (`server.py`)

FastAPI server serving processed books with `lru_cache(maxsize=10)` on book loading. **Requires server restart after re-processing EPUBs** since the LRU cache holds stale data.

Routes:
- `GET /` — Library view listing all `*_data/` folders
- `GET /read/{book_id}/{chapter}` — Reader with three-column layout
- `POST /api/augur` — Portrait extraction API (calls `portraits.process_text()`)
- `GET /api/copy-text/{book_id}/{file_href}` — Returns chapter/section text as JSON (supports `?anchor=` for section-level extraction)

### Augur System (`portraits.py`)

Extracts person portraits from text:
1. Sends text to Claude Haiku (`claude-haiku-4-20250414`) to extract person names
2. Fetches portraits from Wikipedia REST API (`/api/rest_v1/page/summary/`)
3. Returns JSON with image URLs, descriptions, bios, and `text_matches` for highlighting

Requires `ANTHROPIC_API_KEY` in `.env` file.

### Frontend (`templates/reader.html`)

Single-file template (~1100 lines) containing all HTML, CSS, and JavaScript. Three-column layout:
- **Left (300px)**: TOC sidebar — recursive Jinja2 macro `render_toc()`, collapsible sections, scroll spy, copy buttons
- **Center**: Chapter content (max-width 692px, centered on full viewport)
- **Right (300px)**: Augur portrait panel — desktop: floating card, mobile: full-width slide-in

Key JavaScript systems:
- **TOC scroll spy**: Tracks which heading is above viewport center, updates active TOC item. Uses `requestAnimationFrame` throttling.
- **TOC expand/collapse**: `.toc-chapter.expanded > .toc-children` with CSS `max-height` transition. `expandChapterByHref()` manages ancestor chain.
- **Augur**: 500ms scroll-stop debounce → extracts visible paragraph text → `POST /api/augur` → highlights matching names in DOM via regex
- **Copy**: Per-TOC-entry copy button fetches text via `/api/copy-text` endpoint

Responsive breakpoint at 1280px. Dark theme (#0a0a0a background).

## Data Structures

```python
Book
├── metadata: BookMetadata (title, authors, language, etc.)
├── spine: List[ChapterContent]  # Physical HTML files in reading order
├── toc: List[TOCEntry]          # Navigation tree (can have children)
└── images: Dict[str, str]       # original_path → local_path

ChapterContent
├── id, href, title
├── content: str  # Cleaned HTML
├── text: str     # Plain text (for LLM/search)
└── order: int    # Linear position

TOCEntry
├── title, href, file_href, anchor
└── children: List[TOCEntry]     # Nested sub-entries

Portrait
├── name, order, wikipedia_title, wikipedia_url
├── image_url: str | None
├── description, extract
└── text_matches: list[str]      # Exact text from source for highlighting
```

## Key Files

- `reader3.py` — EPUB parser, run once per book
- `server.py` — FastAPI routes, imports `portraits.process_text()`
- `portraits.py` — Claude + Wikipedia integration
- `templates/reader.html` — Reader UI (HTML + CSS + JS, single file)
- `templates/library.html` — Library grid view
- `.env` — Contains `ANTHROPIC_API_KEY`

## Library Management

- Books are stored in `*_data/` folders (e.g., `dracula_data/`)
- Add a book: `uv run reader3.py <book.epub>`
- Remove a book: delete its `*_data/` folder

## Template Notes

The reader uses Jinja2 templates. When passing JSON from Python to JavaScript:
- Server passes pre-serialized JSON via `json.dumps()` (e.g., `spine_map_json`)
- In templates, use backticks to avoid quote conflicts: `` JSON.parse(`{{ spine_map_json | safe }}`) ``
- Do NOT use `| tojson` on already-serialized JSON strings—it will double-encode

## TOC Implementation Notes

The TOC has several interacting systems that must stay coordinated:
- **Server-side**: `render_toc()` Jinja2 macro renders recursively, sets `has-children` class and `is_active` based on `file_href` match (not depth-restricted)
- **Client-side**: `expandChapterByHref()` expands target + ancestors, collapses unrelated branches (avoids collapse-all-then-expand to prevent flicker)
- **Scroll spy**: `updateTOCActive()` only swaps the `.active` class when the active item actually changes (no-op guard prevents animation churn)
- **Copy button**: Uses `event.stopPropagation()` to avoid interfering with link clicks
