from django.contrib import admin
from django.http import JsonResponse
from django.urls import path

from api.views import hazard_alerts, predict, predict_air
# from deep_learning.api.views import ForecastAPIView


def home(request):
    return JsonResponse(
        {
            "service": "forecast-service",
            "status": "healthy",
            "message": "API is running. Use POST /api/forecast/ for prediction.",
            "endpoints": {
                "forecast": "/api/forecast/weather/",
                "air_forecast": "/api/forecast/air/",
                "docs": "/api/schema/swagger-ui/",
            },
            "model_version": "lstm_incremental",
        }
    )


urlpatterns = [
    path("", home, name="home"),
    path("admin/", admin.site.urls),
    path("api/forecast/weather/", predict, name="predict"),
    path("api/forecast/air/", predict_air, name="predict-air"),
    path("api/forecast/hazards/", hazard_alerts, name="hazard-alerts"),
]
