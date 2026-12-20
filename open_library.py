"""Fetch and normalize book metadata from the Open Library Search API."""

import json
import logging
import re
from http.client import HTTPException as HTTPProtocolError
from os import getenv
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from read_pdf import GuidePage


SEARCH_URL = "https://openlibrary.org/search.json"
WORK_KEY = re.compile(r"/works/OL[0-9]+W")
LIMIT = 5
MAX_RESPONSE_BYTES = 128 * 1024


class LibraryError(Exception):
    def __init__(self, status_code: int, message: str, headers: dict | None = None):
        super().__init__(message)
        self.status_code = status_code
        self.headers = headers


def fetch_books(title: str) -> list[dict]:
    params = urlencode({
        "title": title, "fields": "key,title,author_name,first_publish_year", "limit": LIMIT,
    })
    contact = getenv("CAMPUSDESK_OPEN_LIBRARY_CONTACT", "").strip()
    agent = f"CampusDesk ({contact})" if contact else "CampusDesk"
    request = Request(f"{SEARCH_URL}?{params}", headers={"Accept": "application/json", "User-Agent": agent})
    try:
        with urlopen(request, timeout=8) as response:
            data = response.read(MAX_RESPONSE_BYTES + 1)
    except HTTPError as error:
        retry_after = error.headers.get("Retry-After", "") if error.headers else ""
        error.close()
        logging.warning("Open Library returned HTTP %s", error.code)
        if error.code == 429:
            headers = {"Retry-After": retry_after} if retry_after.isascii() and retry_after.isdecimal() else None
            raise LibraryError(429, "Open Library is limiting requests. Wait before importing again.", headers) from error
        raise LibraryError(502, "Open Library returned an error. Try again later.") from error
    except (URLError, OSError, HTTPProtocolError) as error:
        logging.warning("Open Library request failed: %s", error)
        if isinstance(getattr(error, "reason", error), TimeoutError):
            raise LibraryError(504, "Open Library took too long to respond. Try again.") from error
        raise LibraryError(502, "CampusDesk could not reach Open Library. Try again.") from error

    try:
        if len(data) > MAX_RESPONSE_BYTES:
            raise ValueError("Response is too large.")
        payload = json.loads(data)
        if not isinstance(payload, dict) or not isinstance(payload.get("docs"), list):
            raise ValueError("Missing book list.")
    except ValueError as error:
        logging.warning("Invalid Open Library response: %s", error)
        raise LibraryError(502, "Open Library returned an unreadable response.") from error

    books = []
    seen = set()
    for item in payload["docs"][:LIMIT]:
        if not isinstance(item, dict):
            continue
        key, name = item.get("key"), item.get("title")
        if not isinstance(key, str) or not WORK_KEY.fullmatch(key) or key in seen:
            continue
        if not isinstance(name, str) or not name.strip():
            continue
        authors = item.get("author_name")
        author = ", ".join(value.strip()[:120] for value in authors[:5]
                           if isinstance(value, str) and value.strip()) if isinstance(authors, list) else ""
        year = item.get("first_publish_year")
        books.append({"key": key, "title": name.strip()[:300], "author": author or "Unknown",
                      "year": str(year) if type(year) is int else "Unknown"})
        seen.add(key)
    if not books:
        if payload["docs"]:
            logging.warning("Open Library returned no usable book records")
            raise LibraryError(502, "Open Library returned records CampusDesk could not read.")
        raise LibraryError(404, "Open Library found no books for that title.")
    return books


def book_records(data: bytes, filename: str, document_id: str | None) -> list[GuidePage]:
    return [
        GuidePage(
            filename, number,
            f"Title: {book['title']}\nAuthor: {book['author']}\nFirst published: {book['year']}",
            document_id, external_url="https://openlibrary.org" + book["key"],
        )
        for number, book in enumerate(json.loads(data), start=1)
    ]
