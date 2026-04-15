from rest_framework import status
from rest_framework.decorators import api_view
from rest_framework.response import Response

from .inference import run_inference
from .services import load_model


@api_view(["POST"])
def predict(request):
    province = request.data.get("province")

    if not province:
        return Response({"error": "province required"}, status=400)

    try:
        model, ckpt = load_model()
        result = run_inference(model, ckpt, province)

        return Response(result)

    except Exception as e:
        return Response({"error": str(e)}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)
