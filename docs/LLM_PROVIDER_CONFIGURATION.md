# RELAY — Multi-Provider LLM Configuration Guide

> **Primary live provider:** OpenAI (Responses API)  
> **Optional secondary providers:** Google Gemini (`google-genai`), OpenRouter (Chat Completions)  
> **Default local/CI mode:** `LLM_MODE=fake` (zero network calls)

---

## 1. Environment Variables

Configure only the variables needed for your active operating mode in your untracked local `.env` file (never commit `.env` and never paste API keys into chat):

| Variable | Allowed Values | Default | Purpose |
| :--- | :--- | :--- | :--- |
| `LLM_MODE` | `fake` \| `openai` \| `gemini` \| `openrouter` \| `real` | `fake` | Selects deterministic fake mode or a live provider (`real` resolves via `LLM_PROVIDER`, defaulting to `openai`). |
| `LLM_PROVIDER` | `openai` \| `gemini` \| `openrouter` | `openai` | Explicit live provider selector used only when legacy `LLM_MODE=real` is set. |
| `OPENAI_API_KEY` | Secret API key | unset | Required when resolved provider is `openai`. |
| `OPENAI_MODEL` | Verified OpenAI Responses model ID | `gpt-5.4-mini` | Model used for text, vision, structured JSON extraction, and tool calling. |
| `GEMINI_API_KEY` | Secret API key | unset | Required only when resolved provider is `gemini`. |
| `GEMINI_MODEL` | Verified Gemini model ID | `""` | Model used only when `LLM_MODE=gemini` (or `LLM_MODE=real` + `LLM_PROVIDER=gemini`). |
| `OPENROUTER_API_KEY` | Secret API key | unset | Required only when resolved provider is `openrouter`. |
| `OPENROUTER_MODEL` | Explicit OpenRouter model slug (never random `openrouter/free` in benchmarks) | `""` | Explicit model slug used when `LLM_MODE=openrouter` (or `LLM_PROVIDER=openrouter`). |
| `OPENROUTER_BASE_URL` | HTTPS URL | `https://openrouter.ai/api/v1` | OpenRouter API endpoint base URL. |
| `OPENROUTER_HTTP_REFERER` / `OPENROUTER_APP_TITLE` | Optional attribution strings | `""` / `"RELAY"` | Optional `HTTP-Referer` and `X-Title` headers sent to OpenRouter. |

---

## 2. Recommended OpenAI Model Choice

- **Default: `gpt-5.4-mini`**
  - Verified support for text generation, image inputs (`input_image`), strict JSON Schema Structured Outputs (`text.format.type="json_schema", strict=True`), and strict function calling (`strict=True`).
  - Lower latency and cost (`$0.75` / 1M input tokens, `$4.50` / 1M output tokens listed) make it suitable for high-volume invoice OCR and multi-turn agent tool loops.
- **Upgrade option: `gpt-6.2-sol`** (set `OPENAI_MODEL=gpt-6.2-sol` if heavier multi-step reasoning is needed; note legacy sampling parameters like `temperature` are automatically omitted on GPT-5/6/o-series models).

---

## 3. Local Setup Without Exposing Secrets

1. Keep `.env` untracked (ignored by `.gitignore`).
2. Open `.env` directly on your local workstation and add:
   ```ini
   LLM_MODE=openai
   OPENAI_API_KEY=<paste-your-openai-key-directly-in-local-env-file>
   OPENAI_MODEL=gpt-5.4-mini
   ```
   Leave `LLM_MODE=fake` whenever running automated tests (`pytest`) or deterministic offline development.
3. Run one bounded live probe to verify account access, quotas, and all four capabilities:
   ```powershell
   .venv\Scripts\python.exe scripts\check_llm.py --provider openai --all --timeout 20 --retries 1
   ```
4. To switch temporarily to Google Gemini:
   ```ini
   LLM_MODE=gemini
   GEMINI_API_KEY=<your-gemini-key>
   GEMINI_MODEL=gemini-3.8-flash
   ```

---

## 4. Safety & Determinism Boundaries

- **No silent fallback to `fake`:** If `LLM_MODE=openai` (or `gemini`) lacks credentials or the provider returns an error, RELAY fails closed (`LLMConfigurationError` / `LLMInvocationError` / `ExtractionConfigurationError`).
- **No mid-task provider switching:** An active agent run or task resolves its provider once from `Settings` at execution start and never silently switches providers midway through a workflow.
- **No unapproved external storage:** Images are passed per inference request via validated in-memory base64 PNG data URLs (`store=False` on OpenAI Responses requests), never uploaded to external file buckets.
- **Free-tier evaluation privacy:** Never send real business records (e.g., `Vectors Pvt Ltd` invoices/bank data) to free-tier Gemini or OpenRouter endpoints; use strictly synthetic fixtures during evaluation.
- **Deterministic accounting & tax calculations:** All GST math, ledger balancing, Period close rules, Tool Executor RBAC, and HITL approvals remain strictly deterministic in `backend/rules/` and `backend/tools/framework/` regardless of active LLM provider.
