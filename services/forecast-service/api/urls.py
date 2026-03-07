from django.urls import path

from .views import HealthCheckView

urlpatterns = [
    # ============================================================
    # HEALTH CHECK ENDPOINTS
    # ============================================================
    # Health check for the forecast service
    # GET /api/forecast/health/
    path("health/", HealthCheckView.as_view(), name="forecast-health"),
    # ============================================================
    # FORECAST ENDPOINTS
    # ============================================================
    # Forecast endpoints are handled by deep_learning.api.urls
    # See: /api/forecast/deep-learning/
    # ============================================================
]
