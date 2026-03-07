from rest_framework import status
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView


class HealthCheckView(APIView):
    """
    Health check endpoint for the forecast service.
    Returns service status and basic information.
    """

    permission_classes = [AllowAny]

    def get(self, request):
        return Response(
            {
                "service": "forecast-service",
                "status": "healthy",
                "message": "Forecast service is running.",
                "endpoints": {
                    "health": "/api/forecast/health/",
                    "forecast": "/api/forecast/deep-learning/",
                    "docs": "/api/forecast/schema/swagger-ui/",
                    "redoc": "/api/forecast/schema/redoc/",
                },
                "model_version": "lstm_incremental",
            },
            status=status.HTTP_200_OK,
        )
