from django.contrib import admin
from .models import Prediction


@admin.register(Prediction)
class PredictionAdmin(admin.ModelAdmin):
    list_display = (
        "province",
        "target_timestamp",
        "horizon_hour",
        "temperature",
        "rain_probability",
        "rain_class",
    )
    list_filter = ("province", "rain_class")
    search_fields = ("province",)
    ordering = ("province", "target_timestamp")
