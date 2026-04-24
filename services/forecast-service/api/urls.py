from django.urls import path

from .monitoring import MonitoringSummaryView
from .views import HealthCheckView, predict, predict_air

urlpatterns = [
    path("", predict, name="predict"),
    path("air/", predict_air, name="predict-air"),
    path("health/", HealthCheckView.as_view(), name="forecast-health"),
    path(
        "admin/monitoring-summary/",
        MonitoringSummaryView.as_view(),
        name="admin-monitoring-summary",
    ),
]
