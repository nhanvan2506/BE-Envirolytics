from django.contrib import admin
from django.http import JsonResponse
from django.urls import include, path


def home(request):
    return JsonResponse(
        {
            "service": "forecast-service",
            "status": "healthy",
            "message": "API is running. Use POST /api/forecast/ for prediction.",
            "endpoints": {
                "forecast": "/api/forecast/",
                "air_forecast": "/api/forecast/air/",
                "health": "/api/forecast/health/",
                "admin_monitoring": "/api/forecast/admin/monitoring-summary/",
            },
            "model_version": "lstm_incremental",
        }
    )


urlpatterns = [
    path("", include("django_prometheus.urls")),
    path("", home, name="home"),
    path("admin/", admin.site.urls),
    path("api/forecast/", include("api.urls")),
]
