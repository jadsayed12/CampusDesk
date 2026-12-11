# CampusDesk

CampusDesk is a local Python assistant for six fictional campus PDF guides. It ranks pages by keyword overlap or semantic similarity and uses a local Qwen model to answer from the selected page. The script displays the source filename and page number.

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

## Compare search methods

```powershell
.\.venv\Scripts\python.exe .\read_pdf.py --search compare
```

Try **I forgot my login credentials**. In the live test, keyword search found no matching page, while semantic search ranked the password-reset guide first. Comparison mode displays up to three results from each search method. Omit `--search` to use keyword search and generate an answer.

This terminal prototype searches one page at a time and computes embeddings on demand. The local model can make mistakes, so use the displayed source to check an answer.
