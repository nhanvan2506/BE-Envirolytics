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

from django.conf import settings
from django.urls import include, path
from drf_spectacular.views import (
    SpectacularAPIView,
    SpectacularRedocView,
    SpectacularSwaggerView,
)

urlpatterns = [
    path("api/auth/", include("api.urls")),
]

if getattr(settings, "EXPOSE_PROMETHEUS_METRICS", settings.DEBUG):
    urlpatterns.insert(0, path("", include("django_prometheus.urls")))

if getattr(settings, "EXPOSE_API_SCHEMA", settings.DEBUG):
    urlpatterns.append(path("api/auth/schema/", SpectacularAPIView.as_view(), name="schema"))

if getattr(settings, "EXPOSE_API_DOCS", settings.DEBUG):
    urlpatterns.extend(
        [
            path(
                "api/auth/schema/swagger-ui/",
                SpectacularSwaggerView.as_view(url_name="schema"),
                name="swagger-ui",
            ),
            path(
                "api/auth/schema/redoc/",
                SpectacularRedocView.as_view(url_name="schema"),
                name="redoc",
            ),
        ]
    )
