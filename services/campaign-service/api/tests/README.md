# Campaign service test suite

This package contains the Django tests for the campaign service. The suite is split into domain-focused modules so CI logs identify the failing feature area without scanning a single monolithic test file.

## Structure

| Module | Coverage area |
| --- | --- |
| `helpers.py` | Shared deterministic factories for users, campaigns, activities, participants, and authenticated view responses. |
| `test_campaigns.py` | Campaign update behavior and campaign-specific endpoint regression coverage. |
| `test_master_data.py` | Master data list and admin create behavior. |
| `test_monitoring.py` | Monitoring summary cache, dependency health, dashboard envelope, data quality, freshness, and ingestion contracts. |
| `test_participation.py` | My participation summary, participant check-joined, self-cancel, and cancel eligibility behavior. |
| `test_schema_docs.py` | Schema/docs route exposure defaults and admin-only permissions when enabled. |
| `test_security.py` | Participant PII masking, attachment safety, audit outbox behavior, capacity checks, filter validation, visibility, and JWT failure handling. |

## Run tests through Docker Compose

Backend tests should run through Docker Compose from `BE-Envirolytics/docker-compose.yaml` instead of running `python manage.py test` on the host.

From the repository root, use:

```bash
cd BE-Envirolytics && docker compose -f docker-compose.yaml run --rm campaign-service python manage.py test api.tests
```

If the stack is already running, an equivalent exec command is:

```bash
cd BE-Envirolytics && docker compose -f docker-compose.yaml exec campaign-service python manage.py test api.tests
```

## Run a specific test module

Django test labels map to the package modules:

```bash
cd BE-Envirolytics && docker compose -f docker-compose.yaml run --rm campaign-service python manage.py test api.tests.test_security
cd BE-Envirolytics && docker compose -f docker-compose.yaml run --rm campaign-service python manage.py test api.tests.test_monitoring
cd BE-Envirolytics && docker compose -f docker-compose.yaml run --rm campaign-service python manage.py test api.tests.test_schema_docs.CampaignSchemaDocsExposureTests
```

Use the module names in the structure table when writing CI matrix jobs or investigating a focused failure.

## CI/CD notes

Recommended minimum CI command for campaign-service changes:

```bash
cd BE-Envirolytics && docker compose -f docker-compose.yaml run --rm campaign-service python manage.py test api.tests --verbosity 2
```

The suite keeps external dependencies mocked where possible. Tests do not depend on real S3 uploads, presigned download network calls, or synchronous Kafka publishing. No test-only secrets or environment variables are added by this package.
