from rest_framework import status
from rest_framework.response import Response
from rest_framework.views import APIView

from api.inference import run_inference
from api.services import load_model


class ForecastAPIView(APIView):
    def post(self, request):
        province_name = request.data.get("province_name") or request.data.get("province")

        if not province_name:
            return Response(
                {"error": "province_name is required"},
                status=status.HTTP_400_BAD_REQUEST,
            )

        try:
            model, ckpt = load_model()
            result = run_inference(model, ckpt, province_name)
            return Response({"status": "success", "forecast": result})
        except Exception as e:
            return Response(
                {"error": str(e)},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR,
            )

    def get(self, request):
        province_name = request.query_params.get("province_name") or request.query_params.get("province")

        if not province_name:
            return Response(
                {"error": "province_name query param is required"},
                status=status.HTTP_400_BAD_REQUEST,
            )

        try:
            model, ckpt = load_model()
            result = run_inference(model, ckpt, province_name)
            return Response(result)
        except Exception as e:
            return Response({"error": str(e)}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)
