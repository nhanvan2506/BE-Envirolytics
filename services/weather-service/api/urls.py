from django.urls import path

from .views import (
    AirViewSet,
    DataProviderViewSet,
    HealthCheckView,
    IngestAPIView,
    RainfallViewSet,
    # ViewSets used as function views via .as_view(mapping)
    WeatherViewSet,
)

urlpatterns = [
    # Health check (available at /api/weather/health/)
    path("health/", HealthCheckView.as_view(), name="health-check"),
    # Ingestion endpoint
    path("ingest/", IngestAPIView.as_view(), name="ingest"),
    # Weather CRUD at root (mounted at /api/weather/)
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
    # Air CRUD (UUID primary key)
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
    # Rainfall CRUD (UUID primary key)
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
    # DataProvider CRUD (integer primary key)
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
]
