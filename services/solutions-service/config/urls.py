from django.contrib import admin
from django.urls import path

from core.views import health, solutions, solutions_context


urlpatterns = [
    path("", health, name="health"),
    path("admin/", admin.site.urls),
    path("api/solutions/", solutions, name="solutions"),
    path("api/solutions/context/", solutions_context, name="solutions-context"),
]
