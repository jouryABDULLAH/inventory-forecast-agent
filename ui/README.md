# Chat UI

Plain HTML/CSS/JavaScript served by FastAPI. From the project root, in your working environment:

```powershell
python -m pip install fastapi uvicorn markdown-it-py
python -m ui.app
```

Alternatively use `uv sync --locked` and `uv run python -m ui.app`.
Open http://127.0.0.1:8000. API documentation: http://127.0.0.1:8000/docs.

`POST /api/chat` accepts `prompt` and optional `session_id`; it returns the session ID, plain `reply`, and rendered `reply_html`. Send `reset: true` with a session ID to clear that conversation. Markdown supports headings, lists, tables, links, and code; raw HTML and images are disabled. User input renders as plain text.

Suggested prompts submit directly. Enter sends; Shift+Enter adds a line. State is held in memory for up to 100 conversations. Run one worker; a restart clears history. Separate chats can run concurrently; overlapping requests in one chat return HTTP 409.

Phoenix starts before agent imports on the first request. Traces now export in background batches and flush at server shutdown. Timing logs separate agent setup from graph execution; the first request includes imports and model construction. Model/network latency and tool loops can still dominate. No live latency benchmark has been performed.

The colors are #27404b and white (#ffffff). Existing business-tool behavior is unchanged.
# Local demo state

On first initialization, startup reads the inventory sheet and seeds `demo.sqlite3` in the project root
only when its inventory table is empty. Existing local inventory is preserved.
The Dashboard displays SQLite inventory and counts; example transfer/order rows
are browser-only placeholders and are never saved. Google Sheets remains read-only.
Agent inventory tools read SQLite inventory; transaction reads remain on Google Sheets.
