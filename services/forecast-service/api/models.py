from django.db import models


class Prediction(models.Model):
    province = models.CharField(max_length=100)
    target_timestamp = models.DateTimeField()
    horizon_hour = models.PositiveIntegerField()
    temperature = models.FloatField()
    rain_probability = models.FloatField()
    rain_class = models.IntegerField()
    created_at = models.DateTimeField()

    class Meta:
        db_table = "prediction"
        ordering = ["province", "target_timestamp"]
        constraints = [
            models.UniqueConstraint(
                fields=["province", "target_timestamp"],
                name="unique_prediction_per_province_timestamp",
            )
        ]

    def __str__(self):
        return f"{self.province} @ {self.target_timestamp:%Y-%m-%d %H:%M}"
