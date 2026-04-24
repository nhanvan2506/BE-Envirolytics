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
from .models import AirPrediction, Prediction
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


@api_view(["GET", "POST"])
def predict(request):
    print("API WEATHER CALLED")
    province = _get_province_from_request(request)

    start_total = time.time()

    if not province:
        return Response({"error": "province required"}, status=400)

    try:
        t0 = time.time()
        model, ckpt = load_model()
        print(f"⏱ load_weather_model: {time.time() - t0:.2f}s")

        t1 = time.time()
        result = run_inference(model, ckpt, province)
        print(f"⏱ inference_weather: {time.time() - t1:.2f}s")

        t2 = time.time()
        prediction_rows = [
            Prediction(
                province=row["province"],
                target_timestamp=datetime.fromisoformat(row["target_timestamp"]),
                horizon_hour=row["horizon_hour"],
                temperature=row["temperature"],
                rain_probability=row["rain_probability"],
                rain_class=row["rain_class"],
                created_at=timezone.make_aware(datetime.fromisoformat(row["created_at"])),
            )
            for row in result["predictions"]
        ]
        print(f"⏱ build_rows_weather: {time.time() - t2:.2f}s")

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
        print(f"⏱ bulk_create_weather: {time.time() - t3:.2f}s")
        print(f"🚀 TOTAL TIME WEATHER: {time.time() - start_total:.2f}s")
        return Response(result)

    except Exception as e:
        print("❌ ERROR:", str(e))
        traceback.print_exc()
        return Response({"error": str(e)}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)


AIR_MODEL_CACHE = None


def get_air_model_cache():
    global AIR_MODEL_CACHE
    if AIR_MODEL_CACHE is None:
        print("Initializing AIR_MODEL_CACHE")
        AIR_MODEL_CACHE = load_air_model()
    return AIR_MODEL_CACHE


@api_view(["GET", "POST"])
def predict_air(request):
    print("API AIR CALLED")
    province = _get_province_from_request(request)

    start_total = time.time()

    if not province:
        return Response({"error": "province required"}, status=400)

    try:
        t0 = time.time()
        ckpt = get_air_model_cache()
        print(f"⏱ load_air_model: {time.time() - t0:.2f}s")

        t1 = time.time()
        result = run_air_inference(ckpt, province)
        print(f"⏱ inference: {time.time() - t1:.2f}s")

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
        print(f"⏱ build_rows: {time.time() - t2:.2f}s")

        t3 = time.time()
        AirPrediction.objects.bulk_create(prediction_rows)
        print(f"⏱ bulk_create: {time.time() - t3:.2f}s")

        print(f"🚀 TOTAL TIME: {time.time() - start_total:.2f}s")
        return Response(result)
    except Exception as e:
        print("❌ ERROR:", str(e))
        traceback.print_exc()
        return Response({"error": str(e)}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)
