from django.urls import path

from .views import ForecastAPIView

urlpatterns = [
    # ============================================================
    # DEEP LEARNING FORECAST ENDPOINTS
    # ============================================================
    # Run forecast prediction using LSTM model
    # GET/POST /api/forecast/deep-learning/
    path("", ForecastAPIView.as_view(), name="forecast-predict"),
]
