from django.contrib import admin
from django.http import JsonResponse
from django.urls import path

from api.views import predict
from deep_learning.api.views import ForecastAPIView


def home(request):
    return JsonResponse(
        {
            "service": "forecast-service",
            "status": "healthy",
            "message": "API is running. Use POST /api/forecast/ for prediction.",
            "endpoints": {
                "forecast": "/api/forecast/",
                "docs": "/api/schema/swagger-ui/",
            },
            "model_version": "lstm_incremental",
        }
    )


urlpatterns = [
    path("", home, name="home"),
    path("api/forecast/", ForecastAPIView.as_view(), name="forecast-weather"),
    path("admin/", admin.site.urls),
    path("predict/", predict, name="predict"),
]
