# deep_learning/api/views.py
from rest_framework.views import APIView
from rest_framework.response import Response
from rest_framework import status
import numpy as np

from deep_learning.predictor import predictor  

class ForecastAPIView(APIView):
    def post(self, request):
        fake_input = np.random.randn(24, 63, 18).astype(np.float32)

        try:
            result = predictor.predict(fake_input)
            return Response({
                'status': 'success',
                'forecast': result,
                'model_version': 'lstm_incremental'
            })
        except Exception as e:
            return Response({'error': str(e)}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)
        
    def get(self, request):  # ← thêm method GET để test browser
        import numpy as np
        fake_input = np.random.randn(24, 63, 18).astype(np.float32)  # dữ liệu ngẫu nhiên để test

        try:
            result = predictor.predict(fake_input)
            return Response({
                'status': 'success',
                'forecast_sample': result,  # kết quả dự đoán
                'note': 'Dữ liệu input là random → kết quả chỉ để demo, không phải thực tế',
                'model_version': 'lstm_incremental'
            })
        except Exception as e:
            return Response({'error': str(e)}, status=500)