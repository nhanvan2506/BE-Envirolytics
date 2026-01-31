# config/urls.py
from django.urls import path
from django.http import JsonResponse  # hoặc HttpResponse
from deep_learning.api.views import ForecastAPIView  # tùy vị trí file views.py của bạn

def home(request):
    # Cách 1A: Trả JSON đơn giản (dễ test API tool như Postman)
    return JsonResponse({
        "service": "forecast-service",
        "status": "healthy",
        "message": "API is running. Use POST /api/forecast/ for prediction.",
        "endpoints": {
            "forecast": "/api/forecast/",
            "docs": "/api/schema/swagger-ui/"  # nếu sau này thêm drf-spectacular
        },
        "model_version": "lstm_incremental"
    })

    # Cách 1B: Nếu muốn HTML đơn giản (test browser)
    # return HttpResponse("""
    #     <h1>Envirolytics - Forecast Service</h1>
    #     <p>API sẵn sàng. Thử: <a href="/api/forecast/">/api/forecast/</a></p>
    # """)

urlpatterns = [
    path('', home, name='home'),                  # root trả response rõ ràng
    path('api/forecast/', ForecastAPIView.as_view(), name='forecast-weather'),
    # sau này có thể thêm:
    # path('admin/', admin.site.urls),
    # path('api/schema/', SpectacularAPIView.as_view(), name='schema'),
    # path('api/docs/', SpectacularSwaggerView.as_view(url_name='schema'), name='swagger-ui'),
]