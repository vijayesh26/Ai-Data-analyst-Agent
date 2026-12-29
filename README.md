# AI Data Analyst Agent

Production-grade full-stack **AI Data Analyst Agent** where users upload CSV/Excel data, clean it with explicit approval, ask questions in plain English, and receive **verified answers backed by executed SQL/Python**, interactive Plotly charts, statistical insights, and exportable PDF/Excel reports.

## Key Guarantees

- **Zero LLM number guesses**: Every numeric answer comes directly from executed DuckDB SQL or Python code inside an isolated sandbox.
- **Full transparency**: Every answer includes the exact executed SQL/Python code, plan, execution time, and raw result table.
- **Isolated sandbox**: Subprocess execution with stripped environment (no secrets), read-only data copy, AST validation, blocked network sockets, memory watchdog, and wall-clock timeout.
- **Prompt-injection defense**: Uploaded file contents are treated strictly as untrusted tabular data delimited inside `<dataset_content>` tags.
- **Strict multi-tenant isolation & RBAC**: JWT access + rotating refresh tokens, Argon2id password hashing, `admin` / `analyst` / `viewer` roles, and strict per-user data/storage isolation.
- **Works out of the box**: Default `LLM_PROVIDER=local` runs the deterministic tool-calling SQL/Python planner with real sandbox execution — switch to `openai`, `anthropic`, or `ollama` simply by setting `.env`.

## Stack

- **Frontend**: Next.js 14 (App Router), TypeScript, Tailwind CSS, Plotly.js, Dark/Light mode
- **Backend**: Python 3.11, FastAPI, Pandas, DuckDB, PyArrow, SciPy, ReportLab, OpenPyXL
- **Database & Queue**: PostgreSQL 16 (SQLAlchemy + Alembic), Redis 7 (with dev/test fallback)
- **Deployment**: Docker Compose, GitHub Actions CI

## Quick Start (Docker Compose)

```bash
cp .env.example .env
# Edit .env to set a strong JWT_SECRET_KEY and POSTGRES_PASSWORD
# Optional: set LLM_PROVIDER=openai and OPENAI_API_KEY=...
docker compose up --build
```

- Web UI: `http://localhost:3000`
- Backend API & Swagger Docs: `http://localhost:8000/api/v1/docs`
- Demo dataset ready to upload: `sample_data/sales_analytics_demo.csv` (and `.xlsx`)

## Local Development (Backend)

```bash
cd backend
python -m venv .venv
.venv\Scripts\activate      # Windows (or source .venv/bin/activate on Linux/macOS)
pip install -r requirements.txt
uvicorn app.main:app --reload
```

Run tests & linter:

```bash
cd backend
pytest -v
ruff check app tests
```

## Documentation

- [Architecture Diagram & Security Boundaries](docs/ARCHITECTURE.md)
- [API Reference](docs/API.md)
- Sample data generator: `sample_data/generate_sample_data.py`
