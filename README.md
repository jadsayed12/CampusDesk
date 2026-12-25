# CampusDesk

CampusDesk is a local university document assistant. Its browser app searches PDF guides, course records, and imported Open Library book metadata and uses Qwen to answer with clickable citations. The terminal demo compares keyword, semantic, and hybrid search on six fictional guides.

## Project layout

- `app.py` starts FastAPI, registers the routes, and handles startup and shutdown.
- `routes.py` receives browser requests and returns JSON responses or files.
- `schemas.py` defines the fields accepted by the API and the structured replies expected from Ollama.
- `services/` holds account sessions, document storage and permissions, and the answer workflow.
- `course_catalog.py` validates CSV catalogs and turns course rows into searchable passages.
- `open_library.py` fetches public book metadata and turns it into searchable book records.
- `source_readers.py` selects a PDF, CSV, or Open Library reader for each saved file.
- `db/schema.sql`, `search_index.py`, and `index_worker.py` define the database tables, query the saved index, and process queued collection files.
- `web/index.html` is the browser interface. `read_pdf.py` remains the terminal demo and provides shared PDF and search helpers.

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

Open [CampusDesk on your laptop](http://127.0.0.1:8000/). Try asking where to reset your campus password and how to request an official transcript. The local FastAPI endpoint retrieves up to four passages using semantic search and asks Qwen to answer using the supplied text. Each citation links to its PDF page. Expand **Read cited excerpts** to inspect the evidence. Press Ctrl+C in the terminal to stop the server.

### Long PDF pages

CampusDesk splits each PDF page into passages of up to 900 characters with roughly 150 characters of overlap. It prefers word boundaries and keeps the original page number. A match near the bottom of a long page can therefore reach Qwen even when the start of the page is irrelevant. Short pages, CSV rows and Open Library records remain individual search units.

For an existing PostgreSQL installation, stop the app and worker, rerun the schema command below, then restart both. The schema preserves existing rows. On startup the app queues PDFs for reindexing because their revision now includes the chunking settings. Wait for **Ready**. Single-use PDFs use the same splitting logic directly.

Run `python -m unittest discover -s tests` to check passage boundaries and citations without Ollama or Docker.

For compound questions, Qwen proposes up to four standalone search questions. CampusDesk searches each one and combines the answers and citations. This helps carry the subject across a follow-up such as “what’s the booking reference?”

### Choose a PDF

Choose a text-based PDF of up to 10 MB and 50 pages, then select how to use it:

- **Add to campus guides** is available to the admin. Set a title and choose **Everyone**, **Engineering only**, or **Medicine only**. The PDF and its JSON metadata remain available after restart.
- **Ask about this PDF only** limits browser searches to the selected file. Choose **Search all campus guides** to return to the collection. Reloading the page also returns to the collection.

Both choices store the file on your laptop in the Git-ignored `uploads/` folder. Stopping the CampusDesk server with Ctrl+C deletes its single-file uploads. The next startup also clears files left after an unexpected shutdown. Collection uploads stay saved and searchable. Refreshing the browser switches to collection search without deleting the single-file uploads.

### Import a CSV course catalog

Sign in as `admin`, select [the fictional sample catalog](examples/course-catalog.csv), and click **Add to campus guides**. A UTF-8 catalog must have the four headers `course_code`, `course_name`, `department`, and `prerequisite`. Use unique course codes, **Engineering** or **Medicine**, and `None` for a course with no prerequisite. A catalog can hold up to 100 courses.

Each row becomes its own searchable passage. Engineering students can access Engineering rows, Medicine students can access Medicine rows, and admins can access every row. Guests can use public PDF guides. Course citations open the specific row in the browser.

If you use PostgreSQL, rerun the schema command below after updating CampusDesk. Restart the app and worker, then wait for **Ready** before asking **What is the prerequisite for ENG-204?** As Engineering, expect **ENG-102 (Statics)** with a link to row 2. The same row link returns 404 as Medicine.

### Collection and demo accounts

The Collection panel lists the PDFs the current browser account can search and links to each file. Guests and all accounts can open public guides. Engineering and medicine students can also open documents restricted to their department. The admin can see all collection documents and add new ones. Collection uploads and their metadata are saved in `uploads/catalog/`. Single-use PDFs are kept in `uploads/single/` and scoped to the browser session that uploaded them.

The server terminal prints a fresh password for each local demo account on startup (`admin`, `engineering`, and `medicine`). Use them to sign in through the Collection panel. Sessions reset when the server stops. To demonstrate permissions, upload a PDF as admin with **Engineering only**, then compare the list, search, and PDF link as each student. Access is checked server-side before ranking and again when opening a document.

### Delete a collection item

Sign in as `admin`, select **Delete** beside an uploaded PDF, CSV catalog, or Open Library import, and confirm. CampusDesk removes the saved file, its index entries, and its indexing job. Built-in sample guides stay available.

### Import books from Open Library

Sign in as `admin`, enter a title such as **Pride and Prejudice** under **Import from Open Library**, and click **Import books**. The [public Search API](https://openlibrary.org/dev/docs/api/search) requires no API key, subscription, or payment details. CampusDesk saves up to five results with a title, author, first publication year, and original record link. An internet connection is required for import. Questions use the saved snapshot, and everyone can search the imported book metadata.

If using PostgreSQL, wait for **Ready** before asking **Who wrote Pride and Prejudice?** The citation opens the saved record, where you can follow the original Open Library link. Each successful import adds a snapshot to the collection.

The import reports **404** for no matches, **429** when Open Library rate limits requests, **504** for a timeout, and **502** when Open Library is unavailable or returns invalid data. The app makes one request per import. For regular use, set `CAMPUSDESK_OPEN_LIBRARY_CONTACT` to your contact email in the app terminal to identify the requests, as described in the [Open Library API guidelines](https://openlibrary.org/developers/api).

## Local PostgreSQL setup

With Docker Desktop running, start the database from the repository folder:

```powershell
docker compose up -d --wait
Get-Content -Raw .\db\schema.sql | docker compose exec -T db psql -U campusdesk -d campusdesk -v ON_ERROR_STOP=1
```

PostgreSQL listens on `127.0.0.1:5433` and stores its data in a named Docker volume. The schema creates `documents` for titles, access settings, and flexible JSON metadata, and `document_pages` for extracted text, page numbers, and embeddings. An empty department means everyone can access a document.

To use the saved index, start CampusDesk from the same PowerShell terminal:

```powershell
$env:CAMPUSDESK_DATABASE_URL = "postgresql://campusdesk:campusdesk-local@127.0.0.1:5433/campusdesk"
.\.venv\Scripts\python.exe .\app.py
```

Leave the app running. Open a second PowerShell terminal in the repository folder and start the indexing worker:

```powershell
$env:CAMPUSDESK_DATABASE_URL = "postgresql://campusdesk:campusdesk-local@127.0.0.1:5433/campusdesk"
.\.venv\Scripts\python.exe .\index_worker.py
```

The app queues existing guides on startup and queues new PDFs, CSV catalogs, and book records when added. The Collection panel shows **Queued**, **Processing**, **Ready**, or **Failed**. The worker logs why a job failed. A worker interrupted mid-job can reclaim it after five minutes. Search ranks only ready passages the current account can access. Single-use PDF searches still run directly and stay out of PostgreSQL. Without the environment variable, the browser app searches collection files directly.

## Compare search methods

```powershell
.\.venv\Scripts\python.exe .\read_pdf.py --search compare
```

Try **I forgot my login credentials**. In the live test, keyword search found no matching page, while semantic and hybrid search ranked the password-reset guide first. Comparison mode displays up to three results from each search method. Use `--search hybrid` to generate an answer from the combined ranking or omit `--search` to use keyword search.

Hybrid search uses reciprocal rank fusion. A page at position `r` in either ranking gets `1 / (60 + r)` added to its total. A page found by both methods gets a contribution from each.

This terminal prototype ranks passages and computes embeddings on demand. The local model can make mistakes, so use the displayed source to check an answer.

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
