from datetime import datetime
import time
import traceback

from django.utils import timezone
from rest_framework import status
from rest_framework.decorators import api_view
from rest_framework.response import Response
from rest_framework.views import APIView

from .air_inference import run_air_inference
from .inference import run_inference
from .models import AirPrediction, HazardAlert, Prediction
from .services import load_air_model, load_model


class HealthCheckView(APIView):
    authentication_classes = []
    permission_classes = []

    def get(self, request):
        return Response(
            {
                "service": "forecast-service",
                "status": "healthy",
                "message": "Forecast service is running.",
            }
        )


def _get_province_from_request(request):
    return request.data.get("province") or request.query_params.get("province_name")


def _parse_hazard_timestamp(value):
    dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if timezone.is_naive(dt):
        return timezone.make_aware(dt)
    return dt


@api_view(["GET", "POST"])
def predict(request):
    print("="*40)
    print("API WEATHER CALLED")
    province = _get_province_from_request(request)

    start_total = time.time()

    if not province:
        return Response({"error": "province required"}, status=400)

    try:
        t0 = time.time()
        model, ckpt = load_model()
        print(f"load_weather_model: {time.time() - t0:.2f}s")

        t1 = time.time()
        result = run_inference(model, ckpt, province)
        print(f"inference_weather: {time.time() - t1:.2f}s")

        t2 = time.time()
        prediction_rows = [
            Prediction(
                province=row["province"],
                target_timestamp=datetime.fromisoformat(row["target_timestamp"]),
                horizon_hour=row["horizon_hour"],
                temperature=row["temperature"],
                rain_probability=row["rain_probability"],
                rain_class=row["rain_class"],
                created_at=timezone.make_aware(
                    datetime.fromisoformat(row["created_at"])
                ),
            )
            for row in result["predictions"]
        ]
        print(f"build_rows_weather: {time.time() - t2:.2f}s")

        t3 = time.time()
        Prediction.objects.bulk_create(
            prediction_rows,
            update_conflicts=True,
            update_fields=[
                "horizon_hour",
                "temperature",
                "rain_probability",
                "rain_class",
                "created_at",
            ],
            unique_fields=["province", "created_at", "target_timestamp"],
        )
        print(f"bulk_create_weather: {time.time() - t3:.2f}s")
        print(f"TOTAL TIME WEATHER: {time.time() - start_total:.2f}s")
        print("="*40)
        return Response(result)

    except Exception as exc:
        print("ERROR:", str(exc))
        traceback.print_exc()
        return Response(
            {"error": str(exc)},
            status=status.HTTP_500_INTERNAL_SERVER_ERROR,
        )



AIR_MODEL_CACHE = None


def get_air_model_cache():
    global AIR_MODEL_CACHE
    if AIR_MODEL_CACHE is None:
        print("Initializing AIR_MODEL_CACHE")
        AIR_MODEL_CACHE = load_air_model()
    return AIR_MODEL_CACHE


@api_view(["GET", "POST"])
def predict_air(request):
    print("="*40)
    print("API AIR CALLED")
    province = _get_province_from_request(request)

    start_total = time.time()

    if not province:
        return Response({"error": "province required"}, status=400)

    try:
        t0 = time.time()
        ckpt = get_air_model_cache()
        print(f"load_air_model: {time.time() - t0:.2f}s")

        t1 = time.time()
        result = run_air_inference(ckpt, province)
        print(f"inference: {time.time() - t1:.2f}s")

        t2 = time.time()
        prediction_rows = [
            AirPrediction(
                forecast_id=row["forecast_id"],
                province=row["province"],
                created_at=datetime.fromisoformat(row["created_at"]),
                forecast_horizon_hours=row["forecast_horizon_hours"],
                forecast_horizon_days=row["forecast_horizon_days"],
                latest_observation_timestamp=datetime.fromisoformat(
                    row["latest_observation_timestamp"]
                ),
                target_timestamp=datetime.fromisoformat(row["target_timestamp"]),
                horizon_hour=row["horizon_hour"],
                aqi=row["aqi"],
            )
            for row in result["predictions"]
        ]
        print(f"build_rows: {time.time() - t2:.2f}s")

        t3 = time.time()
        AirPrediction.objects.bulk_create(prediction_rows)
        print(f"bulk_create: {time.time() - t3:.2f}s")

        print(f"TOTAL TIME: {time.time() - start_total:.2f}s")
        print("="*40)
        return Response(result)
    except Exception as exc:
        print("ERROR:", str(exc))
        traceback.print_exc()
        return Response(
            {"error": str(exc)},
            status=status.HTTP_500_INTERNAL_SERVER_ERROR,
        )

@api_view(["GET", "POST"])
def hazard_alerts(request):
    if request.method == "GET":
        alerts = HazardAlert.objects.all()[:200]
        return Response(
            [
                {
                    "id": alert.id,
                    "province": alert.province,
                    "type": alert.type,
                    "severity": alert.severity,
                    "alert_value": float(alert.alert_value),  # ✅ added
                    "timestamp": alert.timestamp.isoformat(),
                    "date": alert.date,
                    "description": alert.description,
                }
                for alert in alerts
            ]
        )

    payload = request.data
    items = payload if isinstance(payload, list) else payload.get("hazards", [payload])

    if not items:
        return Response({"error": "hazards payload required"}, status=400)

    try:
        rows = [
            HazardAlert(
                id=item["id"],
                province=item["province"],
                type=item["type"],
                severity=item["severity"],
                alert_value=item["alert_value"],  # ✅ added
                timestamp=_parse_hazard_timestamp(item["timestamp"]),
                date=item["date"],
                description=item["description"],
            )
            for item in items
        ]

        HazardAlert.objects.bulk_create(
            rows,
            update_conflicts=True,
            update_fields=[
                "province",
                "type",
                "severity",
                "alert_value",  # ✅ added
                "timestamp",
                "date",
                "description",
            ],
            unique_fields=["id"],
        )

        return Response(
            {"saved": len(rows), "message": "Hazard alerts saved successfully."},
            status=status.HTTP_201_CREATED,
        )
    except KeyError as exc:
        return Response(
            {"error": f"missing field: {exc.args[0]}"},
            status=status.HTTP_400_BAD_REQUEST,
        )
    except Exception as exc:
        print("ERROR:", str(exc))
        traceback.print_exc()
        return Response(
            {"error": str(exc)},
            status=status.HTTP_500_INTERNAL_SERVER_ERROR,
        )