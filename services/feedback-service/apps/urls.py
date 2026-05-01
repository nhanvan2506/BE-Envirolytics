"""
URL configuration for apps project.

The `urlpatterns` list routes URLs to views. For more information please see:
    https://docs.djangoproject.com/en/6.0/topics/http/urls/
Examples:
Function views
    1. Add an import:  from my_app import views
    2. Add a URL to urlpatterns:  path('', views.home, name='home')
Class-based views
    1. Add an import:  from other_app.views import Home
    2. Add a URL to urlpatterns:  path('', Home.as_view(), name='home')
Including another URLconf
    1. Import the include() function: from django.urls import include, path
    2. Add a URL to urlpatterns:  path('blog/', include('blog.urls'))
"""
# from django.contrib import admin
from django.conf import settings
from django.urls import include, path
from api.permissions import IsAdmin
from drf_spectacular.views import (
    SpectacularAPIView,
    SpectacularRedocView,
    SpectacularSwaggerView,
)


urlpatterns = [
    path('api/feedback/', include('api.urls')),
]

if settings.EXPOSE_PROMETHEUS_METRICS:
    urlpatterns.insert(0, path('', include('django_prometheus.urls')))

if settings.EXPOSE_API_SCHEMA:
    urlpatterns.append(
        path(
            'api/feedback/schema/',
            SpectacularAPIView.as_view(permission_classes=[IsAdmin]),
            name='schema',
        )
    )

if settings.EXPOSE_API_DOCS:
    urlpatterns.extend(
        [
            path(
                'api/feedback/schema/swagger-ui/',
                SpectacularSwaggerView.as_view(url_name='schema', permission_classes=[IsAdmin]),
                name='swagger-ui',
            ),
            path(
                'api/feedback/schema/redoc/',
                SpectacularRedocView.as_view(url_name='schema', permission_classes=[IsAdmin]),
                name='redoc',
            ),
        ]
    )
