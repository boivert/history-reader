"""
Parses an EPUB file into a structured object that can be used to serve the book via a web interface.
"""

import os
import pickle
import shutil
from dataclasses import dataclass, field
from typing import List, Dict, Optional, Any
from datetime import datetime
from urllib.parse import unquote

import ebooklib
from ebooklib import epub
from bs4 import BeautifulSoup, Comment

# --- Data structures ---

@dataclass
class ChapterContent:
    """
    Represents a physical file in the EPUB (Spine Item).
    A single file might contain multiple logical chapters (TOC entries).
    """
    id: str           # Internal ID (e.g., 'item_1')
    href: str         # Filename (e.g., 'part01.html')
    title: str        # Best guess title from file
    content: str      # Cleaned HTML with rewritten image paths
    text: str         # Plain text for search/LLM context
    order: int        # Linear reading order


@dataclass
class TOCEntry:
    """Represents a logical entry in the navigation sidebar."""
    title: str
    href: str         # original href (e.g., 'part01.html#chapter1')
    file_href: str    # just the filename (e.g., 'part01.html')
    anchor: str       # just the anchor (e.g., 'chapter1'), empty if none
    children: List['TOCEntry'] = field(default_factory=list)


@dataclass
class BookMetadata:
    """Metadata"""
    title: str
    language: str
    authors: List[str] = field(default_factory=list)
    description: Optional[str] = None
    publisher: Optional[str] = None
    date: Optional[str] = None
    identifiers: List[str] = field(default_factory=list)
    subjects: List[str] = field(default_factory=list)
    cover_image: Optional[str] = None  # Relative path to cover image


@dataclass
class Book:
    """The Master Object to be pickled."""
    metadata: BookMetadata
    spine: List[ChapterContent]  # The actual content (linear files)
    toc: List[TOCEntry]          # The navigation tree
    images: Dict[str, str]       # Map: original_path -> local_path

    # Meta info
    source_file: str
    processed_at: str
    version: str = "3.0"


# --- Utilities ---

def clean_html_content(soup: BeautifulSoup) -> BeautifulSoup:

    # Remove dangerous/useless tags
    for tag in soup(['script', 'style', 'iframe', 'video', 'nav', 'form', 'button']):
        tag.decompose()

    # Remove HTML comments
    for comment in soup.find_all(string=lambda text: isinstance(text, Comment)):
        comment.extract()

    # Remove input tags
    for tag in soup.find_all('input'):
        tag.decompose()

    return soup


def extract_plain_text(soup: BeautifulSoup) -> str:
    """Extract clean text for LLM/Search usage."""
    text = soup.get_text(separator=' ')
    # Collapse whitespace
    return ' '.join(text.split())


def parse_toc_recursive(toc_list, depth=0) -> List[TOCEntry]:
    """
    Recursively parses the TOC structure from ebooklib.
    """
    result = []

    for item in toc_list:
        # ebooklib TOC items are either `Link` objects or tuples (Section, [Children])
        if isinstance(item, tuple):
            section, children = item
            entry = TOCEntry(
                title=section.title,
                href=section.href,
                file_href=section.href.split('#')[0],
                anchor=section.href.split('#')[1] if '#' in section.href else "",
                children=parse_toc_recursive(children, depth + 1)
            )
            result.append(entry)
        elif isinstance(item, epub.Link):
            entry = TOCEntry(
                title=item.title,
                href=item.href,
                file_href=item.href.split('#')[0],
                anchor=item.href.split('#')[1] if '#' in item.href else ""
            )
            result.append(entry)
        # Note: ebooklib sometimes returns direct Section objects without children
        elif isinstance(item, epub.Section):
             entry = TOCEntry(
                title=item.title,
                href=item.href,
                file_href=item.href.split('#')[0],
                anchor=item.href.split('#')[1] if '#' in item.href else ""
            )
             result.append(entry)

    return result


