# Auth service test suite

This package contains the Django tests for the auth service. The suite was split from the previous flat modules into domain-focused files so reports and CI logs can point to the feature area that failed.

## Structure

| Module                       | Coverage area                                                                                                                                         |
| ---------------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------- |
| `test_auth_session.py`       | CSRF bootstrap, login cookies, session table degradation, logout revocation, refresh replay blocking, login lockout reset.                            |
| `test_auth_tokens.py`        | Registration activation, activation resend, password reset, token expiry/reuse/lockout, JWT PII exclusion in login flow.                              |
| `test_auth_validation.py`    | Public registration validation, profile update validation, admin edit validation, generic login error handling.                                       |
| `test_users.py`              | Admin user create/update/delete flows, frontend role/status aliases, soft delete visibility, user name metadata privacy, audit log filter validation. |
| `test_agencies.py`           | Agency model normalization, agency create/list/detail/verify permissions, logo/avatar upload validation, report create/preview authorization.         |
| `test_jwt_claims.py`         | Serializer-level JWT claim reduction and profile endpoint PII availability.                                                                           |
| `test_security.py`           | CSRF bypass helpers, monitoring token settings, Kafka audit HMAC signing/verification, Kafka config precedence, production system checks.             |
| `test_monitoring.py`         | Auth analytics snapshots, admin dashboard envelopes, service summary contracts, centralized logs, pipeline/service management summaries.              |
| `test_monitoring_imports.py` | Regression coverage for monitoring module import cycles and public facade imports.                                                                    |
| `test_service_control.py`    | Redis-backed service control snapshots, fail-closed/fail-open behavior, middleware rate limits, reconciliation, break-glass and health exemptions.    |
| `test_seed_commands.py`      | Deploy seed account command create/update behavior.                                                                                                   |

## Run tests through Docker Compose

Backend tests should run through Docker Compose from `BE-Envirolytics/docker-compose.yaml` instead of running `python manage.py test` on the host.

From the repository root, use:

```bash
cd BE-Envirolytics && docker compose -f docker-compose.yaml run --rm auth-service python manage.py test api.tests
```

If the stack is already running, an equivalent exec command is:

```bash
cd BE-Envirolytics && docker compose -f docker-compose.yaml exec auth-service python manage.py test api.tests
```

## Run a specific test module

Django test labels map to the package modules:

```bash
cd BE-Envirolytics && docker compose -f docker-compose.yaml run --rm auth-service python manage.py test api.tests.test_auth_session
cd BE-Envirolytics && docker compose -f docker-compose.yaml run --rm auth-service python manage.py test api.tests.test_service_control
cd BE-Envirolytics && docker compose -f docker-compose.yaml run --rm auth-service python manage.py test api.tests.test_monitoring.AdminSummaryContractTests
```

Use the module names in the structure table when writing CI matrix jobs or investigating a focused failure.

## CI/CD notes

Recommended minimum CI command for auth-service changes:

```bash
cd BE-Envirolytics && docker compose -f docker-compose.yaml run --rm auth-service python manage.py test api.tests --verbosity 2
```

This project does not currently declare a service-local coverage runner or coverage dependency in auth-service. Do not add a new dependency only to restructure tests. If coverage tooling is added later, use the same Docker Compose execution path and gate the full `api.tests` package before splitting optional module-level jobs for faster feedback.

The current suite focuses on meaningful branch coverage for authentication/session hardening, RBAC-sensitive user and agency flows, security controls, monitoring contracts, service control behavior, and seed commands. No test-only secrets or environment variables are added by this package.
