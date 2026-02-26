from rest_framework.views import APIView
from rest_framework.response import Response
from rest_framework import status
import pandas as pd
from pathlib import Path

from deep_learning.predictor import predictor

DATA_PATH = Path(
    r"D:\HK252\Capstone_project\BE-Envirolytics\services\forecast-service\deep_learning\data\vietnam_weather_2025_vn_time.csv"
)

FULL_DF = pd.read_csv(DATA_PATH)
FULL_DF["timestamp"] = pd.to_datetime(FULL_DF["timestamp"])

class ForecastAPIView(APIView):

    def post(self, request):
        province_name = request.data.get("province_name")

        if not province_name:
            return Response(
                {"error": "province_name is required"},
                status=status.HTTP_400_BAD_REQUEST
            )

        try:
            df = pd.read_csv(DATA_PATH)
            df["timestamp"] = pd.to_datetime(df["timestamp"])

            # 2️⃣ Lọc theo tỉnh
            province_df = df[df["province"] == province_name]

            if province_df.empty:
                return Response(
                    {"error": f"No data found for province {province_name}"},
                    status=404
                )

            # 3️⃣ Predict
            result = predictor.predict(province_df, province_name)

            return Response({
                "status": "success",
                "forecast": result
            })

        except Exception as e:
            return Response(
                {"error": str(e)},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR
            )
    def get(self, request):
        province_name = request.query_params.get("province_name")

        if not province_name:
            return Response(
                {"error": "province_name query param is required"},
                status=400
            )

        province_df = FULL_DF[FULL_DF["province"] == province_name]

        if province_df.empty:
            return Response(
                {"error": f"No data found for province {province_name}"},
                status=404
            )

        try:
            result = predictor.predict(province_df, province_name)
            return Response(result)
        except Exception as e:
            return Response({"error": str(e)}, status=500)
