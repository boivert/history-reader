"""
Portrait extraction from book text.

Usage:
    echo "Julius Caesar crossed the Rubicon..." | uv run portraits.py
    uv run portraits.py < sample_text.txt

Requires ANTHROPIC_API_KEY in .env file or environment.
"""

import asyncio
import json
import os
import sys
from dataclasses import dataclass, asdict
from urllib.parse import quote

from dotenv import load_dotenv
import anthropic
import httpx

# Load .env file from project root
load_dotenv()


@dataclass
class Portrait:
    name: str                    # Name as extracted from text
    order: int                   # Order of first appearance
    wikipedia_title: str         # Wikipedia article title
    wikipedia_url: str           # Full Wikipedia URL
    image_url: str | None        # Wikimedia image URL
    description: str             # Short description (dates, role)
    extract: str                 # First paragraph bio
    text_matches: list[str]      # Exact text matches for highlighting


EXTRACTION_PROMPT = """Extract all named historical people from this text.
Return a JSON array with each person in order of first appearance.

For each person include:
- "name": Full name as it can be inferred (e.g., "Julius Caesar" not just "Caesar")
- "text_matches": Array of exact strings as they appear in the text (e.g., ["Caesar", "Julius Caesar"])
- "context": Brief context from the text (role, title, relationship)

Rules:
- Only include real historical people, not mythological figures (unless treated as historical)
- Do not include places, events, or groups
- If a person is mentioned multiple times, only include them once (first appearance)
- text_matches should include ALL variations of the name as they appear in the source text

Return ONLY the JSON array, no other text.

Text:
{text}"""


async def extract_names(text: str) -> list[dict]:
    """Use Claude to extract historical person names from text."""
    if not os.environ.get("ANTHROPIC_API_KEY"):
        print("Error: ANTHROPIC_API_KEY not set.", file=sys.stderr)
        print("Add it to .env file: ANTHROPIC_API_KEY=your-key-here", file=sys.stderr)
        sys.exit(1)

    client = anthropic.AsyncAnthropic()

    message = await client.messages.create(
        model="claude-haiku-4-5-20251001",
        max_tokens=1024,
        messages=[
            {"role": "user", "content": EXTRACTION_PROMPT.format(text=text)}
        ]
    )

    response_text = message.content[0].text

    # Parse JSON from response
    try:
        # Handle case where response might have markdown code blocks
        if "```" in response_text:
            # Extract JSON from code block
            start = response_text.find("[")
            end = response_text.rfind("]") + 1
            response_text = response_text[start:end]

        return json.loads(response_text)
    except json.JSONDecodeError as e:
        print(f"Error parsing Claude response: {e}", file=sys.stderr)
        print(f"Response was: {response_text}", file=sys.stderr)
        return []


async def get_wikipedia_portrait(name: str, context: str, order: int, text_matches: list[str]) -> Portrait | None:
    """Fetch portrait data from Wikipedia REST API."""

    # URL-encode the name for the API
    encoded_name = quote(name.replace(" ", "_"))
    url = f"https://en.wikipedia.org/api/rest_v1/page/summary/{encoded_name}"

    headers = {
        "User-Agent": "Augur/1.0 (https://github.com/reader4; educational project)"
    }

    async with httpx.AsyncClient(follow_redirects=True, headers=headers) as client:
        try:
            response = await client.get(url, timeout=10.0)

            if response.status_code == 404:
                return None

            response.raise_for_status()
            data = response.json()

            # Extract image URL if available
            image_url = None
            if "thumbnail" in data:
                image_url = data["thumbnail"].get("source")

            # Get the Wikipedia page URL
            wikipedia_url = data.get("content_urls", {}).get("desktop", {}).get("page", "")

            return Portrait(
                name=name,
                order=order,
                wikipedia_title=data.get("title", name),
                wikipedia_url=wikipedia_url,
                image_url=image_url,
                description=data.get("description", ""),
                extract=data.get("extract", ""),
                text_matches=text_matches
            )

        except httpx.HTTPError as e:
            print(f"Error fetching Wikipedia data for {name}: {e}", file=sys.stderr)
            return None


async def process_text(text: str) -> dict:
    """Main orchestration: extract names → fetch portraits."""

    # Step 1: Extract names using Claude
    print("Extracting names from text...", file=sys.stderr)
    extracted = await extract_names(text)

    if not extracted:
        return {"portraits": [], "not_found": []}

    print(f"Found {len(extracted)} people: {[p['name'] for p in extracted]}", file=sys.stderr)

    # Step 2: Fetch portraits from Wikipedia (in parallel)
    print("Fetching portraits from Wikipedia...", file=sys.stderr)

    tasks = [
        get_wikipedia_portrait(
            person["name"],
            person.get("context", ""),
            i + 1,
            person.get("text_matches", [person["name"]])  # Fallback to name if no matches
        )
        for i, person in enumerate(extracted)
    ]

    results = await asyncio.gather(*tasks)

    # Separate found and not found
    portraits = []
    not_found = []

    for person, result in zip(extracted, results):
        if result:
            portraits.append(asdict(result))
        else:
            not_found.append(person["name"])

    return {
        "portraits": portraits,
        "not_found": not_found
    }


async def main():
    # Read text from stdin
    if sys.stdin.isatty():
        print("Paste text and press Ctrl+D (Unix) or Ctrl+Z (Windows) when done:", file=sys.stderr)

    text = sys.stdin.read().strip()

    if not text:
        print("No text provided.", file=sys.stderr)
        sys.exit(1)

    result = await process_text(text)

    # Output JSON
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    asyncio.run(main())
