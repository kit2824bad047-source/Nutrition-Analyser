"""BMR, TDEE, and legacy ML-assisted calorie prediction helpers."""

from functools import lru_cache
import logging
import joblib
import pandas as pd

from backend.config import MODELS_DIR
from backend.services.nutrition_calculator import (
    ACTIVITY_MULTIPLIERS,
    calculate_bmr_raw,
    calculate_tdee_raw,
    normalize_activity_level,
)

logger = logging.getLogger(__name__)


@lru_cache(maxsize=1)
def _load_calorie_model():
    model_path = MODELS_DIR / "calorie_model.pkl"
    if not model_path.exists():
        logger.warning("Calorie prediction model not found at %s", model_path)
        return None
    return joblib.load(model_path)


def calculate_bmr(weight, height, age, gender):
    """
    Calculates BMR using the Mifflin-St Jeor Equation via the centralized service.
    weight in kg, height in cm, age in years.
    """
    return calculate_bmr_raw(weight, height, age, gender)


def calculate_tdee(bmr, activity_level):
    """Calculates TDEE based on activity level via the centralized service."""
    tdee, _, _ = calculate_tdee_raw(bmr, activity_level)
    return tdee


def predict_tdee_ai(age, weight, height, gender, activity_level):
    """Legacy ML TDEE estimator retained for model compatibility testing."""
    if age is None or weight is None or height is None:
        return None

    try:
        model = _load_calorie_model()
        if model is None:
            return None

        gender_encoded = 1 if (gender or "").strip().lower() == "male" else 0
        try:
            canonical_activity = normalize_activity_level(activity_level)
            activity_multiplier = ACTIVITY_MULTIPLIERS[canonical_activity]
        except ValueError:
            activity_multiplier = ACTIVITY_MULTIPLIERS["sedentary"]

        input_data = pd.DataFrame(
            [[age, weight, height, gender_encoded, activity_multiplier]],
            columns=["age", "weight", "height", "gender", "activity"],
        )
        return float(model.predict(input_data)[0])
    except Exception as exc:
        logger.warning("Failed to run TDEE prediction model: %s", exc)
        return None
