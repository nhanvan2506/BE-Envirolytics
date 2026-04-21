import os

from celery import shared_task
from django.utils import timezone

from .services import get_latest_model_path
from incremental_learning.weather_incremental.incremental_learning import (
    BUFFERS_DIR,
    MODELS_DIR,
    get_latest_replay_buffer,
    incremental_update,
)


@shared_task
def run_incremental_training():
    model_path = get_latest_model_path()
    model_date_version = timezone.now().strftime("%Y-%m-%d")
    replay_path = (
        os.environ.get("REPLAY_BUFFER_PATH")
        or get_latest_replay_buffer()
        or os.path.join(BUFFERS_DIR, "replay_buffer.pt")
    )

    save_model_path = os.environ.get(
        "NEW_MODEL_PATH",
        os.path.join(
            MODELS_DIR,
            f"new_incremental_gcn_st_lstm_rolling_{model_date_version}.pt",
        ),
    )
    replay_save_path = os.environ.get(
        "RESULT_REPLAY_BUFFER_PATH",
        os.path.join(BUFFERS_DIR, f"replay_buffer_{model_date_version}.pt"),
    )

    success = incremental_update(
        model_path=str(model_path),
        save_model_path=save_model_path,
        replay_path=replay_path,
        replay_save_path=replay_save_path,
    )

    return success
