# BE-Envirolytics

Back-end for Envirolytics – environmental analytics and reporting services for ingesting data, running forecasts/what-if scenarios, and notifying agencies.

## Required local secrets

Compose files fail fast when required credentials are missing. Set these values in your local shell or an untracked env file before running Docker Compose. Do not commit real secrets.

Required sensitive values:

- `SECRET_KEY`
- `AUTH_DB_PASSWORD`
- `CAMPAIGN_DB_PASSWORD`
- `FORECAST_DB_PASSWORD`
- `FEEDBACK_DB_PASSWORD`
- `WEATHER_DB_PASSWORD`
- `SOLUTIONS_DB_PASSWORD`
- `MINIO_ROOT_USER`
- `MINIO_ROOT_PASSWORD`
- `AUTH_MINIO_ACCESS_KEY`
- `AUTH_MINIO_SECRET_KEY`
- `WEATHER_INGEST_API_KEY`
- `NIFI_PASSWORD`
- `GRAFANA_ADMIN_PASSWORD`
- `GROQ_API_KEY` when `SOLUTIONS_LLM_PROVIDER` is `groq`

Service-local compose files use generic `DB_PASSWORD` and, where applicable, `NIFI_PASSWORD`. Auth-service uses `AUTH_MINIO_ACCESS_KEY` and `AUTH_MINIO_SECRET_KEY` as bucket-scoped upload credentials; do not reuse MinIO root credentials for app uploads.
