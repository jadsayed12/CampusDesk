import re
from collections.abc import Callable
from uuid import UUID

from read_pdf import INSUFFICIENT, MODEL, GuidePage, ollama_request, rank_semantic
from schemas import CitedAnswer, SearchPlan
from search_index import find_collection_pages
from source_readers import read_source
from services.accounts import ACCOUNTS, sessions
from services.documents import collection, department_visible, indexed_documents, single_pdf


ANSWER_PAGE_LIMIT = 4
PREREQUISITE_QUESTION = re.compile(
    r"(?:does (?P<subject>.+?) have (?:an? )?prerequisites?(?:\s*\?\s*and what (?:is it|are they))?"
    r"|what (?:is|are) the prerequisites? for (?P<course>[^?]+))[?.\s]*",
    re.IGNORECASE,
)


class NoSearchablePages(Exception):
    pass


def course_prerequisite(
    question: str, find_matches: Callable[[str, int], list[GuidePage]],
) -> tuple[str, list[GuidePage]] | None:
    match = PREREQUISITE_QUESTION.fullmatch(question)
    if not match:
        return None
    target = (match["subject"] or match["course"]).strip().casefold()
    # Compound questions still go through the general answer workflow.
    if " and " in target or "?" in target:
        return None
    records = []
    for page in find_matches(f"Course code or course name: {target}", ANSWER_PAGE_LIMIT):
        if not page.filename.endswith(".csv"):
            continue
        fields = re.fullmatch(
            r"Course code: ([^\n]+)\nCourse name: ([^\n]+)\nDepartment: [^\n]+\nPrerequisite: ([\s\S]+)",
            page.text,
        )
        if fields:
            code, name, prerequisite = fields.groups()
            if target in {code.casefold(), name.casefold()}:
                records.append((name, prerequisite, page))
    if len(records) == 1:
        name, prerequisite, page = records[0]
        answer = (
            f"{name} has no prerequisite." if prerequisite.casefold() == "none"
            else f"The prerequisite for {name} is {prerequisite}."
        )
        return answer, [page]
    return None


def search_topics(question: str) -> list[str]:
    if not re.search(r"\band\b|\?\s*\S", question, flags=re.IGNORECASE):
        return [question]

    result = ollama_request("generate", {
        "model": MODEL,
        "system": (
            "Rewrite the input into short, standalone search questions in a JSON topics array. "
            "Do not answer the questions or invent details. Split only different subjects. "
            "Keep all requests about one subject together, including time, place, and a booking reference. "
            "Resolve phrases such as 'the booking reference' by repeating the subject they refer to. "
            "Preserve requests to compare subjects as a single question. "
            "Example input: When and where is the art class, and what's the booking reference? "
            "And what are the bus hours and cafeteria rules? "
            'Example output: {"topics":["When and where is the art class, and what is its booking reference?",'
            '"What are the bus hours?","What are the cafeteria rules?"]}.'
        ),
        "prompt": question,
        "format": SearchPlan.model_json_schema(),
        "stream": False,
        "options": {"temperature": 0},
    })
    plan = SearchPlan.model_validate_json(result["response"], strict=True)
    return [topic.strip() for topic in plan.topics if topic.strip()] or [question]


def answer_from_pages(question: str, pages: list[GuidePage]) -> tuple[str, list[GuidePage]]:
    excerpts = "\n\n".join(
        f"Source {number} ({page.source}):\n{page.text[:2500]}"
        for number, page in enumerate(pages, start=1)
    )
    result = ollama_request("generate", {
        "model": MODEL,
        "system": (
            "Use the numbered sources only as evidence. Answer each part of the question briefly. "
            "Leave out facts that do not directly answer the question. "
            "Match a course by its name or code before using its prerequisite. "
            "For a matching course, 'Prerequisite: None' explicitly means there is no prerequisite. "
            "Look across the sources for each part. If a part is unsupported, say so. "
            "Return JSON with answer and source_ids. Include each source number that supports a fact in the answer. "
            f"If none of the sources answer the question, say '{INSUFFICIENT}' and use an empty source_ids list."
        ),
        "prompt": f"{excerpts}\n\nQuestion: {question}",
        "format": CitedAnswer.model_json_schema(),
        "stream": False,
        "options": {"temperature": 0, "num_ctx": 8192},
    })
    reply = CitedAnswer.model_validate_json(result["response"], strict=True)
    if any(not 1 <= number <= len(pages) for number in reply.source_ids):
        raise ValueError("Ollama returned an unknown source number.")
    cited_pages = [pages[number - 1] for number in dict.fromkeys(reply.source_ids)]
    if not cited_pages or not reply.answer.strip():
        return INSUFFICIENT, []
    return reply.answer.strip(), cited_pages


def build_answer(
    question: str, document_id: UUID | None, token: str | None, database_url: str | None,
) -> tuple[str, list[GuidePage]]:
    username = sessions.get(token)
    index_url = database_url if document_id is None else None
    if index_url:
        documents = indexed_documents(username)
        role, department = ACCOUNTS.get(username, ("guest", None))
    else:
        if document_id is not None:
            path = single_pdf(document_id, token)
            sources = [(path, path.parent.name)]
        else:
            sources = [(path, key) for path, key, _ in collection(username)]
        pages = [
            page for path, key in sources
            for page in read_source(path, key)
            if department_visible(page.department, username)
        ]

    def find_matches(topic: str, limit: int) -> list[GuidePage]:
        if index_url:
            return find_collection_pages(index_url, topic, documents, limit,
                                         department=department, is_admin=role == "admin")
        return [page for _, page in rank_semantic(topic, pages)[:limit]] if pages else []

    prerequisite_answer = course_prerequisite(question, find_matches)
    if prerequisite_answer is not None:
        return prerequisite_answer

    topics = search_topics(question)
    page_limit = ANSWER_PAGE_LIMIT if len(topics) == 1 else 2
    answers = []
    cited_pages = {}
    for topic in topics:
        matches = find_matches(topic, page_limit)
        if not matches:
            raise NoSearchablePages
        answer, citations = answer_from_pages(topic, matches)
        if len(topics) > 1 and not citations:
            answer = f"{topic.strip()}\n{answer}"
        answers.append(answer)
        for page in citations:
            cited_pages[(page.document_id, page.filename, page.number, page.chunk_number)] = page
    return "\n\n".join(answers), list(cited_pages.values())
