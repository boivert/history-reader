import json
import os
import pickle
from functools import lru_cache
from typing import Optional

from bs4 import BeautifulSoup, NavigableString
from fastapi import FastAPI, Request, HTTPException
from fastapi.responses import HTMLResponse, FileResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from reader3 import Book, BookMetadata, ChapterContent, TOCEntry
from portraits import process_text

app = FastAPI()
templates = Jinja2Templates(directory="templates")

# Where are the book folders located?
BOOKS_DIR = "."

@lru_cache(maxsize=10)
def load_book_cached(folder_name: str) -> Optional[Book]:
    """
    Loads the book from the pickle file.
    Cached so we don't re-read the disk on every click.
    """
    file_path = os.path.join(BOOKS_DIR, folder_name, "book.pkl")
    if not os.path.exists(file_path):
        return None

    try:
        with open(file_path, "rb") as f:
            book = pickle.load(f)
        return book
    except Exception as e:
        print(f"Error loading book {folder_name}: {e}")
        return None

@app.get("/", response_class=HTMLResponse)
async def library_view(request: Request):
    """Lists all available processed books."""
    books = []

    # Scan directory for folders ending in '_data' that have a book.pkl
    if os.path.exists(BOOKS_DIR):
        for item in os.listdir(BOOKS_DIR):
            if item.endswith("_data") and os.path.isdir(item):
                # Try to load it to get the title
                book = load_book_cached(item)
                if book:
                    # Build cover URL if available
                    cover_url = None
                    if hasattr(book.metadata, 'cover_image') and book.metadata.cover_image:
                        cover_url = f"/book/{item}/{book.metadata.cover_image}"
                    books.append({
                        "id": item,
                        "title": book.metadata.title,
                        "author": ", ".join(book.metadata.authors),
                        "chapters": len(book.spine),
                        "cover": cover_url
                    })

    return templates.TemplateResponse("library.html", {"request": request, "books": books})

@app.get("/read/{book_id}")
async def redirect_to_first_chapter(book_id: str):
    """Helper to just go to chapter 0."""
    return RedirectResponse(url=f"/read/{book_id}/0")

@app.get("/read/{book_id}/{chapter_index}", response_class=HTMLResponse)
async def read_chapter(request: Request, book_id: str, chapter_index: int):
    """The main reader interface."""
    book = load_book_cached(book_id)
    if not book:
        raise HTTPException(status_code=404, detail="Book not found")

    if chapter_index < 0 or chapter_index >= len(book.spine):
        raise HTTPException(status_code=404, detail="Chapter not found")

    current_chapter = book.spine[chapter_index]

    # Calculate Prev/Next links
    prev_idx = chapter_index - 1 if chapter_index > 0 else None
    next_idx = chapter_index + 1 if chapter_index < len(book.spine) - 1 else None

    # Create spine map for TOC navigation (avoids Jinja2 in JS)
    spine_map = {ch.href: ch.order for ch in book.spine}

    # Pre-serialize page data as JSON to avoid Jinja2 HTML-escaping issues
    # (e.g. apostrophes in book titles becoming &#39;)
    page_data_json = json.dumps({
        "spineMap": spine_map,
        "chapterIndex": chapter_index,
        "chapterHref": current_chapter.href,
        "bookId": book_id,
    })

    return templates.TemplateResponse("reader.html", {
        "request": request,
        "book": book,
        "current_chapter": current_chapter,
        "chapter_index": chapter_index,
        "book_id": book_id,
        "prev_idx": prev_idx,
        "next_idx": next_idx,
        "page_data_json": page_data_json,
    })

@app.get("/read/{book_id}/images/{image_name}")
async def serve_image(book_id: str, image_name: str):
    """
    Serves images specifically for a book.
    The HTML contains <img src="images/pic.jpg">.
    The browser resolves this to /read/{book_id}/images/pic.jpg.
    """
    # Security check: ensure book_id is clean
    safe_book_id = os.path.basename(book_id)
    safe_image_name = os.path.basename(image_name)

    img_path = os.path.join(BOOKS_DIR, safe_book_id, "images", safe_image_name)

    if not os.path.exists(img_path):
        raise HTTPException(status_code=404, detail="Image not found")

    return FileResponse(img_path)


@app.get("/book/{book_id}/images/{image_name}")
async def serve_book_image(book_id: str, image_name: str):
    """Serves book images (covers) for library view."""
    safe_book_id = os.path.basename(book_id)
    safe_image_name = os.path.basename(image_name)

    img_path = os.path.join(BOOKS_DIR, safe_book_id, "images", safe_image_name)

    if not os.path.exists(img_path):
        raise HTTPException(status_code=404, detail="Image not found")

    return FileResponse(img_path)


@app.post("/api/augur")
async def augur_extract(request: Request):
    """Extract portraits from text using Augur."""
    body = await request.json()
    text = body.get("text", "")

    if not text.strip():
        return {"portraits": [], "not_found": []}

    result = await process_text(text)
    return result


def _get_heading_level(el) -> Optional[int]:
    """Return 1-4 for h1-h4, 2 for <p> tags with heading-like classes, None otherwise."""
    if el.name in ('h1', 'h2', 'h3', 'h4'):
        return int(el.name[1])
    if el.name == 'p':
        classes = ' '.join(el.get('class', []))
        if any(kw in classes.lower() for kw in ('chap', 'level', 'subhead', 'section')):
            return 2
    return None


def extract_section_text(html: str, anchor: str) -> Optional[str]:
    """Extract text from anchor element through all siblings until next same-or-higher-level heading."""
    soup = BeautifulSoup(html, 'html.parser')
    target = soup.find(id=anchor)
    if not target:
        return None

    # Determine the heading level of the anchor element
    level = _get_heading_level(target)
    if level is None:
        level = 2  # Default assumption

    # Collect text: start with the anchor element itself, then siblings
    texts = [target.get_text(separator=' ', strip=True)]

    for sibling in target.next_siblings:
        if isinstance(sibling, NavigableString):
            text = sibling.strip()
            if text:
                texts.append(text)
            continue
        sibling_level = _get_heading_level(sibling)
        if sibling_level is not None and sibling_level <= level:
            break
        texts.append(sibling.get_text(separator=' ', strip=True))

    return '\n\n'.join(t for t in texts if t)


@app.get("/api/copy-text/{book_id}/{file_href:path}")
async def copy_text(book_id: str, file_href: str, anchor: Optional[str] = None):
    """Return plain text for a chapter or section within a chapter."""
    book = load_book_cached(book_id)
    if not book:
        raise HTTPException(status_code=404, detail="Book not found")

    # Find the chapter matching file_href
    chapter = None
    for ch in book.spine:
        if ch.href == file_href:
            chapter = ch
            break

    if not chapter:
        raise HTTPException(status_code=404, detail="Chapter not found")

    if not anchor:
        return {"text": chapter.text}

    section_text = extract_section_text(chapter.content, anchor)
    if section_text is None:
        raise HTTPException(status_code=404, detail="Anchor not found")

    return {"text": section_text}


if __name__ == "__main__":
    import uvicorn
    print("Starting server at http://127.0.0.1:8123")
    uvicorn.run(app, host="127.0.0.1", port=8123)
