# API Reference

Interactive Swagger/OpenAPI docs are served automatically at:
- Swagger UI: `http://localhost:8000/api/v1/docs`
- ReDoc: `http://localhost:8000/api/v1/redoc`
- OpenAPI JSON: `http://localhost:8000/api/v1/openapi.json`

## Endpoints Summary

### System
- `GET /api/v1/system/health` — Liveness probe
- `GET /api/v1/system/ready` — Readiness probe (DB, Redis, LLM provider, sandbox mode)

### Authentication & RBAC
- `POST /api/v1/auth/register` — Register user (first user is `admin`, subsequent users are `analyst`)
- `POST /api/v1/auth/login` — Authenticate and receive access + rotating refresh tokens
- `POST /api/v1/auth/refresh` — Rotate refresh token
- `POST /api/v1/auth/logout` — Revoke refresh token
- `GET /api/v1/auth/me` — Current user profile
- `GET /api/v1/auth/users` — List users (`admin` only)
- `PATCH /api/v1/auth/users/{user_id}/role` — Update user role (`admin` only)
- `GET /api/v1/auth/audit-logs` — Security audit trail (`admin` only)

### Datasets (Ingestion & Versioning)
- `POST /api/v1/datasets/upload` — Upload CSV/XLSX (`analyst`+ role), validates size/format, infers schema
- `GET /api/v1/datasets` — List current user's datasets
- `GET /api/v1/datasets/{id}` — Dataset metadata & schema
- `GET /api/v1/datasets/{id}/versions` — Version history
- `GET /api/v1/datasets/{id}/preview` — Paginated data preview
- `GET /api/v1/datasets/{id}/download-original` — Download immutable original file
- `DELETE /api/v1/datasets/{id}` — Delete dataset & isolated files

### Profiling & Cleaning
- `GET /api/v1/datasets/{id}/cleaning/profile` — Quality score, missingness, duplicates, IQR/Z-score outliers, type suggestions
- `POST /api/v1/datasets/{id}/cleaning/plans` — Propose cleaning plan (does NOT modify data)
- `GET /api/v1/datasets/{id}/cleaning/plans` — List cleaning plans
- `POST /api/v1/datasets/{id}/cleaning/plans/{plan_id}/approve` — Execute approved ops into a new dataset version
- `POST /api/v1/datasets/{id}/cleaning/plans/{plan_id}/reject` — Reject plan
- `POST /api/v1/datasets/{id}/cleaning/revert` — Switch active version back (e.g. to `v1`)

### AI Data Analyst Agent
- `POST /api/v1/analysis/sessions` — Create analysis chat session
- `GET /api/v1/analysis/sessions` — List user's sessions
- `GET /api/v1/analysis/sessions/{id}` — Session with full message history
- `DELETE /api/v1/analysis/sessions/{id}` — Delete session
- `POST /api/v1/analysis/sessions/{id}/ask` — Ask plain-English question (plan → clarify or execute in sandbox → retry → explain)

### Visualization & Pinned Dashboard
- `POST /api/v1/charts/generate` — Auto-select or build interactive Plotly spec
- `POST /api/v1/charts/pinned` — Pin chart to dashboard
- `GET /api/v1/charts/pinned` — List pinned charts
- `PATCH /api/v1/charts/pinned/{id}` — Update title/description/position
- `GET /api/v1/charts/pinned/{id}/export-json` — Export chart spec JSON
- `DELETE /api/v1/charts/pinned/{id}` — Delete pinned chart

### Insights
- `GET /api/v1/datasets/{id}/insights?forecast_periods=3` — Statistical trends, Pearson/Spearman correlations, IQR anomalies, OLS trend forecast with 95% PI, and explicit limitations

### Reports & Background Jobs
- `POST /api/v1/reports` — Generate PDF or multi-sheet Excel report (`run_async=true` queues via Redis)
- `GET /api/v1/reports` — List user's reports
- `GET /api/v1/reports/jobs/{job_id}` — Poll background job status
- `GET /api/v1/reports/{id}/download` — Download PDF or Excel file
- `DELETE /api/v1/reports/{id}` — Delete report
