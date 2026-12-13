"""Compare how often each search method retrieves the expected PDF page."""

from urllib.error import URLError

from read_pdf import merge_rankings, rank_keywords, rank_semantic, read_pages


QUESTIONS = [
    ("Where can I reset my password?", "campus-guide.pdf"),
    ("I forgot my login credentials", "campus-guide.pdf"),
    ("How many books can I borrow?", "library-guide.pdf"),
    ("Can my group book a room to study?", "library-guide.pdf"),
    ("Where can I add printing credit?", "printing-guide.pdf"),
    ("How do I pay to print my assignment?", "printing-guide.pdf"),
    ("How do I get a guest Wi-Fi code?", "wifi-guide.pdf"),
    ("Where do I report a lost student ID?", "student-id-guide.pdf"),
    ("Someone stole my campus card. How do I get another one?", "student-id-guide.pdf"),
    ("How do I request an official transcript?", "registrar-guide.pdf"),
]


def main() -> None:
    pages = read_pages()
    available_sources = {page.source for page in pages}
    for _, filename in QUESTIONS:
        if f"{filename}, page 1" not in available_sources:
            raise SystemExit(f"Missing evaluation source: {filename}, page 1")

    scores = {"Keyword": [0, 0], "Semantic": [0, 0], "Hybrid": [0, 0]}
    for question, filename in QUESTIONS:
        expected = f"{filename}, page 1"
        try:
            keyword_matches = rank_keywords(question, pages)
            semantic_matches = rank_semantic(question, pages)
            rankings = {
                "Keyword": keyword_matches,
                "Semantic": semantic_matches,
                "Hybrid": merge_rankings(keyword_matches, semantic_matches),
            }
        except (URLError, TimeoutError) as error:
            raise SystemExit(f"Could not run semantic search. Check Ollama and all-minilm: {error}") from error

        print(f"\n{question}\n  Expected: {expected}")
        for method, ranking in rankings.items():
            sources = [page.source for _, page in ranking[:3]]
            first = sources[0] if sources else "No match"
            scores[method][0] += first == expected
            scores[method][1] += expected in sources
            print(f"  {method}: {first}")

    total = len(QUESTIONS)
    print("\nCorrect source by rank")
    for method, (top_one, top_three) in scores.items():
        print(f"  {method}: first {top_one}/{total}, top three {top_three}/{total}")


if __name__ == "__main__":
    main()
