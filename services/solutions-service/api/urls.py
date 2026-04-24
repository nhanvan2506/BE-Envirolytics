from django.urls import path

from .monitoring import MonitoringSummaryView
from .views import (
    AuditLogListView,
    HealthCheckView,
    RecommendationGenerateView,
    RecommendationRequestDetailView,
    RecommendationRequestListView,
    ScenarioEvaluateView,
)

urlpatterns = [
    path("health/", HealthCheckView.as_view(), name="health-check"),
    path(
        "admin/monitoring-summary/",
        MonitoringSummaryView.as_view(),
        name="admin-monitoring-summary",
    ),
    path(
        "recommendations/generate/",
        RecommendationGenerateView.as_view(),
        name="recommendation-generate",
    ),
    path(
        "recommendations/",
        RecommendationRequestListView.as_view(),
        name="recommendation-list",
    ),
    path(
        "recommendations/<uuid:id>/",
        RecommendationRequestDetailView.as_view(),
        name="recommendation-detail",
    ),
    path(
        "scenarios/evaluate/",
        ScenarioEvaluateView.as_view(),
        name="scenario-evaluate",
    ),
    path("audit-logs/", AuditLogListView.as_view(), name="audit-log-list"),
]
