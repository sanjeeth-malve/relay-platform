# Domain Contracts & OpenAPI Index

This directory holds:
1. **`openapi.json`** *(generated once backend scaffolding lands)* — Exported via `scripts/export_openapi.py`; CI fails if stale. Frontend generates TypeScript types from this file.
2. **[`CHANGE_REQUESTS.md`](CHANGE_REQUESTS.md)** — Mandatory log for proposing changes to locked paths or shared contracts (`docs/DATA_CONTRACTS.md`, `docs/API_INTEGRATION_CONTRACTS.md`, `backend/core/`, `backend/db/`, `backend/schemas/shared/`, `backend/tools/framework/`, `backend/agents/framework/`).
3. **Per-Domain Appendices:**
   - [`bookkeeping.md`](bookkeeping.md)
   - [`tax.md`](tax.md)
   - [`compliance.md`](compliance.md)
   - [`claims.md`](claims.md)
   - [`hiring.md`](hiring.md)
   - [`support.md`](support.md)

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
