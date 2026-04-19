from datetime import datetime

from rest_framework import status
from rest_framework.decorators import api_view
from rest_framework.response import Response
from django.utils import timezone

from .inference import run_inference
from .models import Prediction
from .services import load_model

@api_view(["POST"])
def predict(request):
    province = request.data.get("province")

    if not province:
        return Response({"error": "province required"}, status=400)

    try:
        model, ckpt = load_model()
        result = run_inference(model, ckpt, province)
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

        return Response(result)

    except Exception as e:
        return Response({"error": str(e)}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)