def get_fallback_toc(book_obj) -> List[TOCEntry]:
    """
    If TOC is missing, build a flat one from the Spine.
    """
    toc = []
    for item in book_obj.get_items():
        if item.get_type() == ebooklib.ITEM_DOCUMENT:
            name = item.get_name()
            # Try to guess a title from the content or ID
            title = item.get_name().replace('.html', '').replace('.xhtml', '').replace('_', ' ').title()
            toc.append(TOCEntry(title=title, href=name, file_href=name, anchor=""))
    return toc


def slugify(text: str) -> str:
    """Convert text to a URL-safe slug for use as anchor ID."""
    import re
    # Lowercase and replace spaces with hyphens
    slug = text.lower().strip()
    # Remove special characters except hyphens and alphanumerics
    slug = re.sub(r'[^\w\s-]', '', slug)
    # Replace whitespace with hyphens
    slug = re.sub(r'[\s_]+', '-', slug)
    # Remove multiple consecutive hyphens
    slug = re.sub(r'-+', '-', slug)
    return slug.strip('-')


def extract_headings_from_html(soup: BeautifulSoup, file_href: str) -> tuple:
    """
    Extract headings from HTML and ensure they have IDs.
    Returns (modified_soup, list_of_TOCEntry_children).

    Looks for:
    - Standard h2, h3, h4 tags
    - Styled paragraphs with heading-like classes (level, subhead, section, etc.)

    Creates a flat list of sub-entries (all as direct children).
    """
    children = []
    seen_ids = set()

    # Common EPUB heading class patterns
    heading_classes = ['level', 'subhead', 'section', 'subtitle', 'head', 'heading',
                       'h2', 'h3', 'subheading', 'part-title', 'section-title']

    def is_heading_element(el):
        """Check if element is a heading (h2-h4 or styled paragraph)."""
        if el.name in ['h2', 'h3', 'h4']:
            return True
        if el.name == 'p':
            classes = el.get('class', [])
            if isinstance(classes, str):
                classes = [classes]
            for cls in classes:
                cls_lower = cls.lower()
                for pattern in heading_classes:
                    if pattern in cls_lower:
                        return True
        return False

    # Find all potential headings in document order
    headings = []
    for el in soup.find_all(['h2', 'h3', 'h4', 'p']):
        if is_heading_element(el):
            headings.append(el)

    for heading in headings:
        text = heading.get_text(strip=True)
        # Skip empty, very short, or very long texts (probably not headings)
        if not text or len(text) < 2 or len(text) > 100:
            continue

        # Skip if it looks like body text (contains common sentence endings)
        if text.endswith('.') and len(text) > 50:
            continue

        # Ensure heading has an ID for anchor linking
        heading_id = heading.get('id')
        if not heading_id:
            heading_id = slugify(text)
            # Ensure uniqueness
            base_id = heading_id
            counter = 1
            while heading_id in seen_ids or not heading_id:
                heading_id = f"{base_id or 'section'}-{counter}"
                counter += 1
            heading['id'] = heading_id

        seen_ids.add(heading_id)

        # Create TOC entry (flat structure - all as direct children)
        entry = TOCEntry(
            title=text,
            href=f"{file_href}#{heading_id}",
            file_href=file_href,
            anchor=heading_id
        )
        children.append(entry)

    return soup, children


def _normalize_title(title: str) -> str:
    """Normalize a title for duplicate comparison by stripping numbering, prefixes, and punctuation."""
    import re
    t = title.strip()
    # Remove leading "Part One:", "Part Two:", etc.
    t = re.sub(r'^part\s+\w+\s*:\s*', '', t, flags=re.IGNORECASE)
    # Remove leading chapter numbers like "1.", "1 ", "12."
    t = re.sub(r'^\d+[\.\s]\s*', '', t)
    # Remove punctuation, collapse whitespace, lowercase
    t = re.sub(r'[^\w\s]', '', t)
    t = re.sub(r'\s+', ' ', t).strip().lower()
    return t


