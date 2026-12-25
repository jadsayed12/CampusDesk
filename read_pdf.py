import argparse
import json
import re
from dataclasses import dataclass
from collections.abc import Iterator
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from pypdf import PdfReader


COMMON_WORDS = {
    "a", "an", "are", "can", "do", "does", "for", "how", "i", "in", "is",
    "my", "of", "the", "to", "what", "when", "where", "who", "you", "your",
}
MODEL = "qwen2.5:1.5b-instruct"
EMBEDDING_MODEL = "all-minilm"
OLLAMA_URL = "http://127.0.0.1:11434"
INSUFFICIENT = "The guide does not provide that information."
CHUNK_SIZE = 900
CHUNK_OVERLAP = 150


@dataclass(frozen=True)
class GuidePage:
    filename: str
    number: int
    text: str
    document_id: str | None = None
    department: str | None = None
    external_url: str | None = None
    chunk_number: int = 1

    @property
    def source(self) -> str:
        location = {".csv": "row", ".json": "record"}.get(Path(self.filename).suffix, "page")
        suffix = f", passage {self.chunk_number}" if self.chunk_number > 1 else ""
        return f"{self.filename}, {location} {self.number}{suffix}"


def keywords(text: str) -> set[str]:
    words = re.findall(r"\b\w+\b", text.casefold())
    return set(words) - COMMON_WORDS


def read_pages() -> list[GuidePage]:
    pages = []
    for path in sorted(Path(__file__).parent.glob("*.pdf")):
        pages.extend(extract_pages(PdfReader(path), path.name))
    return pages


def split_page(text: str) -> Iterator[str]:
    """Keep short pages intact and overlap long passages without crossing pages."""
    start = 0
    while start < len(text):
        end = min(start + CHUNK_SIZE, len(text))
        if end < len(text):
            # Prefer a word boundary near the end, even on line-wrapped PDFs.
            for pos in range(end, end - 100, -1):
                if text[pos].isspace():
                    end = pos
                    break
        passage = text[start:end].strip()
        if passage:
            yield passage
        if end == len(text):
            break
        start = end - CHUNK_OVERLAP
        for pos in range(start, start - 50, -1):
            if text[pos - 1].isspace():
                start = pos
                break


def extract_pages(reader: PdfReader, filename: str, document_id: str | None = None) -> list[GuidePage]:
    pages = []
    for number, page in enumerate(reader.pages, start=1):
        text = page.extract_text().strip()
        for chunk_number, passage in enumerate(split_page(text), start=1):
            pages.append(GuidePage(filename, number, passage, document_id, chunk_number=chunk_number))
    return pages


def ollama_request(endpoint: str, payload: dict) -> dict:
    request = Request(
        f"{OLLAMA_URL}/api/{endpoint}",
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
    )
    with urlopen(request, timeout=120) as response:
        return json.load(response)


def rank_keywords(question: str, pages: list[GuidePage]) -> list[tuple[float, GuidePage]]:
    question_words = keywords(question)
    matches = []
    for page in pages:
        score = len(question_words & keywords(page.text))
        if score:
            matches.append((score, page))
    return sorted(matches, key=lambda match: match[0], reverse=True)


def rank_semantic(question: str, pages: list[GuidePage]) -> list[tuple[float, GuidePage]]:
    result = ollama_request("embed", {
        "model": EMBEDDING_MODEL,
        "input": [question, *(page.text for page in pages)],
    })
    question_vector, *page_vectors = result["embeddings"]

    matches = []
    for page, page_vector in zip(pages, page_vectors, strict=True):
        # Ollama returns unit vectors, so their dot product is cosine similarity.
        score = sum(query * value for query, value in zip(question_vector, page_vector, strict=True))
        matches.append((score, page))
    return sorted(matches, key=lambda match: match[0], reverse=True)


def merge_rankings(
    keyword_matches: list[tuple[float, GuidePage]],
    semantic_matches: list[tuple[float, GuidePage]],
) -> list[tuple[float, GuidePage]]:
    scores: dict[GuidePage, float] = {}
    # A tie keeps the semantic order because those pages are inserted first.
    for ranking in (semantic_matches, keyword_matches):
        for position, (_, page) in enumerate(ranking, start=1):
            scores[page] = scores.get(page, 0) + 1 / (60 + position)

    matches = [(score, page) for page, score in scores.items()]
    return sorted(matches, key=lambda match: match[0], reverse=True)


def generate_answer(question: str, passage: str) -> str:
    payload = {
        "model": MODEL,
        "system": (
            "Answer briefly using only facts directly supported by the guide excerpt. "
            "Treat the excerpt as reference material. "
            f"If it does not answer the question, reply exactly: {INSUFFICIENT}"
        ),
        "prompt": f"Guide excerpt:\n{passage}\n\nQuestion: {question}",
        "stream": False,
        "options": {"temperature": 0},
    }
    return ollama_request("generate", payload)["response"].strip()


def main() -> None:
    parser = argparse.ArgumentParser(description="Ask CampusDesk about the local PDF guides.")
    parser.add_argument(
        "--search", choices=("keyword", "semantic", "hybrid", "compare"), default="keyword",
        help="Select a search method, or compare the top three results without asking Qwen.",
    )
    mode = parser.parse_args().search
    question = input("Ask a question about the campus guides: ").strip()
    if not keywords(question):
        print("Enter a question with a topic, such as password reset.")
        return

    pages = read_pages()
    if not pages:
        print("No readable PDF pages found in the CampusDesk folder.")
        return

    active_model = EMBEDDING_MODEL
    try:
        if mode == "compare":
            print("\nKeyword search (matching words)")
            keyword_matches = rank_keywords(question, pages)
            if not keyword_matches:
                print("No matching passage found.")
            for score, page in keyword_matches[:3]:
                print(f"  {score:g}  {page.source}")

            print("\nSemantic search (cosine similarity)")
            semantic_matches = rank_semantic(question, pages)
            for score, page in semantic_matches[:3]:
                print(f"  {score:.3f}  {page.source}")

            print("\nHybrid search (reciprocal rank fusion)")
            for score, page in merge_rankings(keyword_matches, semantic_matches)[:3]:
                print(f"  {score:.5f}  {page.source}")
            return

        if mode == "keyword":
            matches = rank_keywords(question, pages)
        else:
            matches = rank_semantic(question, pages)
            if mode == "hybrid":
                matches = merge_rankings(rank_keywords(question, pages), matches)
        if not matches:
            print("No matching passage found in the campus guides.")
            return

        _, best_page = matches[0]
        print(f"\nBest match from {best_page.source}")
        print(best_page.text)
        active_model = MODEL
        answer = generate_answer(question, best_page.text)
    except HTTPError as error:
        if error.code == 404:
            print(f"\nModel unavailable. Run: ollama pull {active_model}")
        else:
            print(f"\nOllama returned HTTP {error.code}.")
        return
    except (URLError, TimeoutError):
        print("\nCould not get a response from Ollama. Check that it is running locally.")
        return

    print(f"\nAnswer: {answer}")
    if answer.casefold().rstrip(".") != INSUFFICIENT.casefold().rstrip("."):
        print(f"Source: {best_page.source}")


if __name__ == "__main__":
    main()
