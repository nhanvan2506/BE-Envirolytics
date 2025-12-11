# Envirolytics Backend - Docker Setup & Testing Tutorial

## Prerequisites

Make sure you have:
- Docker installed
- Docker Compose installed
- cURL or Postman for testing APIs

## Project Structure

```
BE-Envirolytics/
├── docker-compose.yaml          # Main orchestration file
├── nginx/
│   └── nginx.conf               # API Gateway configuration
├── services/
│   ├── auth-service/            # Authentication microservice
│   │   ├── Dockerfile
│   │   ├── apps/
│   │   │   ├── settings.py       # Django settings with JWT config
│   │   │   └── urls.py           # URL patterns: api/auth/
│   │   └── .env
│   └── campaign-service/        # Campaign management microservice
│       ├── Dockerfile
│       ├── apps/
│       │   ├── settings.py       # Django settings with JWT config
│       │   └── urls.py           # URL patterns: api/campaign/
│       └── .env
└── .env                          # Root environment variables
```

## Environment Setup

### 1. Create `.env` file in root directory

```bash
cat > .env << 'EOF'
# Django Settings
DEBUG=True
SECRET_KEY=dev_secret_key_unsafe_change_in_production

# JWT Token Lifetimes (in minutes/days)
JWT_ACCESS_TOKEN_LIFETIME=15
JWT_REFRESH_TOKEN_LIFETIME=1

# Auth Service Database
DB_NAME=auth_db
DB_USER=auth_user
DB_PASSWORD=auth_password

# Allowed Hosts
ALLOWED_HOSTS=localhost,127.0.0.1,nginx
EOF
```

### 2. Create `.env` files in each service

**services/auth-service/.env:**
```bash
cat > services/auth-service/.env << 'EOF'
DEBUG=True
SECRET_KEY=dev_secret_key_unsafe_change_in_production
JWT_ACCESS_TOKEN_LIFETIME=15
JWT_REFRESH_TOKEN_LIFETIME=1
DB_NAME=auth_db
DB_USER=auth_user
DB_PASSWORD=auth_password
DB_HOST=auth-db
DB_PORT=5432
EOF
```

**services/campaign-service/.env:**
```bash
cat > services/campaign-service/.env << 'EOF'
DEBUG=True
SECRET_KEY=dev_secret_key_unsafe_change_in_production
JWT_ACCESS_TOKEN_LIFETIME=15
JWT_REFRESH_TOKEN_LIFETIME=1
DB_NAME=campaign_db
DB_USER=campaign_user
DB_PASSWORD=campaign_password
DB_HOST=campaign-db
DB_PORT=5432
EOF
```

## Running the Application

### 1. Start All Services

```bash
docker-compose up -d
```

**Output:**
```
[+] Running 7/7
 ✔ Network envirolytics_app-network          Created
 ✔ Volume "envirolytics_auth_db_data"        Created
 ✔ Volume "envirolytics_campaign_db_data"    Created
 ✔ Container auth-db                         Started
 ✔ Container campaign-db                     Started
 ✔ Container auth-service                    Started
 ✔ Container campaign-service                Started
 ✔ Container nginx-gateway                   Started
```

### 2. Check Service Status

**Option A: Watch containers in real-time**

```bash
watch -n 1 docker ps
```

This refreshes every 1 second. You should see:
```
CONTAINER ID   IMAGE              STATUS              PORTS
abc123...      postgres:17-alpine Up 2 minutes
def456...      postgres:17-alpine Up 2 minutes
ghi789...      custom/auth        Up 2 minutes
jkl012...      custom/campaign    Up 2 minutes
mno345...      nginx:alpine       Up 2 minutes
```

Press `q` to exit.

**Option B: One-time check**

```bash
docker ps
```

### 3. View Logs

#### View all service logs together

```bash
docker-compose logs -f
```

This shows logs from all services. Press `Ctrl+C` to exit.

#### View specific service logs

```bash
# Auth service
docker logs -f auth-service

# Campaign service
docker logs -f campaign-service

# Nginx gateway
docker logs -f nginx-gateway

# Auth database
docker logs -f auth-db
```

#### Follow logs with timestamps

```bash
docker-compose logs -f --timestamps
```

#### View last N lines

```bash
# Last 50 lines of auth-service
docker logs --tail 50 auth-service

# Last 100 lines of all services
docker-compose logs --tail 100
```

### 4. Test Health Check

```bash
curl http://localhost/health
```

Expected response:
```
healthy
```

## Testing the API

### Step 1: Register a User

```bash
curl -X POST http://localhost/api/auth/users/ \
  -H "Content-Type: application/json" \
  -d '{
    "username": "testuser",
    "password": "testpass123",
    "email": "test@example.com",
    "first_name": "Test",
    "last_name": "User",
    "role": "local_government"
  }'
```

**Response:**
```json
{
  "id": "550e8400-e29b-41d4-a716-446655440000",
  "username": "testuser",
  "email": "test@example.com",
  "first_name": "Test",
  "last_name": "User",
  "role": "local_government",
  "status": "active",
  "created_at": "2025-12-11T12:30:00Z",
  "updated_at": "2025-12-11T12:30:00Z"
}
```