def enrich_toc_with_headings(toc: List[TOCEntry], spine: List[ChapterContent]) -> List[TOCEntry]:
    """
    Enrich TOC entries with sub-entries extracted from chapter headings.
    Also updates spine content with heading IDs.
    """
    # Build a map of file_href -> spine chapter
    href_to_chapter = {ch.href: ch for ch in spine}

    # Track which file_hrefs we've already processed to avoid duplicates
    processed_files = set()

    def process_entry(entry):
        # Only process each file once, and only if it's a real chapter (not a heading-based entry)
        if entry.file_href in href_to_chapter and entry.file_href not in processed_files:
            # Only process if this entry has no anchor (it's a chapter-level entry, not a sub-heading)
            if not entry.anchor:
                processed_files.add(entry.file_href)
                chapter = href_to_chapter[entry.file_href]
                soup = BeautifulSoup(chapter.content, 'html.parser')

                # Extract headings and add IDs
                soup, heading_children = extract_headings_from_html(soup, entry.file_href)

                # Update chapter content with new IDs
                body = soup.find('body')
                if body:
                    chapter.content = "".join([str(x) for x in body.contents])
                else:
                    chapter.content = str(soup)

                # Add heading children to this TOC entry
                if heading_children:
                    existing_anchors = {c.anchor for c in entry.children if c.anchor}
                    parent_norm = _normalize_title(entry.title or '')
                    new_children = [
                        h for h in heading_children
                        if h.anchor not in existing_anchors
                        and _normalize_title(h.title or '') != parent_norm
                    ]
                    entry.children.extend(new_children)

        # Recursively process original children (those without anchors from our extraction)
        for child in entry.children:
            if not child.anchor:  # Only process chapter-level entries, not extracted headings
                process_entry(child)

    for entry in toc:
        process_entry(entry)

    return toc


def extract_metadata_robust(book_obj) -> BookMetadata:
    """
    Extracts metadata handling both single and list values.
    """
    def get_list(key):
        data = book_obj.get_metadata('DC', key)
        return [x[0] for x in data] if data else []

    def get_one(key):
        data = book_obj.get_metadata('DC', key)
        return data[0][0] if data else None

    return BookMetadata(
        title=get_one('title') or "Untitled",
        language=get_one('language') or "en",
        authors=get_list('creator'),
        description=get_one('description'),
        publisher=get_one('publisher'),
        date=get_one('date'),
        identifiers=get_list('identifier'),
        subjects=get_list('subject')
    )


# --- Main Conversion Logic ---

