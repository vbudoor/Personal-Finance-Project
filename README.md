# Alexa — Personal Finance & Budget Advisor

Alexa is a session-based budgeting companion with a FastAPI backend and responsive browser dashboard. Log expenses individually or in chat, see category and weekly summaries, set savings goals, and optionally convert foreign-currency transactions.

> **Financial disclaimer:** Alexa provides educational budgeting support, not investment, tax, legal, or professional financial advice. Review all totals and external exchange rates before relying on them.

## Features

- Chat with session memory for income, spending, and savings goals. A deterministic assistant works without an LLM key; configure Gemini for natural-language responses.
- Record dated income and expense entries, set editable monthly budgets by category, and review budget summaries, recommendations, alerts, and spending analysis.
- Import and export transactions as Excel `.xlsx` files; duplicate rows are skipped during import.
- Set a savings target and see progress and an estimated monthly savings timeline.
- Convert foreign transactions with the free Open ER API and optionally look up a place and current weather through Open-Meteo.
- Register and sign in with an email and password; passwords are stored as scrypt hashes, and the 30-day login token is held in an HTTP-only cookie. Each account has its own persistent finance workspace.
- Enable Auth0 access-token validation and Langfuse tracing through environment configuration.
- Save accounts, login tokens, and finance sessions in Neon PostgreSQL. Passwords are stored as scrypt hashes; registered-account data persists between visits, while anonymous sessions expire after 12 hours of inactivity.

## Dashboard preview

![Alexa dashboard with monthly spending, suggested budgets, recent transactions, and a savings goal](frontend/dashboard.png)

## Run locally

Requires Python 3.10 or later.

Requires Node.js 18 or later. If PowerShell reports that `npm` is not recognized, reopen the terminal after installing Node.js or run:

```powershell
$env:Path = "C:\Program Files\nodejs;" + $env:Path
```

For the current terminal, run that command before `npm install`. This project also adds Node.js to the PATH of newly opened VS Code terminals through `.vscode/settings.json`; close the current integrated terminal, open a new one, then verify with `npm --version`.

Create a Neon project and copy its PostgreSQL connection string from the Neon dashboard. Copy `.env.example` to `.env`, then set `DATABASE_URL` to that connection string. Use the pooled connection string for application deployments and keep the password private.

The Node.js installer is also available with:

```powershell
winget install --id OpenJS.NodeJS.LTS --exact
```

```powershell
py -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r backend\requirements.txt
Copy-Item .env.example .env
.\.venv\Scripts\python.exe -m uvicorn app.main:app --app-dir backend --reload --host 127.0.0.1 --port 8001
```

For React development, open a second terminal:

```powershell
npm --prefix frontend install
npm --prefix frontend run dev
```

