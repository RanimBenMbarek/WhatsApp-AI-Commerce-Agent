# WhatsApp AI Commerce Agent

A customer-service agent for **Zayn**, an online fashion store, that runs on WhatsApp. Customers chat in French or English to I to automate customer service and e-commerce
workflows, supporting product inquiries, shopping assistance, order management, order tracking, and customer claims.

Built with **FastAPI**, **LangChain / LangGraph** (OpenAI `gpt-4o-mini`), **PostgreSQL** (Supabase) and the **WhatsApp Cloud API** (Graph v25.0).

The model talks to the customer, but every fact it states comes from the database through tools. The model can never place an order: only the backend can, after the customer taps **Confirm**.

---

## Demo

A real session on WhatsApp with the test number, recorded on a phone (sped up 2.5×).

<p align="center">
  <img src="docs/demo.gif" alt="WhatsApp demo: product search, product tap, second search, order confirmation" width="280">
</p>

The customer asks for black dresses and gets a carousel with the available colors on each card, taps a product, asks for black heels, and confirms the order with the Confirm button.

![Key moments of the demo](docs/demo-screenshots.png)

▶ [Full-quality video (1:26, MP4)](https://github.com/RanimBenMbarek/WhatsApp-AI-Commerce-Agent/raw/main/docs/demo.mp4)

---

## Architecture

```text
WhatsApp (customer)
        │  webhook, signed by Meta
        ▼
FastAPI  app/api/webhooks/whatsapp.py
        │  checks the signature, ignores duplicates, stores the message
        ▼
Services  app/services/
        │  incoming message → commerce agent → outgoing message
        ▼
Agent  app/agents/  (LangChain, gpt-4o-mini)
        │  calls tools, never writes facts on its own
        ▼
Tools  app/tools/   search_products, check_product_availability,
        │           cart tools, preview_checkout, order tools, get_store_policy
        ▼
Repositories  app/repositories/  (SQLAlchemy)
        │
        ▼
PostgreSQL on Supabase  (products, variants, images, customers,
                         carts, orders, conversations, messages)
```

The reply goes back the same way: text, a product carousel or Confirm/Cancel buttons, sent through the WhatsApp Cloud API. Orders are created by `CheckoutConfirmationService` only when the customer taps **Confirm**, never by the model.

---

## Tech stack

| Component | Choice | Why |
|---|---|---|
| LLM | OpenAI `gpt-4o-mini` via LangChain / LangGraph | Reliable tool calling at a low cost |
| Backend | FastAPI + Pydantic | Typed request and response models, async webhook handling |
| Database | PostgreSQL on Supabase, SQLAlchemy 2, psycopg 3 | One database for the catalog, carts, orders and conversations; row locks for stock |
| Messaging | WhatsApp Cloud API (Graph v25.0) | Text, carousels and reply buttons |

---

## Project structure

```text
app/
├── api/            # FastAPI routes: WhatsApp webhook, products, dev agent chat
├── agents/         # Agent setup, system prompt, middleware
├── tools/          # Tools the model can call
├── services/       # Business rules: cart, orders, checkout, WhatsApp I/O
├── repositories/   # Database queries
├── models/         # SQLAlchemy tables
├── schemas/        # Pydantic models
├── utils/          # Carousel cards, checkout buttons, WhatsApp formatting
├── scripts/        # Catalog import and readiness checks
├── data/           # store_policies.json
├── core/           # Settings
└── db/             # Engine and session
data/               # One-off catalog import and audit scripts
docs/               # Demo video and screenshots
tests/              # Unit tests and rolled-back database tests
```

### Layers

| Layer | Folder | Role |
|---|---|---|
| API | `app/api/` | Webhook (`GET` verify, `POST` messages), `/products`, development `/agent/chat` |
| Agent | `app/agents/` | Agent setup, system prompt, middleware, per-conversation thread config |
| Tools | `app/tools/` | What the model may do; each tool returns JSON built from the database |
| Services | `app/services/` | Business rules: cart, orders, checkout confirmation, policies, WhatsApp I/O |
| Repositories | `app/repositories/` | SQLAlchemy queries, row locks |
| Models / Schemas | `app/models/`, `app/schemas/` | ORM tables and Pydantic shapes |
| Utils | `app/utils/` | Carousel cards, captions, checkout buttons, WhatsApp formatting |
| Scripts | `app/scripts/` | Catalog import, readiness reports |

---

## Setup

Requires Python 3.13+ and [uv](https://docs.astral.sh/uv/).

```bash
uv sync
```

Create a `.env` file in the project root:

```dotenv
# Required
DATABASE_URL=postgresql+psycopg://...
SUPABASE_URL=https://<project>.supabase.co
SUPABASE_SERVICE_ROLE_KEY=...
OPENAI_API_KEY=...

# WhatsApp Cloud API
WHATSAPP_ACCESS_TOKEN=...          # use a permanent System User token
WHATSAPP_PHONE_NUMBER_ID=...
WHATSAPP_VERIFY_TOKEN=...          # any secret string, also set in Meta
META_APP_SECRET=...

# Checkout and orders
SHIPPING_FEE=7.00                  # unset = checkout preview unavailable
ORDERS_ENABLED=false               # true = Confirm button can create orders

# Agent memory (optional, defaults shown)
AGENT_MEMORY=postgres              # memory = keep it in RAM, lost on restart
CONVERSATION_TIMEOUT_HOURS=24      # idle time before a new conversation starts
AGENT_CONTEXT_MESSAGES=20          # recent messages sent to the model

# Optional, for invoices
SELLER_NAME=...
SELLER_ADDRESS=...
SELLER_CONTACT=...
```

Settings are cached, so restart the server after changing `.env`.

The database schema lives in Supabase; this repository has no migrations.

Agent memory is stored in PostgreSQL by LangGraph's `PostgresSaver`. Create its tables once, with row level security enabled like the other tables:

```bash
uv run python -m app.scripts.setup_agent_memory
```

### Run

```bash
uv run uvicorn app.main:app --host 127.0.0.1 --port 8000
```

To receive WhatsApp messages locally, expose the server, for example with ngrok:

```bash
ngrok http 8000
```

In the Meta app dashboard, set the webhook callback to `https://<your-domain>/api/v1/webhooks/whatsapp`, use your `WHATSAPP_VERIFY_TOKEN`, and subscribe to the `messages` field.

To try the agent without WhatsApp (development only, no customer, so cart tools are unavailable):

```bash
curl -X POST http://127.0.0.1:8000/api/v1/agent/chat \
  -H "Content-Type: application/json" \
  -d '{"message": "Do you have black dresses?"}'
```

---

## Scripts

| Command | What it does |
|---|---|
| `python -m app.scripts.go_live_check --waba-id ID --app-id ID` | Read-only readiness check: settings, token, Meta account health, webhook subscription, catalog, policies. Never prints secrets; exits with code 1 if something blocks |
| `python -m app.scripts.catalog_readiness` | Read-only report of verified, demo and orderable variants |
| `python -m app.scripts.import_verified_catalog FILE.csv` | Validate a `sku,price,stock_quantity` CSV and show the changes (dry run) |
| `python -m app.scripts.import_verified_catalog FILE.csv --apply` | Write them and mark those variants as verified (all rows or none) |
| `python -m app.scripts.setup_agent_memory` | Create the agent memory tables (safe to run again) |
| `python -m app.scripts.prune_agent_memory [--days 30] [--customer ID] [--apply]` | Delete the memory of conversations closed for more than 30 days, or of one customer. Dry run unless `--apply`; the message history is kept |

---

## Tests

```bash
uv run pytest tests                                  # unit tests, no network
RUN_DB_INTEGRATION_TESTS=1 uv run pytest tests       # + real database, rolled back
RUN_DB_INTEGRATION_TESTS=1 RUN_LLM_TESTS=1 uv run pytest tests/integration   # + real model calls
```

The database tests run inside one transaction that is always rolled back, and check afterwards that nothing was kept. Real-model tests call OpenAI and are not deterministic.

`check_*.py`, `subscribe_waba.py`, `send_test_webhook.py` and `test_whatsapp_token.py` in `tests/` are manual scripts, run with `python tests/<file>.py`. They contain no pytest tests, and some call Meta or the running server.

---
