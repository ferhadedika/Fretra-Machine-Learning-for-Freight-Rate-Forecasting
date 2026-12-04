# Fretra

Fretra is a machine-learning freight-rate forecasting application for
logistics companies, freight forwarders, and supply-chain planners. It uses
the Shanghai Containerized Freight Index (SCFI) as its forecasting target
to help users explore likely rate movements and plan costs.

The project has a React web application and a Python API. The API serves
forecasts from five model implementations (XGBoost, Random Forest, SARIMAX,
LSTM, and a blended ensemble), together with forecast history, model
metrics, and SHAP explanations.

> Forecasts are estimates, not quotes or guarantees of future freight
> prices. Validate outputs against current carrier and market information
> before making commercial decisions.

## Contents

- [Features](#features)
- [Architecture](#architecture)
- [Repository layout](#repository-layout)
- [Requirements](#requirements)
- [Run locally](#run-locally)
- [Configuration](#configuration)
- [API overview](#api-overview)
- [Forecasting and data](#forecasting-and-data)
- [Tests](#tests)
- [Deployment notes](#deployment-notes)
- [Security notes](#security-notes)

## Features

- Interactive React dashboard and public product pages.
- Forecasting through five model implementations and a shared model
  registry.
- Rolling forecasts, forecast history, and forecast-accuracy summaries.
- SHAP feature explanations for model forecasts.
- Supabase-backed authentication, historical SCFI data, and forecast
  persistence.
- FastAPI endpoints for model information, metrics, forecasts, and
  retraining.
- A data-ingestion script for the SCFI and supporting economic indicators.

## Architecture

```text
Browser
  └── React + Vite frontend
        ├── Supabase Auth
        └── FastAPI backend
              ├── Model registry and trained model artifacts
              ├── Forecasting and SHAP services
              ├── Rolling forecast scheduler
              └── Supabase persistence
```

The frontend is a Vite single-page application. The backend is a FastAPI
service that loads model artifacts at startup and exposes authenticated
API routes. Supabase is used for authentication and the live data and
forecast tables. Firebase/Firestore support remains for legacy forecast
history and is optional.

## Repository layout

```text
.
├── backend/
│   ├── app/                 FastAPI application, models, routers, services
│   ├── docs/sql/             Supabase schema and policy scripts
│   ├── model_artifacts/      Trained model files and metadata
│   ├── tests/                Backend tests
│   ├── requirements.txt
│   └── scraper_pipeline.py   SCFI and indicator data ingestion
├── frontend/
│   ├── src/                  React pages, components, hooks, and services
│   ├── public/
│   └── package.json
├── scfi_model_v3.py          Model training / evaluation script
└── README.md
```

## Requirements

- Python 3.10 or later (TensorFlow and other native dependencies may have
  narrower platform/version support).
- Node.js and npm.
- A Supabase project for sign-in and the configured data-backed features.
- Git LFS or another suitable artifact-distribution method may be needed
  if you replace or add large trained model files.

## Run locally

Open two terminals from the project root.

### 1. Start the backend

```powershell
cd backend
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
Copy-Item .env.example .env
uvicorn app.main:app --reload --port 8000
```

The interactive API documentation is available at
<http://localhost:8000/docs>. Protected API endpoints require a valid
Supabase bearer token; configure the frontend and sign in to exercise
them. The health endpoint is available at
<http://localhost:8000/api/health>.

### 2. Start the frontend

```powershell
cd frontend
npm ci
Copy-Item .env.example .env
npm run dev
```

Open the local URL printed by Vite (normally
<http://localhost:5173>). The frontend needs valid Supabase settings to
initialize authentication.

For macOS/Linux, activate the Python environment with
`source .venv/bin/activate` and copy example environment files with
`cp .env.example .env`.

## Configuration

Use the example files as templates; do not commit real credentials:

- `backend/.env.example` — backend CORS, model, Supabase, Firebase, and
  forecast settings.
- `frontend/.env.example` — API base URL and Supabase client settings.

At minimum, configure these frontend variables for sign-in:

```dotenv
VITE_API_BASE_URL=http://localhost:8000
VITE_SUPABASE_URL=https://your-project.supabase.co
VITE_SUPABASE_ANON_KEY=your-supabase-anon-key
```

Backend features that read or write Supabase data require the corresponding
backend URL and key in `backend/.env`. See the backend example file and
SQL setup scripts under `backend/docs/sql/` for the expected database
configuration. Add the frontend origin to `ALLOWED_ORIGINS` when the
frontend is served from a different host.

Firebase credentials are only needed if you use the optional legacy
Firestore history path. Never put service-role keys, Firebase service
account files, or other secrets in frontend variables or source control.

## API overview

All API routes are under `/api`. The main route groups include:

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

Use `/docs` for the live request and response schemas. The API routers
require a Supabase-issued bearer token; `/api/health` is the unauthenticated
readiness endpoint.

## Forecasting and data

The model implementations and forecasting orchestration are in
`backend/app/`. Saved model files are in `backend/model_artifacts/`; the
backend loads them when it starts. A mock predictor is also present in the
codebase as a fallback if a real model artifact cannot be loaded. Check
`/api/health` to see the readiness and real/mock status reported by the
running service.

The rolling pipeline reads historical observations, creates forecasting
features, generates predictions and explanations, and stores results in
the configured database. The scheduler checks periodically for new data.
The standalone `backend/scraper_pipeline.py` is the data-ingestion
component; it is not automatically run by starting the API.

`scfi_model_v3.py` contains the root-level model training/evaluation
workflow. Review its configuration and data requirements before running
it. Do not assume the checked-in sample data or model artifacts are
current market data.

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

Some integration and authenticated features require working external
service credentials and database setup; the example environment files
are not real credentials.

## Deployment notes

- Run the backend as an ASGI application, for example:
  `uvicorn app.main:app --host 0.0.0.0 --port 8000`.
- Build and host the frontend static assets with `npm run build`.
- Configure production environment variables in the hosting provider,
  not in committed files.
- Set backend CORS origins to the deployed frontend origin.
- Apply and review the SQL setup and row-level security policies before
  connecting a production database.
- The backend includes an in-process scheduler; consider deployment
  topology and duplicate scheduler instances when scaling to multiple
  backend workers or replicas.

## Security notes

- Never commit `.env` files, API keys, service-role keys, or Firebase
  service-account credentials.
- Keep server-only keys on the backend. A Supabase anon key is intended
  for browser use only when database access is correctly restricted by
  Row Level Security.
- Review database policies in `backend/docs/sql/` before deployment.
- The application is an engineering and planning aid, not a financial
  guarantee or a substitute for verified carrier quotes.