def process_epub(epub_path: str, output_dir: str) -> Book:

    # 1. Load Book
    print(f"Loading {epub_path}...")
    book = epub.read_epub(epub_path)

    # 2. Extract Metadata
    metadata = extract_metadata_robust(book)

    # 3. Prepare Output Directories
    if os.path.exists(output_dir):
        shutil.rmtree(output_dir)
    images_dir = os.path.join(output_dir, 'images')
    os.makedirs(images_dir, exist_ok=True)

    # 4. Extract Images & Build Map
    print("Extracting images...")
    image_map = {} # Key: internal_path, Value: local_relative_path
    cover_image_path = None

    # Try to find cover image from metadata
    cover_id = None
    cover_meta = book.get_metadata('OPF', 'cover')
    if cover_meta:
        cover_id = cover_meta[0][0] if cover_meta[0] else None

    for item in book.get_items():
        if item.get_type() == ebooklib.ITEM_IMAGE or item.get_type() == ebooklib.ITEM_COVER:
            # Normalize filename
            original_fname = os.path.basename(item.get_name())
            # Sanitize filename for OS
            safe_fname = "".join([c for c in original_fname if c.isalpha() or c.isdigit() or c in '._-']).strip()

            # Save to disk
            local_path = os.path.join(images_dir, safe_fname)
            with open(local_path, 'wb') as f:
                f.write(item.get_content())

            # Map keys: We try both the full internal path and just the basename
            # to be robust against messy HTML src attributes
            rel_path = f"images/{safe_fname}"
            image_map[item.get_name()] = rel_path
            image_map[original_fname] = rel_path

            # Check if this is the cover image
            if item.get_type() == ebooklib.ITEM_COVER:
                cover_image_path = rel_path
            elif cover_id and item.get_id() == cover_id:
                cover_image_path = rel_path
            elif not cover_image_path and 'cover' in original_fname.lower():
                cover_image_path = rel_path

    # 5. Process TOC
    print("Parsing Table of Contents...")
    toc_structure = parse_toc_recursive(book.toc)
    if not toc_structure:
        print("Warning: Empty TOC, building fallback from Spine...")
        toc_structure = get_fallback_toc(book)

    # 6. Process Content (Spine-based to preserve HTML validity)
    print("Processing chapters...")
    spine_chapters = []

    # We iterate over the spine (linear reading order)
    for i, spine_item in enumerate(book.spine):
        item_id, linear = spine_item
        item = book.get_item_with_id(item_id)

        if not item:
            continue

        if item.get_type() == ebooklib.ITEM_DOCUMENT:
            # Raw content
            raw_content = item.get_content().decode('utf-8', errors='ignore')
            soup = BeautifulSoup(raw_content, 'html.parser')

            # A. Fix Images
            for img in soup.find_all('img'):
                src = img.get('src', '')
                if not src: continue

                # Decode URL (part01/image%201.jpg -> part01/image 1.jpg)
                src_decoded = unquote(src)
                filename = os.path.basename(src_decoded)

                # Try to find in map
                if src_decoded in image_map:
                    img['src'] = image_map[src_decoded]
                elif filename in image_map:
                    img['src'] = image_map[filename]

            # B. Clean HTML
            soup = clean_html_content(soup)

            # C. Extract Body Content only
            body = soup.find('body')
            if body:
                # Extract inner HTML of body
                final_html = "".join([str(x) for x in body.contents])
            else:
                final_html = str(soup)

            # D. Create Object
            chapter = ChapterContent(
                id=item_id,
                href=item.get_name(), # Important: This links TOC to Content
                title=f"Section {i+1}", # Fallback, real titles come from TOC
                content=final_html,
                text=extract_plain_text(soup),
                order=i
            )
            spine_chapters.append(chapter)

    # 7. Enrich TOC with headings from content
    print("Extracting sub-chapter headings...")
    toc_structure = enrich_toc_with_headings(toc_structure, spine_chapters)

    # 8. Final Assembly
    metadata.cover_image = cover_image_path
    final_book = Book(
        metadata=metadata,
        spine=spine_chapters,
        toc=toc_structure,
        images=image_map,
        source_file=os.path.basename(epub_path),
        processed_at=datetime.now().isoformat()
    )

    return final_book


def save_to_pickle(book: Book, output_dir: str):
    p_path = os.path.join(output_dir, 'book.pkl')
    with open(p_path, 'wb') as f:
        pickle.dump(book, f)
    print(f"Saved structured data to {p_path}")


# --- CLI ---

if __name__ == "__main__":

    import sys
    if len(sys.argv) < 2:
        print("Usage: python reader3.py <file.epub>")
        sys.exit(1)

    epub_file = sys.argv[1]
    assert os.path.exists(epub_file), "File not found."
    out_dir = os.path.splitext(epub_file)[0] + "_data"

    book_obj = process_epub(epub_file, out_dir)
    save_to_pickle(book_obj, out_dir)
    print("\n--- Summary ---")
    print(f"Title: {book_obj.metadata.title}")
    print(f"Authors: {', '.join(book_obj.metadata.authors)}")
    print(f"Physical Files (Spine): {len(book_obj.spine)}")
    print(f"TOC Root Items: {len(book_obj.toc)}")
    print(f"Images extracted: {len(book_obj.images)}")
