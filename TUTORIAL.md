# BE-Envirolytics

Back-end for Envirolytics – environmental analytics and reporting services for ingesting data, running forecasts/what-if scenarios, and notifying agencies.

## Table of Contents

- [Project Structure](#project-structure)
- [Quick Start](#quick-start)
- [Building a New Microservice](#building-a-new-microservice)
- [JWT Authentication Integration](#jwt-authentication-integration)
- [Architecture Overview](#architecture-overview)
- [Deployment](#deployment)

---

## Project Structure

```
BE-Envirolytics/
├── services/
│   ├── auth-service/          # Authentication & JWT token management
│   ├── data-service/          # Data ingestion and management
│   ├── monitoring-service/    # Monitoring and alerts
│   └── [your-service]/        # New microservices follow this pattern
├── nginx/
│   └── nginx.conf             # API Gateway configuration
├── shared/                    # Shared utilities and helpers
├── docker-compose.yml         # Service orchestration
├── .env                       # Environment variables
└── README.md
```

---

## Quick Start

### Prerequisites

- Docker & Docker Compose
- Python 3.11+
- PostgreSQL (or SQLite for development)

### Running the Project

```bash
# Clone the repository
git clone <repo-url>
cd BE-Envirolytics

# Create environment file
cp .env.example .env

# Start all services
docker-compose up -d

# Check service health
curl http://localhost/health
```

### Environment Variables

Create a `.env` file in the root directory:

```env
# Auth Service
SECRET_KEY=your-super-secret-key-change-in-production
DEBUG=True
ALLOWED_HOSTS=localhost,127.0.0.1
JWT_ACCESS_TOKEN_LIFETIME=15
JWT_REFRESH_TOKEN_LIFETIME=1

# Database
DATABASE_URL=postgresql://user:password@postgres:5432/envirolytics_db

# Services
AUTH_SERVICE_URL=http://auth-service:8000
DATA_SERVICE_URL=http://data-service:8001
MONITORING_SERVICE_URL=http://monitoring-service:8002
```

---

## Building a New Microservice

Follow this guide to create a new microservice (e.g., `data-service`, `monitoring-service`).

### Step 1: Create the Service Directory Structure

```bash
mkdir -p services/your-service/{your_app,apps}
touch services/your-service/requirements.txt
touch services/your-service/manage.py
touch services/your-service/Dockerfile
```

Your service structure should look like:

```
services/your-service/
├── your_app/                      # Django app (business logic)
│   ├── __init__.py
│   ├── apps.py
│   ├── models.py
│   ├── views.py
│   ├── serializers.py
│   ├── urls.py
│   ├── permissions.py
│   ├── migrations/
│   └── tests.py
├── apps/                          # Django project (settings)
│   ├── __init__.py
│   ├── settings.py
│   ├── urls.py
│   ├── wsgi.py
│   └── asgi.py
├── manage.py
├── Dockerfile
└── requirements.txt
```

### Step 2: Create Requirements File

```services/your-service/requirements.txt#L1-10
Django>=4.2
djangorestframework
django-environ
psycopg2-binary
uuid6
djangorestframework-simplejwt
requests
```

### Step 3: Create Django Settings

```services/your-service/apps/settings.py#L1-100
from pathlib import Path
from datetime import timedelta
import environ

BASE_DIR = Path(__file__).resolve().parent.parent

env = environ.Env()
environ.Env.read_env(BASE_DIR.parent.parent / ".env")

SECRET_KEY = env("SECRET_KEY")
DEBUG = env.bool("DEBUG", default=False)
ALLOWED_HOSTS = env.list('ALLOWED_HOSTS', default=['localhost'])

INSTALLED_APPS = [
    'django.contrib.admin',
    'django.contrib.auth',
    'django.contrib.contenttypes',
    'django.contrib.sessions',
    'django.contrib.messages',
    'django.contrib.staticfiles',
    'rest_framework',
    'rest_framework_simplejwt',
    'your_app',  # Replace with your app name
]

REST_FRAMEWORK = {
    'DEFAULT_AUTHENTICATION_CLASSES': (
        'rest_framework_simplejwt.authentication.JWTAuthentication',
    ),
}

SIMPLE_JWT = {
    'ACCESS_TOKEN_LIFETIME': timedelta(minutes=env.int('JWT_ACCESS_TOKEN_LIFETIME', default=15)),
    'REFRESH_TOKEN_LIFETIME': timedelta(days=env.int('JWT_REFRESH_TOKEN_LIFETIME', default=1)),
    'ALGORITHM': 'HS256',
    'SIGNING_KEY': SECRET_KEY,
    'AUTH_HEADER_TYPES': ('Bearer',),
}

MIDDLEWARE = [
    'django.middleware.security.SecurityMiddleware',
    'django.contrib.sessions.middleware.SessionMiddleware',
    'django.middleware.common.CommonMiddleware',
    'django.middleware.csrf.CsrfViewMiddleware',
    'django.contrib.auth.middleware.AuthenticationMiddleware',
    'django.contrib.messages.middleware.MessageMiddleware',
    'django.middleware.clickjacking.XFrameOptionsMiddleware',
]

ROOT_URLCONF = 'apps.urls'

TEMPLATES = [
    {
        'BACKEND': 'django.template.backends.django.DjangoTemplates',
        'DIRS': [],
        'APP_DIRS': True,
        'OPTIONS': {
            'context_processors': [
                'django.template.context_processors.request',
                'django.template.context_processors.debug',
                'django.template.context_processors.http',
                'django.template.context_processors.media',
                'django.template.context_processors.static',
                'django.template.context_processors.tz',
                'django.contrib.auth.context_processors.auth',
                'django.contrib.messages.context_processors.messages',
            ],
        },
    },
]

WSGI_APPLICATION = 'apps.wsgi.application'

DATABASES = {
    'default': {
        'ENGINE': 'django.db.backends.postgresql',
        'NAME': env('DB_NAME', default='your_service_db'),
        'USER': env('DB_USER', default='postgres'),
        'PASSWORD': env('DB_PASSWORD', default='password'),
        'HOST': env('DB_HOST', default='postgres'),
        'PORT': env('DB_PORT', default='5432'),
    }
}

AUTH_PASSWORD_VALIDATORS = [
    {'NAME': 'django.contrib.auth.password_validation.UserAttributeSimilarityValidator'},
    {'NAME': 'django.contrib.auth.password_validation.MinimumLengthValidator'},
    {'NAME': 'django.contrib.auth.password_validation.CommonPasswordValidator'},
    {'NAME': 'django.contrib.auth.password_validation.NumericPasswordValidator'},
]

LANGUAGE_CODE = 'en-us'
TIME_ZONE = 'UTC'
USE_I18N = True
USE_TZ = True

STATIC_URL = '/static/'
DEFAULT_AUTO_FIELD = 'django.db.models.BigAutoField'
```

### Step 4: Create Main URLs File

```services/your-service/apps/urls.py#L1-20
from django.urls import path, include
from django.contrib import admin

urlpatterns = [
    path('admin/', admin.site.urls),
    path('api/your-service/', include('your_app.urls')),
]
```

### Step 5: Create App URLs File

```services/your-service/your_app/urls.py#L1-15
from django.urls import path
from . import views

urlpatterns = [
    # Example endpoints - replace with your actual endpoints
    path('data/', views.DataListCreateView.as_view(), name='data-list'),
    path('data/<int:id>/', views.DataDetailView.as_view(), name='data-detail'),
]
```

### Step 6: Create Models

```services/your-service/your_app/models.py#L1-50
from django.db import models
from uuid import uuid4

class YourModel(models.Model):
    """
    Example model for your service.
    Replace with your actual business logic models.
    """
    id = models.UUIDField(primary_key=True, default=uuid4, editable=False)
    
    # User context (comes from Nginx headers)
    created_by_user_id = models.UUIDField(help_text="User ID from auth-service")
    
    # Your data fields
    name = models.CharField(max_length=255)
    description = models.TextField(blank=True)
    
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    
    class Meta:
        ordering = ['-created_at']
    
    def __str__(self):
        return self.name
```

### Step 7: Create Serializers

```services/your-service/your_app/serializers.py#L1-30
from rest_framework import serializers
from .models import YourModel

class YourModelSerializer(serializers.ModelSerializer):
    class Meta:
        model = YourModel
        fields = [
            'id',
            'name',
            'description',
            'created_by_user_id',
            'created_at',
            'updated_at',
        ]
        read_only_fields = ['id', 'created_at', 'updated_at']
```

### Step 8: Create Views with Authentication

```services/your-service/your_app/views.py#L1-80
from rest_framework import generics, status
from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from .models import YourModel
from .serializers import YourModelSerializer


class DataListCreateView(generics.ListCreateAPIView):
    """
    List all data or create new data.
    
    JWT Authentication:
    - Nginx verifies the JWT token
    - Adds X-User-ID header with user's UUID
    - Add X-Username header with username
    - Add X-User-Role header with user role
    """
    queryset = YourModel.objects.all()
    serializer_class = YourModelSerializer
    permission_classes = [AllowAny]  # Nginx handles auth validation
    
    def perform_create(self, serializer):
        """
        Called when creating a new object.
        Extract user info from headers set by Nginx.
        """
        user_id = self.request.META.get('HTTP_X_USER_ID')
        
        if not user_id:
            return Response(
                {'error': 'Missing user information'},
                status=status.HTTP_401_UNAUTHORIZED
            )
        
        serializer.save(created_by_user_id=user_id)
    
    def get_queryset(self):
        """
        Optional: Filter data by user or role.
        """
        user_role = self.request.META.get('HTTP_X_USER_ROLE')
        
        # Admins see all data
        if user_role == 'ADMIN':
            return YourModel.objects.all()
        
        # Regular users see only their own data
        user_id = self.request.META.get('HTTP_X_USER_ID')
        return YourModel.objects.filter(created_by_user_id=user_id)


class DataDetailView(generics.RetrieveUpdateDestroyAPIView):
    """
    Retrieve, update, or delete a specific data object.
    """
    queryset = YourModel.objects.all()
    serializer_class = YourModelSerializer
    lookup_field = 'id'
    permission_classes = [AllowAny]
    
    def check_object_permissions(self, request, obj):
        """
        Verify user owns the object or is an admin.
        """
        user_id = request.META.get('HTTP_X_USER_ID')
        user_role = request.META.get('HTTP_X_USER_ROLE')
        
        if user_role == 'ADMIN':
            return  # Admin can access anything
        
        if str(obj.created_by_user_id) != str(user_id):
            return Response(
                {'error': 'You do not have permission to access this resource'},
                status=status.HTTP_403_FORBIDDEN
            )
```

### Step 9: Create Dockerfile

```services/your-service/Dockerfile#L1-25
FROM python:3.11-slim

WORKDIR /app

# Install system dependencies
RUN apt-get update && apt-get install -y libpq-dev gcc && rm -rf /var/lib/apt/lists/*

# Copy requirements and install dependencies
COPY services/your-service/requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Copy service code
COPY services/your-service/ .

# Copy shared utilities if needed
COPY shared/ /app/shared/

# Run migrations and start server
CMD ["sh", "-c", "python manage.py migrate && python manage.py runserver 0.0.0.0:8001"]
```

### Step 10: Add to Docker Compose

Update your `docker-compose.yml` to include the new service:

```docker-compose.yml#L50-70
  your-service:
    build:
      context: .
      dockerfile: services/your-service/Dockerfile
    container_name: your-service
    environment:
      - DEBUG=False
      - SECRET_KEY=${SECRET_KEY}
      - DATABASE_URL=postgresql://${DB_USER}:${DB_PASSWORD}@postgres:5432/your_service_db
    ports:
      - "8001:8001"
    depends_on:
      - postgres
    networks:
      - envirolytics-network
    restart: unless-stopped
```

Update Nginx configuration to include your service:

```nginx/nginx.conf#L100-120
        # ==================== YOUR SERVICE (Protected) ====================
        location /api/your-service/ {
            auth_request /auth_verify;
            auth_request_set $user_id $upstream_http_x_user_id;
            auth_request_set $username $upstream_http_x_username;
            auth_request_set $user_role $upstream_http_x_user_role;

            proxy_pass http://your-service:8001;
            proxy_set_header Host $host;
            proxy_set_header X-Real-IP $remote_addr;
            proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
            proxy_set_header X-Forwarded-Proto $scheme;
            proxy_set_header X-User-ID $user_id;
            proxy_set_header X-Username $username;
            proxy_set_header X-User-Role $user_role;
            proxy_set_header Authorization $http_authorization;
        }
```

---

## JWT Authentication Integration

### How JWT Authentication Works in This Architecture

```
┌─────────────────────────────────────────────────────────────────┐
│                          Client Application                      │
│                                                                   │
│  1. Sends credentials to /api/auth/token/                        │
│  2. Receives JWT token in response                               │
│  3. Includes JWT in Authorization header for all requests        │
└──────────────────────┬──────────────────────────────────────────┘
                       │
                       │ Authorization: Bearer <JWT>
                       ▼
┌──────────────────────────────────────────────────────────────────┐
│                    Nginx Reverse Proxy (Port 80)                 │
│                                                                   │
│  1. Intercepts request                                           │
│  2. Extracts JWT from Authorization header                       │
│  3. Calls internal /auth_verify endpoint                         │
│  4. Waits for response before forwarding                         │
└──────────────────┬───────────────────────────────────────────────┘
                   │
                   │ Forwards JWT for verification
                   ▼
┌──────────────────────────────────────────────────────────────────┐
│                      Auth Service (Port 8000)                    │
│                                                                   │
│  /api/auth/verify/  (Internal endpoint)                          │
│  ├─ Validates JWT signature                                      │
│  ├─ Checks token expiration                                      │
│  └─ Returns 200 with user info OR 401 if invalid                │
└──────────────────┬───────────────────────────────────────────────┘
                   │
         ┌─────────▼──────────┐
         │ Valid? (200 OK)    │
         └─────────┬──────────┘
                   │
       ┌───────────▼─────────────────┐
       │ YES: Add headers & forward  │
       │ NO: Return 401 Unauthorized │
       └───────────┬─────────────────┘
                   │
                   │ X-User-ID: <uuid>
                   │ X-Username: <name>
                   │ X-User-Role: <role>
                   │ Authorization: Bearer <JWT>
                   ▼
┌──────────────────────────────────────────────────────────────────┐
│             Your Microservice (e.g., data-service)               │
│                                                                   │
│  Reads user context from headers:                                │
│  user_id = request.META.get('HTTP_X_USER_ID')                   │
│  username = request.META.get('HTTP_X_USERNAME')                  │
│  role = request.META.get('HTTP_X_USER_ROLE')                    │
│                                                                   │
│  Implements business logic with user context                     │
└──────────────────────────────────────────────────────────────────┘
```

### Step 1: Authenticate (Get JWT Token)

```bash
curl -X POST http://localhost/api/auth/token/ \
  -H "Content-Type: application/json" \
  -d '{
    "username": "john_doe",
    "password": "password123"
  }'
```

**Response:**

```json
{
  "refresh": "eyJ0eXAiOiJKV1QiLCJhbGc...",
  "access": "eyJ0eXAiOiJKV1QiLCJhbGc...",
  "username": "john_doe",
  "first_name": "John",
  "id": "550e8400-e29b-41d4-a716-446655440000"
}
```

### Step 2: Use JWT in Your Requests

Include the `access` token in the `Authorization` header:

```bash
curl -X GET http://localhost/api/your-service/data/ \
  -H "Authorization: Bearer eyJ0eXAiOiJKV1QiLCJhbGc..."
```

### Step 3: Handle User Context in Your Views

```services/your-service/your_app/views.py#L1-40
from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework import status

@api_view(['GET'])
@permission_classes([AllowAny])  # Nginx already validated JWT
def get_user_data(request):
    """
    Extract user information from headers set by Nginx.
    These headers are only present if JWT was valid.
    """
    # Get user info from Nginx headers
    user_id = request.META.get('HTTP_X_USER_ID')
    username = request.META.get('HTTP_X_USERNAME')
    user_role = request.META.get('HTTP_X_USER_ROLE')
    
    # Validate headers exist
    if not all([user_id, username, user_role]):
        return Response(
            {'error': 'Missing authentication headers'},
            status=status.HTTP_401_UNAUTHORIZED
        )
    
    # Your business logic here
    return Response({
        'message': f'Hello, {username}!',
        'user_id': user_id,
        'role': user_role,
    }, status=status.HTTP_200_OK)
```

### Step 4: Refresh Token

Tokens expire after 15 minutes (configurable). Refresh them with:

```bash
curl -X POST http://localhost/api/auth/token/refresh/ \
  -H "Content-Type: application/json" \
  -d '{
    "refresh": "eyJ0eXAiOiJKV1QiLCJhbGc..."
  }'
```

---

## Architecture Overview

### Service Responsibilities

| Service | Port | Purpose |
|---------|------|---------|
| **auth-service** | 8000 | User authentication, JWT generation, token verification |
| **data-service** | 8001 | Data ingestion, storage, and retrieval |
| **monitoring-service** | 8002 | Monitoring, alerts, and reporting |
| **nginx** | 80 | API Gateway, request routing, JWT validation |
| **postgres** | 5432 | Shared or service-specific databases |

### Key Features

- **Centralized Authentication**: All JWT validation happens via `auth-service`
- **API Gateway**: Nginx handles routing and enforces authentication
- **Stateless Design**: Services don't store user sessions
- **Scalable**: Services can be scaled independently
- **User Context Propagation**: User info passed via headers to all services

---

## Common Tasks

### Creating a New Endpoint

```services/your-service/your_app/views.py#L1-35
from rest_framework import generics
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework import status

class MyDataListView(generics.ListCreateAPIView):
    permission_classes = [AllowAny]  # Nginx validates JWT
    
    def get(self, request, *args, **kwargs):
        # Get user from headers
        user_id = request.META.get('HTTP_X_USER_ID')
        username = request.META.get('HTTP_X_USERNAME')
        
        # Your logic here
        data = self.fetch_user_data(user_id)
        
        return Response({
            'data': data,
            'user': username
        }, status=status.HTTP_200_OK)
    
    def fetch_user_data(self, user_id):
        # Query your database
        pass
```

### Checking User Role

```services/your-service/your_app/views.py#L1-30
def is_admin(request):
    """Check if user is an admin"""
    return request.META.get('HTTP_X_USER_ROLE') == 'ADMIN'

def get_user_id(request):
    """Get authenticated user's UUID"""
    return request.META.get('HTTP_X_USER_ID')

@api_view(['DELETE'])
@permission_classes([AllowAny])
def delete_resource(request, resource_id):
    if not is_admin(request):
        return Response(
            {'error': 'Only admins can delete'},
            status=status.HTTP_403_FORBIDDEN
        )
    # Delete logic here
    return Response(status=status.HTTP_204_NO_CONTENT)
```

### Filtering by User

```services/your-service/your_app/views.py#L1-25
class UserDataListView(generics.ListAPIView):
    permission_classes = [AllowAny]
    
    def get_queryset(self):
        user_id = self.request.META.get('HTTP_X_USER_ID')
        user_role = self.request.META.get('HTTP_X_USER_ROLE')
        
        queryset = MyModel.objects.all()
        
        # Admins see everything
        if user_role == 'ADMIN':
            return queryset
        
        # Regular users see only their data
        return queryset.filter(created_by_user_id=user_id)
```

---

## Deployment

### Production Checklist

- [ ] Set `DEBUG=False` in `.env`
- [ ] Use a strong `SECRET_KEY`
- [ ] Set `ALLOWED_HOSTS` to your domain
- [ ] Use PostgreSQL (not SQLite)
- [ ] Set up HTTPS with certificates
- [ ] Configure proper logging
- [ ] Set up monitoring and alerts
- [ ] Backup databases regularly

### Build and Push Docker Images

```bash
# Build services
docker-compose build

# Push to registry
docker tag auth-service:latest your-registry/auth-service:latest
docker push your-registry/auth-service:latest
```

### Deploy to Production

```bash
# Pull latest images
docker-compose pull

# Start services
docker-compose up -d

# Check health
curl https://your-domain/health
```

---

## Troubleshooting

### 401 Unauthorized on Protected Endpoints

**Problem**: Getting 401 even with valid JWT

**Solutions**:
1. Verify JWT is included in `Authorization: Bearer <token>` header
2. Check token hasn't expired
3. Verify Nginx auth_request endpoint is working: `curl http://localhost/api/auth/verify/`
4. Check Nginx logs: `docker logs nginx-gateway`

### Missing User Headers

**Problem**: `HTTP_X_USER_ID` is None in views

**Solutions**:
1. Ensure JWT is valid (request `/api/auth/verify/`)
2. Check Nginx configuration has `auth_request` directive
3. Verify `auth_request_set` directives are present in Nginx config
4. Check auth-service logs

### Service Can't Connect to Postgres

**Problem**: Database connection errors

**Solutions**:
1. Verify postgres container is running: `docker ps | grep postgres`
2. Check DATABASE_URL in `.env` is correct
3. Ensure all services are on same network: `docker network ls`
4. Check postgres logs: `docker logs postgres-auth`

---

## Contributing

When adding new services:

1. Follow the directory structure in `services/your-service/`
2. Use JWT authentication via Nginx (no session storage)
3. Read user context from `HTTP_X_USER_*` headers
4. Add service to `docker-compose.yml`
5. Update Nginx configuration
6. Document new endpoints in service README

---

## API Reference

### Auth Service Endpoints

| Method | Endpoint | Auth | Purpose |
|--------|----------|------|---------|
| POST | `/api/auth/token/` | None | Get JWT tokens (login) |
| POST | `/api/auth/token/refresh/` | None | Refresh expired access token |
| GET | `/api/auth/verify/` | JWT | Internal verification (Nginx only) |
| POST | `/api/auth/users/` | None | Register new user |
| GET | `/api/auth/users/` | ADMIN | List all users |
| GET | `/api/auth/users/<id>/` | JWT | Get user details |
| PUT | `/api/auth/users/<id>/` | JWT | Update user |
| DELETE | `/api/auth/users/<id>/` | JWT | Delete user |

---

## Support

For issues or questions:
1. Check logs: `docker logs <service-name>`
2. Review this README's Troubleshooting section
3. Create an issue in the repository