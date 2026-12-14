# CampusDesk

CampusDesk is a local Python assistant for six fictional campus PDF guides. It offers keyword, semantic, and hybrid search and uses a local Qwen model to answer from the selected page. The script displays the source filename and page number.

## Run on Windows

Open PowerShell in the repository folder. Python 3.15.2 was used to test this prototype. Install and open Ollama before running the commands.

```powershell
py -3.15 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
ollama pull qwen2.5:1.5b-instruct
ollama pull all-minilm
.\.venv\Scripts\python.exe .\read_pdf.py --search semantic
```

Try **Where can I reset my password?** The answer should point you to the library help desk and cite `campus-guide.pdf, page 1`.

## Open the browser demo

With both Ollama models installed, run:

```powershell
.\.venv\Scripts\python.exe .\app.py
```

Open [CampusDesk on your laptop](http://127.0.0.1:8000/). Try the password or transcript example, then click **Ask CampusDesk**. The page sends your question to the local FastAPI endpoint, which uses semantic search and Qwen. Open the linked PDF page or expand **Text sent to Qwen** to inspect the source. Press Ctrl+C in the terminal to stop the server.

### Choose a PDF

Choose a text-based PDF of up to 10 MB and 50 pages, then select how to use it:

- **Add to campus guides** saves it in the local collection so browser searches can find it alongside the sample guides, including after a server restart.
- **Ask about this PDF only** limits browser searches to the selected file. Choose **Search all campus guides** to return to the collection. Reloading the page also returns to the collection.

Both choices store the file on your laptop in the Git-ignored `uploads/` folder. Stopping the CampusDesk server with Ctrl+C deletes its single-file uploads. The next startup also clears files left after an unexpected shutdown. Collection uploads stay saved and searchable. Refreshing the browser switches to collection search without deleting the single-file uploads.

## Compare search methods

```powershell
.\.venv\Scripts\python.exe .\read_pdf.py --search compare
```

Try **I forgot my login credentials**. In the live test, keyword search found no matching page, while semantic and hybrid search ranked the password-reset guide first. Comparison mode displays up to three results from each search method. Use `--search hybrid` to generate an answer from the combined ranking or omit `--search` to use keyword search.

Hybrid search uses reciprocal rank fusion. A page at position `r` in either ranking gets `1 / (60 + r)` added to its total. A page found by both methods gets a contribution from each.

This terminal prototype searches one page at a time and computes embeddings on demand. The local model can make mistakes, so use the displayed source to check an answer.

## Retrieval evaluation

Run ten fixed questions against the six sample guides:

```powershell
.\.venv\Scripts\python.exe .\evaluate_search.py
```

Each question has an expected PDF page. The script checks whether that page ranks first or appears in the top three, using the same search functions as the app.

| Search method | Correct page first | Correct page in the top three |
| --- | ---: | ---: |
| Keyword | 8/10 | 8/10 |
| Semantic | 10/10 | 10/10 |
| Hybrid | 9/10 | 10/10 |

Keyword search missed “I forgot my login credentials.” Semantic and hybrid search both found the password-reset guide. For “Someone stole my campus card. How do I get another one?”, semantic search ranked the student ID guide first, while keyword and hybrid search put the Wi-Fi guide first. Hybrid still included the correct guide in its top three. This evaluation measures retrieval on ten answerable questions from a small fictional dataset.
