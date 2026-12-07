# Fretra — Freight Rate Forecasting

[![Fretra app logo](frontend/src/assets/logo-full.png)](frontend/src/assets/logo-full.png)

Fretra is a freight-rate forecasting application for logistics companies,
freight forwarders, and supply-chain planners. It uses the Shanghai
Containerized Freight Index (SCFI) to help users explore forecast rate
movements and plan costs.

The app combines a React dashboard with a FastAPI backend. It provides
forecasts from five model implementations, forecast history, model metrics,
and SHAP feature explanations.

> Forecasts are estimates, not quotes or guarantees of future freight
> prices. Check current market and carrier information before making
> commercial decisions.

## What it uses

- **XGBoost, Random Forest, and SARIMAX** for freight-rate forecasting.
- **LSTM** for sequence-based forecasting.
- **Blended ensemble** that combines the model forecasts.
- **SHAP** to explain model predictions with feature attributions.
- **FastAPI** to serve the forecast models and API.
- **React and Vite** for the web application.
- **Supabase** for authentication and configured data and forecast storage.
- **Firebase/Firestore** as an optional legacy storage path.

## Requirements

- Python 3.10 or later (some native dependencies have narrower
  platform/version support).
- Node.js and npm.
- A Supabase project for sign-in and the configured data-backed features.

## Run the app

### 1. Start the backend

Open PowerShell in the project directory:

```powershell
cd backend
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
Copy-Item .env.example .env
uvicorn app.main:app --reload --port 8000
```

The interactive API documentation is available at
<http://localhost:8000/docs>. Protected API routes require a valid Supabase
bearer token. The health endpoint is available at
<http://localhost:8000/api/health>.

### 2. Start the frontend

In a second PowerShell terminal, from the project directory:

```powershell
cd frontend
npm ci
Copy-Item .env.example .env
npm run dev
```

Open the local URL printed by Vite (normally
<http://localhost:5173>). The frontend requires valid Supabase settings to
initialize authentication.

For macOS/Linux, activate the backend environment with
`source .venv/bin/activate` and copy the example files with
`cp .env.example .env`.

## Configuration

Use the example files as templates and do not commit real credentials:

- `backend/.env.example` — backend CORS, model, Supabase, Firebase, and
  forecast settings.
- `frontend/.env.example` — API base URL and Supabase client settings.

For frontend sign-in, set these values in `frontend/.env`:

```dotenv
VITE_API_BASE_URL=http://localhost:8000
VITE_SUPABASE_URL=https://your-project.supabase.co
VITE_SUPABASE_ANON_KEY=your-supabase-anon-key
```

Backend features that read or write Supabase data need the corresponding
backend URL and key in `backend/.env`. See `backend/docs/sql/` for database
setup scripts. Add the frontend origin to `ALLOWED_ORIGINS` if it is served
from a different host.

Firebase credentials are only needed for the optional legacy Firestore
history path. Never put service-role keys, Firebase service-account files,
or other secrets in frontend variables or source control.

## API and forecasts

The main API routes are under `/api`:

| Method | Path | Purpose |
| --- | --- | --- |
| `GET` | `/api/health` | Service and model readiness |
| `GET` | `/api/models` | Available models and model metrics |
| `GET` | `/api/metrics` | Training and baseline metrics |
| `GET` | `/api/forecast/historical` | Historical SCFI values |
| `POST` | `/api/forecast` | On-demand forecast |
| `GET` | `/api/rolling-forecast/latest` | Most recent rolling forecast |
| `GET` | `/api/rolling-forecast/history` | Rolling forecast history |
| `GET` | `/api/rolling-forecast/accuracy` | Forecast accuracy summaries |
| `POST` | `/api/rolling-forecast/run` | Trigger a rolling forecast |
| `GET` | `/api/shap/{model_id}` | Feature-attribution information |
| `POST` | `/api/models/retrain` | Start a model retraining job |
| `GET` | `/api/models/retrain/status` | Retraining job status |

Use `/docs` for the live request and response schemas. Protected routes
require a Supabase-issued bearer token.

Model artifacts are loaded when the backend starts. If an artifact cannot
be loaded, the backend can fall back to a mock predictor for that model;
check `/api/health` for the running model status. The rolling pipeline
reads historical observations, generates forecasts and explanations, and
stores results in the configured database. The standalone
`backend/scraper_pipeline.py` handles data ingestion and is not started
automatically with the API.

## Tests

Run backend tests from `backend/`:

```powershell
python -m pytest
```

Run frontend tests and a production build from `frontend/`:

```powershell
npm test
npm run build
```

Some authenticated and integration features require valid external service
credentials and database setup. The example environment files do not
contain real credentials.

## Project files

- `backend/app/`: FastAPI application, model implementations, routers, and
  forecasting services.
- `backend/docs/sql/`: database schema and policy scripts.
- `backend/model_artifacts/`: trained model files and metadata.
- `backend/tests/`: backend tests.
- `backend/scraper_pipeline.py`: SCFI and supporting-indicator data
  ingestion.
- `frontend/src/`: React pages, components, hooks, and API services.
- `frontend/public/`: public frontend assets.
- `frontend/src/assets/logo-full.png`: Fretra logo shown above.
- `scfi_model_v3.py`: model training and evaluation workflow.

## Notes and limits

- Forecasts are planning estimates, not guaranteed rates or carrier quotes.
- Data-backed and authenticated features need correctly configured
  Supabase credentials and database policies.
- The backend includes an in-process scheduler; account for duplicate
  scheduler instances when running multiple workers or replicas.
- Firebase/Firestore is optional and retained for legacy forecast history.
- The mock predictor is a fallback and is not a substitute for a loaded
  trained model; check model readiness before relying on forecast results.
