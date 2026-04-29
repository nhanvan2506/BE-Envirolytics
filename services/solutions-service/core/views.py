from rest_framework import status
from rest_framework.decorators import api_view
from rest_framework.response import Response

from solution_model import generate_solutions, query_weather_context


def _request_value(request, key, default=None):
    return request.data.get(key) or request.query_params.get(key) or default


@api_view(["GET"])
def health(request):
    return Response(
        {
            "service": "solutions-service",
            "status": "healthy",
            "endpoints": {
                "health": "/",
                "solutions": "/api/solutions/",
                "context": "/api/solutions/context/",
            },
        }
    )


@api_view(["GET", "POST"])
def solutions_context(request):
    province = _request_value(request, "province")
    forecast_time = _request_value(request, "forecast_time")
    metric = _request_value(request, "metric", "temperature")

    if not province:
        return Response(
            {"error": "province required"},
            status=status.HTTP_400_BAD_REQUEST,
        )

    try:
        weather = query_weather_context(
            province=province,
            forecast_time=forecast_time,
            metric=metric,
        )

        payload = {
            "id": weather["id"],
            "province": weather["province"],
            "type": weather["type"],
            "severity": weather["severity"],
            "alert_value": weather["alert_value"],
            "forecast_time": (
                weather["forecast_time"].isoformat()
                if hasattr(weather["forecast_time"], "isoformat")
                else weather["forecast_time"]
            ),
            "date": weather["date"],
            "description": weather["description"],
        }

        return Response(payload, status=status.HTTP_200_OK)

    except Exception as exc:
        return Response(
            {"error": str(exc)},
            status=status.HTTP_400_BAD_REQUEST,
        )


@api_view(["GET", "POST"])
def solutions(request):
    province = _request_value(request, "province")
    forecast_time = _request_value(request, "forecast_time")
    metric = _request_value(request, "metric", "temperature")
    alert_value = _request_value(request, "alert_value")
    severity = _request_value(request, "severity")
    description = _request_value(request, "description")
    alert_type = _request_value(request, "type")

    if not province:
        return Response({"error": "province required"}, status=status.HTTP_400_BAD_REQUEST)

    if metric not in {"temperature", "rain_probability", "air_quality"}:
        return Response(
            {
                "error": "metric must be one of: temperature, rain_probability, air_quality"
            },
            status=status.HTTP_400_BAD_REQUEST,
        )

    try:
        parsed_alert_value = (
            float(alert_value)
            if alert_value is not None
            else None
        )
    except ValueError:
        return Response(
            {"error": "alert_value must be a number"},
            status=status.HTTP_400_BAD_REQUEST,
        )

    try:
        result = generate_solutions(
            province,
            forecast_time,
            metric,
            alert_value=parsed_alert_value,
            severity=severity,
            description=description,
            alert_type=alert_type,
        )
        return Response(result, status=status.HTTP_200_OK)
    except Exception as exc:
        return Response({"error": str(exc)}, status=status.HTTP_400_BAD_REQUEST)
