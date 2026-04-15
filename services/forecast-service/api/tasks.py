import os

from celery import shared_task
from django.utils import timezone

from .services import get_latest_model_path
from incremental_learning.weather_incremental.incremental_learning import incremental_update

MODEL_DIR = "models"

@shared_task
def run_incremental_training():
    timestamp = timezone.now().strftime("%Y%m%d_%H%M%S")

    new_model_path = os.path.join(MODEL_DIR, f"model_{timestamp}.pt")

    success = incremental_update(
        model_path=get_latest_model_path(),
        save_model_path=new_model_path,
        replay_path="replay_buffer.pt",
        replay_save_path="replay_buffer_updated.pt",
    )

    return success