### Step 2: Get JWT Token

```bash
curl -X POST http://localhost/api/auth/token/ \
  -H "Content-Type: application/json" \
  -d '{
    "username": "testuser",
    "password": "testpass123"
  }'
```

**Response:**
```json
{
  "access": "eyJ0eXAiOiJKV1QiLCJhbGciOiJIUzI1NiJ9...",
  "refresh": "eyJ0eXAiOiJKV1QiLCJhbGciOiJIUzI1NiJ9...",
  "username": "testuser",
  "first_name": "Test",
  "id": "550e8400-e29b-41d4-a716-446655440000"
}
```

**Save the `access` token** for the next steps!

### Step 3: Test Protected Endpoint (Campaign Service)

```bash
# Replace TOKEN with your access token from Step 2
curl http://localhost/api/campaign/campaigns/ \
  -H "Authorization: Bearer TOKEN"
```

Expected response (empty list if no campaigns):
```json
[]
```

### Step 4: Test Without Token (Should Fail)

```bash
curl http://localhost/api/campaign/campaigns/
```

Expected response (401 Unauthorized):
```json
{
  "detail": "Authentication credentials were not provided."
}
```

### Step 5: Test With Invalid Token (Should Fail)

```bash
curl http://localhost/api/campaign/campaigns/ \
  -H "Authorization: Bearer invalid_token"
```

Expected response (401 Unauthorized):
```json
{
  "detail": "Given token not valid for any token type"
}
```

## Useful Docker Commands

### View container details

```bash
# Inspect a specific container
docker inspect auth-service

# View container resource usage
docker stats

# Watch container stats update every 2 seconds
watch -n 2 docker stats
```

### Access container shell

```bash
# Access auth-service Django shell
docker exec -it auth-service python manage.py shell

# Access campaign-service Django shell
docker exec -it campaign-service python manage.py shell

# Access auth-db PostgreSQL
docker exec -it auth-db psql -U auth_user -d auth_db
```

### Database operations

```bash
# Run migrations manually
docker exec auth-service python manage.py migrate

# Create superuser
docker exec -it auth-service python manage.py createsuperuser

# View database tables
docker exec -it auth-db psql -U auth_user -d auth_db -c "\dt"
```

### Clean up

```bash
# Stop all services
docker-compose down

# Stop and remove volumes (WARNING: deletes data!)
docker-compose down -v

# Remove all stopped containers
docker container prune

# Remove unused images
docker image prune
```

## Troubleshooting

### Service won't start

Check logs:
```bash
docker logs auth-service
docker logs campaign-service
docker logs nginx-gateway
```

### Connection refused errors

Make sure all services are healthy:
```bash
docker ps

# Look for "Up" status, not "Restarting"
```

### Database connection errors

Check if databases are ready:
```bash
docker logs auth-db
docker logs campaign-db

# Or test connection
docker exec -it auth-db pg_isready -U auth_user
```

### Nginx routing issues

Check nginx configuration:
```bash
docker exec nginx-gateway nginx -t

# View nginx error log
docker logs nginx-gateway
```

## Development Workflow

### Hot reload code changes

The services have volume mounts for hot reload:
```yaml
volumes:
  - ./services/auth-service:/app    # Code changes reload automatically
  - ./shared:/app/shared
```

Simply edit your Python files and save — Django will reload automatically.

### Restart a single service

```bash
docker-compose restart auth-service
docker-compose restart campaign-service
```

### Rebuild a service (if dependencies change)

```bash
docker-compose up -d --build auth-service
```

## API Endpoints Summary

| Method | Endpoint | Auth Required | Purpose |
|--------|----------|---------------|---------|
| POST | `/api/auth/users/` | ❌ | Register new user |
| POST | `/api/auth/token/` | ❌ | Get JWT token |
| POST | `/api/auth/token/refresh/` | ❌ | Refresh expired token |
| GET | `/api/auth/users/{id}/` | ✅ | Get user details |
| PUT | `/api/auth/users/{id}/` | ✅ | Update user |
| DELETE | `/api/auth/users/{id}/` | ✅ | Delete user |
| GET | `/api/campaign/campaigns/` | ✅ | List campaigns |
| POST | `/api/campaign/campaigns/create/` | ✅ | Create campaign |
| GET | `/api/campaign/campaigns/{id}/` | ✅ | Get campaign details |
| GET | `/health` | ❌ | Health check |

## Security Notes

⚠️ **Development Only:**
- `SECRET_KEY` is hardcoded in `.env` — use environment secrets in production
- `DEBUG=True` exposes sensitive information — set to `False` in production
- Ports 5432, 5433 are exposed for development — remove in production
- Change default database credentials

## Next Steps

1. ✅ Services are running on Docker
2. ✅ Nginx is routing requests correctly
3. ✅ JWT authentication is working
4. Next: Add more campaign endpoints and implement permission classes
5. Next: Set up automated tests
6. Next: Deploy to production with proper SSL/TLS certificates
```