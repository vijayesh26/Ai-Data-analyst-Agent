# Architecture — AI Data Analyst Agent

## System Overview

```mermaid
flowchart LR
    U[User Browser] -->|HTTPS / JWT| FE[Next.js Frontend<br/>TypeScript · Tailwind · Plotly]
    FE -->|REST API /api/v1| API[FastAPI Backend<br/>RBAC · Rate Limiter · Audit]
    API --> DB[(PostgreSQL<br/>Users · Metadata · History)]
    API --> REDIS[(Redis<br/>Job Queue & Rate Limits)]
    API --> FS[(Isolated Per-User Storage<br/>Immutable Originals + Parquet Versions)]
    REDIS --> WORKER[Background Worker<br/>PDF & Excel Report Builder]
    WORKER --> DB
    WORKER --> FS
    API --> AGENT[Analyst Agent Orchestrator<br/>Plan · Clarify · Retry · Explain]
    AGENT --> LLM[Provider-Agnostic LLM Layer<br/>Local · OpenAI · Anthropic · Ollama]
    AGENT --> SBX[Isolated Execution Sandbox<br/>Subprocess · No Network · RO Data<br/>CPU/Time/RAM Limits · AST Check]
    SBX -->|Read-only copy| FS
```

## Security & Trust Boundaries

1. **Strict Tenant Isolation**: Every query filters by `owner_id == current_user.id`. Unauthorized access returns `404` to avoid leaking resource existence. Storage paths are validated against path traversal (`relative_to(base)`).
2. **Immutable Originals & Human-Approved Cleaning**: Uploaded CSV/Excel files are written read-only under `storage/users/<owner>/datasets/<ds>/original/`. Cleaning always requires user approval and writes a new Parquet version (`v2`, `v3`, ...).
3. **Zero Fabricated Numbers**: The agent cannot answer with unexecuted guesses. Every numeric claim comes from DuckDB SQL or Python executed inside the sandbox, and the exact executed code is returned with every answer.
4. **Prompt Injection Defense**: Dataset headers and sample cell values passed to external LLMs are sanitized of control characters and instruction-like patterns and wrapped inside `<dataset_content>` untrusted data delimiters.
5. **Isolated Code Sandbox**:
   - Fresh child subprocess with stripped environment (zero secrets, no DB URL, no API keys)
   - AST static validator blocking dangerous imports, builtins (`open`, `eval`, `exec`), and dunder escapes
   - Read-only SQL validator blocking DDL/DML, `COPY`, `ATTACH`, `INSTALL`, `read_csv`, and multi-statement queries
   - Runtime network disabling (`socket.socket` blocked) and `builtins.open` blocked
   - POSIX `RLIMIT_AS` / `RLIMIT_CPU` limits on Linux/Docker + cross-platform `psutil` RSS memory watchdog + hard wall-clock timeout
6. **Excel Formula Injection Defense**: Report cell values starting with `=`, `+`, `-`, or `@` are prefixed with `'`.
