from django.urls import path

from .monitoring import MonitoringSummaryView
from .views import (
    AirViewSet,
    AuditLogListView,
    DataProviderViewSet,
    HealthCheckView,
    IngestAPIView,
    IngestAirView,
    IngestRainfallView,
    IngestWeatherView,
    MarkSyncView,
    RainfallViewSet,
    WeatherViewSet,
)

urlpatterns = [
    # Health check (available at /api/weather/health/)
    path("health/", HealthCheckView.as_view(), name="health-check"),
    path(
        "admin/monitoring-summary/",
        MonitoringSummaryView.as_view(),
        name="admin-monitoring-summary",
    ),

    # --- Generic ingestion endpoint (accepts any type in payload) ---
    path("ingest/", IngestAPIView.as_view(), name="ingest"),

    # --- Type-specific ingestion endpoints (auto-set type) ---
    path("ingest/weather/", IngestWeatherView.as_view(), name="ingest-weather"),
    path("ingest/air/", IngestAirView.as_view(), name="ingest-air"),
    path("ingest/rainfall/", IngestRainfallView.as_view(), name="ingest-rainfall"),

    # --- Weather CRUD at root (mounted at /api/weather/) ---
    path(
        "",
        WeatherViewSet.as_view({"get": "list", "post": "create"}),
        name="weather-list-create",
    ),
    path(
        "<uuid:id>/",
        WeatherViewSet.as_view(
            {
                "get": "retrieve",
                "put": "update",
                "patch": "partial_update",
                "delete": "destroy",
            }
        ),
        name="weather-detail",
    ),

    # --- Air CRUD ---
    path(
        "air/",
        AirViewSet.as_view({"get": "list", "post": "create"}),
        name="air-list-create",
    ),
    path(
        "air/<uuid:id>/",
        AirViewSet.as_view(
            {
                "get": "retrieve",
                "put": "update",
                "patch": "partial_update",
                "delete": "destroy",
            }
        ),
        name="air-detail",
    ),

    # --- Rainfall CRUD ---
    path(
        "rainfall/",
        RainfallViewSet.as_view({"get": "list", "post": "create"}),
        name="rainfall-list-create",
    ),
    path(
        "rainfall/<uuid:id>/",
        RainfallViewSet.as_view(
            {
                "get": "retrieve",
                "put": "update",
                "patch": "partial_update",
                "delete": "destroy",
            }
        ),
        name="rainfall-detail",
    ),

    # --- DataProvider CRUD ---
    path(
        "providers/",
        DataProviderViewSet.as_view({"get": "list", "post": "create"}),
        name="provider-list-create",
    ),
    path(
        "providers/<int:id>/",
        DataProviderViewSet.as_view(
            {
                "get": "retrieve",
                "put": "update",
                "patch": "partial_update",
                "delete": "destroy",
            }
        ),
        name="provider-detail",
    ),

    # --- Mark provider sync ---
    path(
        "providers/<int:id>/mark_sync/",
        MarkSyncView.as_view(),
        name="provider-mark-sync",
    ),
    path("audit-logs/", AuditLogListView.as_view(), name="audit-log-list"),
]
