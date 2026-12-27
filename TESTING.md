# Smart Attendance System

## Running Tests

### Backend (Python/FastAPI)

**Python version**: Python 3.11+ is required for local development. The CI also tests Python 3.10, 3.11, and 3.12.

Prerequisites: MongoDB running on `localhost:27017` as a replica set (or set `MONGO_URI` to a replica-set connection string). Scheduling writes use multi-document transactions, so standalone MongoDB is not supported. `docker compose up -d mongo` starts and initializes a single-node replica set (`rs0`); for a native `mongod`, start it with `--replSet rs0` and run `rs.initiate()` once. Integration tests are skipped automatically when MongoDB is unavailable.

When connecting to the Compose MongoDB from the host, use the replica-set URI with `directConnection=true`:

```bash
MONGO_URI='mongodb://localhost:27017/?replicaSet=rs0&directConnection=true'
```

The container-side URI remains `mongodb://mongo:27017/smart-attendance?replicaSet=rs0` in `env.example`.

1. Navigate to `server/backend-api`:
   ```bash
   cd server/backend-api
   ```
2. Install dependencies:
   ```bash
   pip install -r requirements.txt
   ```
3. Run tests with coverage:
   ```bash
   pytest --cov=app --cov-report=term-missing
   ```
   Target Coverage: **35%** (gradually increasing towards 80%)

#### Test Structure

```
tests/
├── conftest.py                          # Shared fixtures (MongoDB, HTTP client)
├── unit/                                # Unit tests (no MongoDB required)
│   ├── test_attendance_alerts.py
│   ├── test_jwt.py
│   ├── test_scheduler.py
│   ├── test_security.py
│   └── test_students.py
├── integration/                         # Integration tests (MongoDB required)
│   ├── test_analytics.py
│   ├── test_analytics_subject.py
│   ├── test_attendance_confirm.py
│   ├── test_auth.py
│   ├── test_device_binding.py
│   ├── test_health.py
│   ├── test_qr_attendance_validation.py
│   ├── test_session_management.py
│   └── test_student_attendance_fix.py
├── test_attendance_daily_schema_refactor.py
├── test_forgot_password.py
├── test_notification_integration.py
└── test_reports_mock.py
```

### ML Service (Python/FastAPI)

1. Navigate to `server/ml-service`:
   ```bash
   cd server/ml-service
   ```
2. Install dependencies:
   ```bash
   pip install -r requirements.txt
   ```
3. Run tests:
   ```bash
   pytest --cov=app --cov-report=term-missing
   ```
   Target Coverage: **75%**

### Frontend (React/Vite)

1. Navigate to `frontend`:
   ```bash
   cd frontend
   ```
2. Install dependencies:
   ```bash
   npm install
   ```
3. Run unit/integration tests:
   ```bash
   npm test
   # Or with coverage
   npm run test:coverage
   ```
   Target Coverage: **70%**

#### Frontend Test Structure

```
src/
├── App.test.jsx
├── components/__tests__/
│   ├── AddSubjectModal.test.jsx
│   ├── Header.test.jsx
│   └── Spinner.test.jsx
├── hooks/__tests__/
│   └── useCurrentUser.test.jsx
└── pages/__tests__/
    ├── Analytics.test.jsx
    ├── Login.test.jsx
    └── Register.test.jsx
```

### End-to-End (Playwright)

#### Smoke Suite (CI, no backend required)

The deterministic smoke suite (`frontend/e2e/smoke.spec.ts`) mocks API and ML responses with synthetic non-PII data, verifies auth redirects, teacher registration, OAuth callback hash stripping, mobile responsive layout, privacy-safe telemetry emission, and checks `/login` load metrics against `frontend/e2e/perf-baseline.json`.

1. Install Playwright Chromium:
   ```bash
   cd frontend
   npx playwright install chromium
   ```
2. Run the smoke suite:
   ```bash
   npm run test:e2e:smoke
   ```
   A sanitized performance summary is written to `frontend/test-results/perf-summary.json`.

#### Full Attendance Flow (requires running services)

Requires all services (Backend, ML, Mongo, Frontend) to be running.

1. Install Playwright browsers:
   ```bash
   cd frontend
   npx playwright install
   ```
2. Run E2E tests:
   ```bash
   PLAYWRIGHT_SKIP_WEBSERVER=true npx playwright test e2e/attendance-flow.spec.ts
   ```
   Review results in `playwright-report/`.

### Frontend Performance & Error Telemetry

`frontend/src/utils/telemetry.js` captures Core Web Vitals (`TTFB`, `FCP`, `LCP`, `CLS`, `INP`) and runtime errors (`window.error`, `unhandledrejection`, React `ErrorBoundary`) with strict PII, token, query/hash, stack trace, and image data exclusion.

- Disabled by default unless `VITE_TELEMETRY_ENABLED=true` or a valid HTTPS (or loopback HTTP) `VITE_TELEMETRY_ENDPOINT` is configured.
- Always respects `VITE_TELEMETRY_ENABLED=false`, browser `Do Not Track`, and `Global Privacy Control`.
- Supports `VITE_TELEMETRY_SAMPLE_RATE` (`0`–`1`) and `VITE_APP_VERSION`.

## Code Quality

### Backend (Python)

The project uses [Ruff](https://docs.astral.sh/ruff/) for both formatting and linting:

```bash
# Format check
ruff format --check .

# Lint check
ruff check .

# Auto-fix
ruff format .
ruff check --fix .
```

### Frontend (JavaScript/TypeScript)

```bash
cd frontend
npm run lint
```

## CI/CD Pipeline

The project uses GitHub Actions (`.github/workflows/`) to automatically run all test suites on every push to `main` and PRs.

| Workflow | Description |
|----------|-------------|
| `test.yml` (CI) | Backend (pytest + MongoDB), ML (pytest), Frontend (vitest), E2E (Playwright) |
| `backend-tests.yml` | Backend tests across Python 3.10, 3.11, 3.12 |
| `frontend-tests.yml` | Frontend tests across Node.js 18.x and 20.x |
| `backend-quality.yml` | Ruff format + lint + Bandit security scan |
| `frontend-quality.yml` | ESLint + npm audit |
| `code-quality.yml` | Ruff format/lint for backend and ml-service, ESLint for frontend |
| `security.yml` | Bandit, npm audit, Gitleaks, CodeQL |
| `docker-build.yml` | Docker image builds for all services |
