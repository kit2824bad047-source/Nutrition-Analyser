"""Fitness goal prediction helper using serialized ML artifacts."""

from functools import lru_cache
import logging
import joblib
import pandas as pd

from backend.config import MODELS_DIR

logger = logging.getLogger(__name__)


@lru_cache(maxsize=1)
def _load_goal_artifacts():
    model_path = MODELS_DIR / "goal_model.pkl"
    encoder_path = MODELS_DIR / "goal_encoder.pkl"
    if not model_path.exists() or not encoder_path.exists():
        logger.warning("Goal prediction artifacts missing in %s", MODELS_DIR)
        return None, None
    return joblib.load(model_path), joblib.load(encoder_path)


def predict_goal_ai(age, weight, height):
    """
    Predicts the best fitness goal (Lose Weight, Maintain, Gain Muscle)
    using the trained RandomForestClassifier.
    """
    if age is None or weight is None or height is None or height <= 0:
        return None

    try:
        model, le = _load_goal_artifacts()
        if model is None or le is None:
            return None

        bmi = weight / ((height / 100) ** 2)
        input_data = pd.DataFrame([[age, weight, height, bmi]], columns=["age", "weight", "height", "bmi"])

        prediction_idx = model.predict(input_data)[0]
        prediction_label = le.inverse_transform([prediction_idx])[0]
        return str(prediction_label)
    except Exception as exc:
        logger.warning("Goal prediction error: %s", exc)
        return None
