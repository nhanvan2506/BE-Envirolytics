# BE-Envirolytics AI Coding Guidelines

## Architecture Overview
This is a Django-based microservices architecture for environmental analytics:
- **auth-service**: User authentication with JWT tokens, custom User model with roles (Civilian/LocalGovernment/Admin)
- **campaign-service**: Campaign and activity management with participant tracking
- **forecast-service**: ML forecasting with LSTM models for environmental data
- **nginx**: API gateway routing `/api/auth/*` to auth-service, `/api/campaign/*` to campaign-service, etc.

Each service has its own PostgreSQL database. Services communicate via HTTP through nginx. Authentication uses JWT tokens stored in cookies (not Authorization headers).

## Key Patterns & Conventions
- **UUID Primary Keys**: All models use `uuid7` for IDs (from `uuid6` library)
- **Custom User Model**: Located in `auth-service/api/models.py`, extends AbstractBaseUser
- **JWT Authentication**: Custom `CookieJWTAuthentication` class in `auth-service/api/authentication.py`
- **Database Indexes**: Heavy use of composite indexes for query performance (see `campaign-service/api/models.py`)
- **Environment Config**: Each service loads `.env` from its own directory, not root
- **Service URLs**: Prefixed with service name (e.g., `/api/auth/users/`, `/api/campaign/campaigns/`)

## Development Workflow
- **Start Services**: `docker-compose up -d` (builds and runs all services + DBs)
- **Run Migrations**: `docker exec -it <service>-service python manage.py migrate`
- **View Logs**: `docker-compose logs -f` or `docker logs -f <service>-service`
- **Debug API**: Use cURL/Postman to `localhost` (nginx routes internally)
- **Health Check**: `curl http://localhost/health`

## Code Examples
- **Create User**: POST `/api/auth/users/` with `{"username": "...", "email": "...", "password": "...", "role": "Civilian"}`
- **JWT Login**: POST `/api/auth/token/` → receives `access_token` and `refresh_token` cookies
- **Campaign Creation**: Requires authenticated user with LocalGovernment/Admin role
- **Model Relations**: Campaigns → Activities → Participants (foreign keys with CASCADE delete)

## Common Pitfalls
- Don't use Authorization header for JWT - tokens are in cookies set by auth-service
- Each service's `.env` must have correct DB_HOST pointing to its container (e.g., `auth-db`)
- Migrations must be run in containers, not locally
- UUID fields are not editable in forms (set `editable=False`)
- Services don't share databases - cross-service data access via API calls