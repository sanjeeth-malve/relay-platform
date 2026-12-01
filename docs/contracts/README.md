# Domain Contracts & OpenAPI Index

This directory holds:
1. **[`openapi.json`](openapi.json)** — Deterministically exported from the FastAPI app (`scripts/export_openapi.py`). CI (`tests/test_openapi_contract.py`) fails if the committed file is stale relative to a fresh export. The frontend generates TypeScript API types directly from this file.
2. **[`CHANGE_REQUESTS.md`](CHANGE_REQUESTS.md)** — Mandatory log for proposing changes to locked paths or shared contracts (`docs/DATA_CONTRACTS.md`, `docs/API_INTEGRATION_CONTRACTS.md`, `backend/core/`, `backend/db/`, `backend/schemas/shared/`, `backend/tools/framework/`, `backend/agents/framework/`).
3. **Per-Domain Appendices:**
   - [`bookkeeping.md`](bookkeeping.md)
   - [`tax.md`](tax.md)
   - [`compliance.md`](compliance.md)
   - [`claims.md`](claims.md)
   - [`hiring.md`](hiring.md)
   - [`support.md`](support.md)

---

## Stub-First Rule

Shared API routes (`/api/v1/auth/me`, `/api/v1/documents`, `/api/v1/tasks`, `/api/v1/reviews`) and cross-domain readers (`LedgerReader`) ship first as **typed FastAPI stubs** backed by fixture data (`backend/api/stubs/fixtures.py` and `data/fixtures/`). This freezes the OpenAPI contract in `docs/contracts/openapi.json` on Day 1 so frontend TypeScript generation and UI work proceed without waiting for database migrations or LangGraph agents. Each stub is replaced incrementally with real persistence and workflow execution in Phase 1+.

---

## Domain Appendix Template

Each `docs/contracts/<domain>.md` must follow these five sections (and may extend shared models from `docs/DATA_CONTRACTS.md`, never rename or remove shared fields):

```markdown
# <Domain> Contract Appendix

## Endpoints
## Request/Response models
## Events emitted
## Tools
## Open questions
```
