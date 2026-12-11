import argparse
import json
import re
from dataclasses import dataclass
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


@dataclass(frozen=True)
class GuidePage:
    filename: str
    number: int
    text: str

    @property
    def source(self) -> str:
        return f"{self.filename}, page {self.number}"


def keywords(text: str) -> set[str]:
    words = re.findall(r"\b\w+\b", text.casefold())
    return set(words) - COMMON_WORDS


def read_pages() -> list[GuidePage]:
    pages = []
    for path in sorted(Path(__file__).parent.glob("*.pdf")):
        for number, page in enumerate(PdfReader(path).pages, start=1):
            text = page.extract_text().strip()
            if text:
                pages.append(GuidePage(path.name, number, text))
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
        "--search", choices=("keyword", "semantic", "compare"), default="keyword",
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
            for score, page in rank_semantic(question, pages)[:3]:
                print(f"  {score:.3f}  {page.source}")
            return

        matches = rank_keywords(question, pages) if mode == "keyword" else rank_semantic(question, pages)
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
