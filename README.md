# Nutrition-Analyser — AI-Powered Smart Nutrition Analyzer

A personalized fitness and nutrition optimization application combining a Flask REST API, SQLite persistence, machine-learning calorie/goal helpers, and Google Gemini meal image analysis with a Chart.js dashboard.

## Features
- **Nutrition Tracker**: Log daily food intake with calorie and macronutrient tracking.
- **BMR / TDEE & Macro Calculations**: Mifflin-St Jeor BMR/TDEE calculations, ML-assisted calorie estimates, and goal-based macro targets.
- **Food Image Recognition**: Meal photo analysis via the `google-genai` SDK (lazy-initialized).
- **Interactive Dashboard**: Visual progress tracking with Chart.js (`frontend/index.html`).

## Tech Stack
- **Frontend**: HTML, CSS, JavaScript, Chart.js
- **Backend**: Python 3.14, Flask, Flask-SQLAlchemy, Flask-Login, Flask-CORS
- **ML / AI**: Scikit-learn (`1.8.0`), Pandas, NumPy, Joblib, Google GenAI (`google-genai`)
- **Database**: SQLite via SQLAlchemy (with `PRAGMA foreign_keys=ON`)

## Prerequisites
- Python **3.14** (matching the `scikit-learn==1.8.0` serialized models in `backend/models/`)
- `pip` and `venv`
- Optional: A Google Gemini API key for `/api/food/recognize`

## Setup & Installation

### 1. Create and Activate Virtual Environment
From the project root:

```powershell
# Windows PowerShell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
```

*(If multiple Python versions are installed on Windows, invoke Python 3.14 explicitly when creating `.venv`.)*

### 2. Install Dependencies
```powershell
pip install -r backend/requirements.txt
```

For running tests, also install development dependencies:
```powershell
pip install -r backend/requirements-dev.txt
```

### 3. Environment Configuration
Copy `.env.example` to `.env` in the project root and set your values (never commit `.env` to Git):

```powershell
Copy-Item .env.example .env
```

Key environment variables:
- `APP_ENV`: `development` (default), `testing`, or `production`
- `FLASK_DEBUG`: `false` (default) or `true`
- `SECRET_KEY`: Required non-default secret string when `APP_ENV=production`
- `DATABASE_URL`: Optional SQLAlchemy URI (defaults to `<project_root>/instance/nutrition.db`)
- `CORS_ORIGINS`: Comma-separated allowed origins (defaults to `*`)
- `GEMINI_API_KEY`: Required only when calling `POST /api/food/recognize`
- `GEMINI_MODEL`: Optional model name (defaults to `gemini-flash-latest`)

### 4. Gemini API Setup
Food recognition uses the `google-genai` SDK (`backend/utils/gemini_client.py`) with **lazy initialization**:
- The Flask server starts normally even if `GEMINI_API_KEY` is unset.
- When `POST /api/food/recognize` is called without a valid `GEMINI_API_KEY`, the API returns HTTP `503` with a clear configuration message.
- Obtain a key from Google AI Studio and set `GEMINI_API_KEY=<your-key>` in `.env`.

### 5. Database Configuration
The application uses a single authoritative SQLite database at `instance/nutrition.db` (anchored to the project root so running from any directory will not create duplicate database files) and enforces `PRAGMA foreign_keys=ON` on every SQLite connection.

To initialize or seed the demo user (only needed on a fresh database):
```powershell
python -m init_db
```

## Running the Application
Run the backend as a module from the **project root**:

```powershell
.\.venv\Scripts\python.exe -m backend.app
```

Verify the API is running:
- Health endpoint: `http://127.0.0.1:5000/api/health`
- Frontend dashboard: open `frontend/index.html` in a browser (or serve `frontend/` with a local static server).

## Running Tests
Run the non-destructive Phase 2 regression suite from the project root:

```powershell
.\.venv\Scripts\python.exe -m pytest -v tests/test_phase2_backend.py
```

## Documentation
- [Phase 1 Audit Report](PHASE_1_AUDIT_REPORT.md)
- [Phase 2 Completion Report](PHASE_2_COMPLETION_REPORT.md)
- [Project Report Structure](Report_Structure.md)