Open [http://127.0.0.1:5173](http://127.0.0.1:5173). Vite proxies `/api` requests to FastAPI at port `8001`.

To serve React through FastAPI:

```powershell
npm --prefix frontend install
npm --prefix frontend run build
.\.venv\Scripts\python.exe -m uvicorn app.main:app --app-dir backend --reload --host 127.0.0.1 --port 8001
```

Then open [http://127.0.0.1:8001](http://127.0.0.1:8001). API documentation is available at [http://127.0.0.1:8001/docs](http://127.0.0.1:8001/docs).

## Deploy the frontend to Vercel

Keep the Vercel project root set to the repository root. The root `vercel.json` installs dependencies from `frontend`, builds the Vite app, and publishes `frontend/dist`. The FastAPI backend is not part of this static frontend deployment and must be hosted separately for API requests to work. To deploy it on Render, create a Blueprint from this repository using `render.yaml`, then enter your Neon `DATABASE_URL`, Auth0 domain, and Auth0 API audience when prompted. After Render deploys, set `apiBaseUrl` in `frontend/public/config.js` to the HTTPS origin of the Render service (for example, `https://alexa-finance-api.onrender.com`, with no trailing slash). Leave it empty for local development and same-origin deployments. Set the backend's `FRONTEND_ORIGINS` environment variable to the exact frontend origin, such as `https://your-project.vercel.app`; comma-separate multiple allowed origins. Redeploy the frontend after changing `config.js`. To enable Gemini in production, set `GEMINI_API_KEY` (and optionally `GEMINI_MODEL_NAME`) in the backend host's environment, such as Render—not in Vercel's frontend build settings—and restart/redeploy the backend. Without the key, chat intentionally uses its rules-based fallback instead of generative AI.

The app runs without optional AI or tracing secrets when `DATABASE_URL` is configured: financial calculations and keyword-based categorization work locally, and chat uses a rules-based response. Configure optional providers in `.env` and restart the server to enable them.

On first launch, select **Create account** in the browser. Account, login-token, and finance-session records are stored in Neon PostgreSQL. Existing records in the local `penny.sqlite3` file are not migrated automatically; this file is left untouched.

## Configuration

| Variable | Required | Purpose |
| --- | --- | --- |
| `DATABASE_URL` | Yes | Neon PostgreSQL connection string copied from the Neon dashboard. |
| `GEMINI_API_KEY` | No | Enables Gemini responses through LangChain. Configured chat messages and the financial context needed to answer them are sent to Google's API. |
| `GEMINI_MODEL_NAME` | No | Gemini model name; defaults to `gemini-2.5-flash`. |
| `LANGFUSE_SECRET_KEY` | No | Enables Langfuse tracing when used with the public key. |
| `LANGFUSE_PUBLIC_KEY` | No | Enables Langfuse tracing when used with the secret key. |
| `LANGFUSE_HOST` | No | Langfuse host; defaults to the SDK's default host. |
| `AUTH0_DOMAIN` | No | Auth0 tenant domain used to validate access tokens. |
| `AUTH0_ENABLED` | No | Set to `true` to enable Auth0 JWT validation; local email/password accounts remain available. |
| `AUTH0_AUDIENCE` | With Auth0 | Auth0 API identifier expected in access tokens. |
| `FRONTEND_ORIGINS` | For split deployment | Comma-separated frontend origins allowed to call the backend, such as `https://your-project.vercel.app`. |
| `OPEN_METEO_FORECAST_URL` | No | Overrides the Open-Meteo forecast endpoint, mainly useful for testing. |

To enable Auth0 sign-in:

1. In Auth0, create a **Single Page Application** and an API. Configure the API to issue RS256-signed access tokens and note its identifier.
2. Set `AUTH0_ENABLED=true`, `AUTH0_DOMAIN`, and `AUTH0_AUDIENCE` (the API identifier) in the root `.env` file.
3. Set `domain`, `clientId`, `audience`, and the deployed backend's `apiBaseUrl` in `frontend/public/config.js`. These are public settings; never put a client secret in frontend code.
4. Add `https://ai-personal-finance-ten.vercel.app` (and any other active Vercel aliases) plus the local development URLs (`http://127.0.0.1:5173` and `http://localhost:5173`) to the SPA's **Allowed Callback URLs**, **Allowed Logout URLs**, and **Allowed Web Origins**. The callback and logout URLs should be frontend URLs, not backend URLs. Auth0 reports “does not have a registered origin” when the deployed frontend origin is missing from these application settings.
5. Set the backend's `FRONTEND_ORIGINS` to the deployed frontend origin (and local origins if needed), and configure `AUTH0_ENABLED=true`, `AUTH0_DOMAIN`, and `AUTH0_AUDIENCE` there. Deploy/restart the backend and redeploy the frontend. The login page will offer **Continue with Auth0**; the browser SDK uses Authorization Code with PKCE. The API validates the access-token signature, issuer, expiration, and audience against the tenant JWKS. Local email/password login remains available.

Langfuse spans deliberately record only message length, reply length, transaction counts, currency codes, and whether a location was found—not message text, amounts, names, or coordinates. Gemini receives chat content and the summary context necessary to generate configured LLM responses.

## Architecture

```mermaid
flowchart LR
    Browser["Responsive dashboard<br/>HTML, CSS, JavaScript"]
    API["FastAPI API<br/>Pydantic validation"]
    Database["Neon PostgreSQL<br/>accounts + finance sessions"]
    Rules["Finance engine<br/>categories, budgets, goals"]
    LLM["LangChain + Gemini<br/>(optional)"]
    Rates["Open ER API<br/>currency conversion"]
    Geo["Open-Meteo<br/>geocoding + weather"]
    Auth["Auth0 JWKS<br/>(optional JWT validation)"]
    Trace["Langfuse<br/>(optional, redacted spans)"]

    Browser --> API
    API --> Database
    API --> Rules
    API -. configured .-> LLM
    API -. foreign currency .-> Rates
    API -. location lookup .-> Geo
    API -. configured .-> Auth
    API -. configured .-> Trace
```

## Typical workflows

1. **Start a budget:** set monthly take-home income and home currency; Alexa suggests an editable starting allocation.
2. **Track income and spending:** add dated income or expense transactions from the dashboard, or record expenses in chat. Chat also accepts a list such as `Groceries ₹84, transit ₹22`. Expense categories can be selected or auto-detected.
3. **Plan and review:** set monthly category limits, compare actual spending with recommendations, and review budget summaries, weekly activity, analysis, and alerts.
4. **Plan a goal:** add a target amount and optional date; Alexa estimates a savings pace from the session's income. Use **Add savings** to record contributions and update progress.
5. **Import or export:** use the transaction panel's Excel controls. Import `.xlsx` sheets with columns `date`, `type`, `description`, `category`, `income_type`, `amount`, and `currency`; `type` is `income` or `expense`, and matching rows are skipped.
6. **Use external context:** choose another currency for an expense to request a live conversion, or add a place for an optional Open-Meteo lookup. Location is not used to infer cost of living.

The conversation endpoint is `POST /api/chat`; other endpoints for the browser and integrations are listed in `/docs`. Finance sessions are persisted in Neon PostgreSQL and anonymous sessions expire after 12 hours of inactivity. Existing SQLite records remain local and are not uploaded automatically. Review database access controls, backups, and operational safeguards before using real financial records.

## Tests

```powershell
python -m unittest discover -s backend\tests -v
```

The tests cover categorization, income and expense totals, budget summaries and alerts, Excel import/export, savings estimates, transaction-list parsing, and session isolation/expiry without requiring external API keys.

To run the backend suite with a 100% statement-coverage requirement and generate an HTML report:

```powershell
python -m pip install coverage
python -m coverage run --source=backend/app -m unittest discover -s backend/tests -v
python -m coverage report -m --fail-under=100
python -m coverage html -d coverage_html
```

Open `coverage_html/index.html` to browse the report.
