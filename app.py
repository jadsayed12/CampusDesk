from pathlib import Path
from urllib.error import HTTPError, URLError

import uvicorn
from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from read_pdf import generate_answer, rank_semantic, read_pages


ROOT = Path(__file__).resolve().parent
app = FastAPI(title="CampusDesk")


class Question(BaseModel):
    question: str = Field(max_length=500)


@app.get("/")
def home():
    return FileResponse(ROOT / "web" / "index.html", media_type="text/html")


@app.post("/ask")
def ask(body: Question):
    question = body.question.strip()
    if not question:
        raise HTTPException(422, "Enter a question about the campus guides.")

    pages = read_pages()
    if not pages:
        raise HTTPException(503, "No readable campus guides are available.")

    try:
        _, page = rank_semantic(question, pages)[0]
        answer = generate_answer(question, page.text)
    except HTTPError as error:
        if error.code == 404:
            raise HTTPException(503, "Install the two Ollama models listed in the README.") from error
        raise HTTPException(502, "Ollama could not answer the question. Try again.") from error
    except (URLError, TimeoutError) as error:
        raise HTTPException(503, "Check that Ollama is running locally, then try again.") from error

    return {
        "answer": answer,
        "source": {"filename": page.filename, "page": page.number, "excerpt": page.text},
    }


@app.get("/guides/{filename}")
def guide(filename: str):
    path = ROOT / filename
    if path not in ROOT.glob("*.pdf") or not path.is_file():
        raise HTTPException(404, "Guide not found.")
    return FileResponse(path, media_type="application/pdf")


if __name__ == "__main__":
    uvicorn.run(app, host="127.0.0.1", port=8000)
