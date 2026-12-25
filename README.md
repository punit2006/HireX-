# 👩‍💼 HireX: Smart Hiring Assistant

HireX is a production-ready, AI-powered Streamlit application that generates tailored technical coding and open-ended interview questions based on a candidate's tech stack, role, and experience level.

---

## 🔧 Features

- **Validated Candidate Intake**: Inline field-level validation for name, email, phone, experience, role, and tech stack
- **5 Tailored Coding Questions**: Generated via Groq LLaMA 3 (`llama-3.3-70b-versatile` / `llama-3.1-8b-instant`)
- **On-Demand Solutions & Thinking Questions**: Detailed code + explanations and 5 open-ended engineering judgment questions
- **Markdown Export**: One-click download of the complete interview pack (`.md`)
- **Theme & UX Polish**: Auto/Light/Dark mode, skeleton loaders, toast notifications, and **Undo Reset** session recovery
- **Production Hardening**: Connection pooling, exponential-backoff retries, circuit breaker, sliding-window rate limiting, Redis/in-memory response caching, feature flags, and structured JSON logging with secret/PII redaction

---

## 🚀 Local Setup

1. **Clone the repo**
   ```bash
   git clone https://github.com/punit2006/HireX-.git
   cd HireX-
   ```

2. **Install dependencies**
   ```bash
   pip install -r requirements.txt
   ```

3. **Configure environment variables**
   ```bash
   cp .env.example .env
   ```
   Set `GROQ_API_KEY` in `.env` (legacy `APII` is also supported, or you can enter a key in the sidebar).

4. **Run the app**
   ```bash
   streamlit run app.py
   ```
   Open `http://localhost:8501`.

---

## 🐳 Production Deployment (Docker + Nginx + Redis)

```bash
cp .env.example .env
# Edit .env with your GROQ_API_KEY
docker compose up -d --build
```

- **Nginx reverse proxy** listens on port `80` with WebSocket support, gzip compression, static asset caching, security headers, `/healthz` (liveness), and `/readyz` (readiness).
- **Horizontal scaling**: Scale `hirex` replicas behind `nginx` (`ip_hash` sticky sessions for Streamlit WebSockets) with `REDIS_URL` enabled for shared caching.

---

## 🧪 Linting, Formatting & Tests

```bash
pip install -r requirements-dev.txt
flake8 . --max-line-length=100 --exclude=.git,__pycache__,.venv,venv
black --check .
isort --check-only .
pytest -v
```

---

## 🗂 Project Structure

```
.
├── .github/workflows/ci.yml   # GitHub Actions CI (lint, format, tests)
├── .streamlit/config.toml     # Production Streamlit server & XSRF settings
├── tests/test_hirex.py        # Unit & integration tests
├── app.py                     # Streamlit UI & multi-step interview flow
├── llm_client.py              # Pooled Groq client, retries, circuit breaker
├── prompts.py                 # Prompt templates
├── cache.py                   # Redis / in-memory TTL response cache
├── rate_limiter.py            # Sliding-window rate limiter
├── feature_flags.py           # Env-backed feature toggles
├── logging_config.py          # JSON structured logging with PII/secret redaction
├── observability.py           # Optional Sentry/OpenTelemetry + p95 latency tracker
├── hirex.py                   # Optional ngrok launcher
├── Dockerfile                 # Non-root container with HEALTHCHECK & SIGTERM
├── docker-compose.yml         # App + Redis + Nginx stack
├── nginx.conf                 # Reverse proxy, security headers, health endpoints
├── requirements.txt           # Runtime dependencies
├── requirements-dev.txt       # Lint/test dependencies
├── .env.example               # Production env template
├── .env.staging.example       # Staging env template
└── README.md
```
