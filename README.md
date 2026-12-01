# Inventory Forecast Agent

A LangGraph agent that answers inventory questions, proposes stock transfers and purchase
orders, and drafts emails. It reads inventory and transactions from a Google Sheet, keeps a
local SQLite copy of the inventory, and sends email through Gmail.

## Requirements

- Python 3.11+
- [uv](https://docs.astral.sh/uv/)
- A Groq API key (https://console.groq.com/keys)
- A Google Cloud OAuth client (desktop app) and access to the inventory Google Sheet

## Setup

1. **Install dependencies**

   ```
   uv sync --locked
   ```

2. **Configure the environment**

   Copy `.env.example` to `.env` and fill in at least:

   - `GROQ_API_KEY`: your Groq key
   - `GOOGLE_SHEETS_SPREADSHEET_ID`: the ID from the sheet URL
     (`https://docs.google.com/spreadsheets/d/<ID>/edit`)

3. **Google credentials**

   - In Google Cloud Console, enable the Gmail, Google Sheets and Google Drive APIs.
   - Create an OAuth client ID of type **Desktop app** and download it as `credentials.json`
     to the project root.
   - On the first run a browser window asks for consent. The token is saved to `token.json`
     and refreshed automatically. To check the setup on its own: `uv run python google_verify.py`.

   `credentials.json`, `token.json` and `.env` are gitignored. Never commit them.

## Run

Chat UI (http://127.0.0.1:8000):

```
uv run python -m ui.app
```

One question from the command line:

```
uv run python -m src.cli "your question"
```

LangGraph Studio (optional):

```
uv sync --extra studio
uv run langgraph dev
```

On first start the agent reads the inventory sheet and creates `demo.sqlite3` in the project
root. Later starts keep the local inventory and only log differences from the sheet. To reset
it to the sheet (clears orders, transfers and proposals; stop the app first):

```
uv run python -m scripts.reset_demo
```

## Tracing (optional)

Traces go to Phoenix at `http://localhost:6006` by default. If Phoenix isn't running, the
agent still works and the spans are dropped.

## Tests

```
uv run pytest
```

## Evals (optional)

The evals use `agent-evalkit`, which installs from a separate GitHub repo and needs access to it:

```
uv sync --group evals
```

## Layout

- `src/graph.py`: the agent graph
- `src/agents/`, `src/tools/`, `src/prompts/`: agents, their tools and prompts
- `src/domain/`: inventory and forecasting logic
- `src/service/`: Google Sheets, Gmail and the SQLite store
- `ui/`: the FastAPI chat UI
