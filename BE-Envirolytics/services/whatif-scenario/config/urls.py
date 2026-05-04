from django.contrib import admin
from django.urls import path
from api.views import health_check
from whatif import AQIWhatIfView, WeatherWhatIfView

urlpatterns = [
    path("health/", health_check),
    path('admin/', admin.site.urls),
    path("api/whatif/aqi/", AQIWhatIfView.as_view(), name="whatif-aqi"),
    path("api/whatif/weather/", WeatherWhatIfView.as_view(), name="whatif-weather"),
]
