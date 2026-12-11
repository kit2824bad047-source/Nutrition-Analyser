"""Centralized personalized nutrition calculation engine (Phase 4)."""

from __future__ import annotations

import math
from typing import Any, Mapping

ACTIVITY_MULTIPLIERS: dict[str, float] = {
    "sedentary": 1.20,
    "lightly_active": 1.375,
    "moderately_active": 1.55,
    "very_active": 1.725,
    "extra_active": 1.90,
}

ACTIVITY_DESCRIPTIONS: dict[str, str] = {
    "sedentary": "Sedentary (little or no structured exercise)",
    "lightly_active": "Lightly active (light exercise/sports 1–3 days/week)",
    "moderately_active": "Moderately active (moderate exercise 3–5 days/week)",
    "very_active": "Very active (hard exercise 6–7 days/week)",
    "extra_active": "Extra active (very intense training or physical job)",
}

_ACTIVITY_ALIASES: dict[str, str] = {
    "moderate": "moderately_active",
}

_GOAL_ALIASES: dict[str, str] = {
    "maintain": "maintain_weight",
    "gain_muscle": "gain_weight",
}

DEFAULT_GOAL_ADJUSTMENTS: dict[str, float] = {
    "lose_weight": -0.125,
    "maintain_weight": 0.0,
    "gain_weight": 0.075,
}

DEFAULT_MACRO_ALLOCATION: dict[str, float] = {
    "protein": 0.25,
    "carbohydrates": 0.45,
    "fat": 0.30,
}

DEFAULT_LOW_ENERGY_REVIEW_THRESHOLD = 1200.0
DEFAULT_HIGH_ENERGY_REVIEW_THRESHOLD = 4500.0

BMI_SCREENING_DISCLAIMER = (
    "BMI is a general screening measure based on height and weight and is not a complete health assessment."
)
ENERGY_ESTIMATE_DISCLAIMER = (
    "Calorie and macronutrient targets are initial planning estimates rather than medical prescriptions; "
    "actual energy requirements vary individually."
)
UNDER_18_GUIDANCE_NOTICE = (
    "Adult calorie-goal adjustments and adult BMI classifications are not applied to users under 18. "
    "Please consult a qualified healthcare or pediatric nutrition professional for individualized guidance."
)


def _is_valid_number(value: Any) -> bool:
    if isinstance(value, bool):
        return False
    try:
        num = float(value)
    except (TypeError, ValueError):
        return False
    return math.isfinite(num)


def validate_age(age: Any) -> int:
    """Validate age in years (integer 13..120)."""
    if isinstance(age, bool) or age is None:
        raise ValueError("Age is required.")
    try:
        parsed = int(age)
    except (TypeError, ValueError) as exc:
        raise ValueError("Age must be a valid integer.") from exc
    if isinstance(age, float) and not age.is_integer():
        raise ValueError("Age must be a whole number of years.")
    if not (13 <= parsed <= 120):
        raise ValueError("Age must be between 13 and 120 years.")
    return parsed


def validate_height_cm(height_cm: Any) -> float:
    """Validate height in centimeters (50..280 cm)."""
    if not _is_valid_number(height_cm):
        raise ValueError("Height in centimeters must be a valid number.")
    h = float(height_cm)
    if not (50.0 <= h <= 280.0):
        raise ValueError("Height must be between 50 and 280 cm.")
    return h


def validate_weight_kg(weight_kg: Any) -> float:
    """Validate weight in kilograms (20..500 kg)."""
    if not _is_valid_number(weight_kg):
        raise ValueError("Weight in kilograms must be a valid number.")
    w = float(weight_kg)
    if not (20.0 <= w <= 500.0):
        raise ValueError("Weight must be between 20 and 500 kg.")
    return w


def normalize_calculation_sex(calculation_sex: Any) -> str:
    """Validate explicit Mifflin-St Jeor calculation-sex input ('male' or 'female')."""
    if not isinstance(calculation_sex, str) or not calculation_sex.strip():
        raise ValueError("BMR calculation-sex setting ('male' or 'female') is required.")
    normalized = calculation_sex.strip().lower()
    if normalized not in {"male", "female"}:
        raise ValueError("BMR calculation-sex must be 'male' or 'female'.")
    return normalized


def normalize_activity_level(activity_level: Any) -> str:
    """Normalize and validate activity level, mapping legacy values safely."""
    if not isinstance(activity_level, str) or not activity_level.strip():
        raise ValueError("Activity level is required.")
    key = activity_level.strip().lower().replace("-", "_").replace(" ", "_")
    key = _ACTIVITY_ALIASES.get(key, key)
    if key not in ACTIVITY_MULTIPLIERS:
        valid = ", ".join(ACTIVITY_MULTIPLIERS.keys())
        raise ValueError(f"Invalid activity level '{activity_level}'. Allowed: {valid}.")
    return key


def normalize_fitness_goal(fitness_goal: Any) -> str:
    """Normalize and validate fitness goal ('lose_weight', 'maintain_weight', 'gain_weight')."""
    if not isinstance(fitness_goal, str) or not fitness_goal.strip():
        raise ValueError("Fitness goal is required.")
    key = fitness_goal.strip().lower().replace("-", "_").replace(" ", "_")
    key = _GOAL_ALIASES.get(key, key)
    if key not in DEFAULT_GOAL_ADJUSTMENTS:
        valid = ", ".join(DEFAULT_GOAL_ADJUSTMENTS.keys())
        raise ValueError(f"Invalid fitness goal '{fitness_goal}'. Allowed: {valid}.")
    return key


def calculate_bmr_raw(weight_kg: float, height_cm: float, age: int, calculation_sex: str) -> float:
    """
    Calculate Basal Metabolic Rate (kcal/day) using Mifflin-St Jeor with full internal precision.
    Male:   (10 * weight_kg) + (6.25 * height_cm) - (5 * age) + 5
    Female: (10 * weight_kg) + (6.25 * height_cm) - (5 * age) - 161
    """
    w = validate_weight_kg(weight_kg)
    h = validate_height_cm(height_cm)
    a = validate_age(age)
    sex = normalize_calculation_sex(calculation_sex)
    offset = 5.0 if sex == "male" else -161.0
    return (10.0 * w) + (6.25 * h) - (5.0 * a) + offset


def calculate_tdee_raw(bmr: float, activity_level: str) -> tuple[float, str, float]:
    """Calculate Total Daily Energy Expenditure (kcal/day) from BMR and activity level."""
    if not _is_valid_number(bmr) or float(bmr) <= 0:
        raise ValueError("BMR must be a positive number.")
    canonical_activity = normalize_activity_level(activity_level)
    multiplier = ACTIVITY_MULTIPLIERS[canonical_activity]
    return float(bmr) * multiplier, canonical_activity, multiplier


def validate_goal_adjustments(adjustments: Mapping[str, float] | None) -> dict[str, float]:
    """Validate configurable calorie-goal adjustments to prevent aggressive automatic targets."""
    merged = dict(DEFAULT_GOAL_ADJUSTMENTS)
    if adjustments is not None:
        for key, val in adjustments.items():
            canonical = normalize_fitness_goal(key)
            if not _is_valid_number(val):
                raise ValueError(f"Goal adjustment for {canonical} must be a valid number.")
            merged[canonical] = float(val)

    if not (-0.25 <= merged["lose_weight"] <= -0.05):
        raise ValueError("Weight-loss adjustment must be between -25% and -5% of TDEE.")
    if abs(merged["maintain_weight"]) > 1e-6:
        raise ValueError("Maintenance adjustment must be 0% of TDEE.")
    if not (0.02 <= merged["gain_weight"] <= 0.15):
        raise ValueError("Weight-gain adjustment must be between +2% and +15% of TDEE.")
    return merged


def calculate_calorie_target(
    tdee: float,
    fitness_goal: str,
    goal_adjustments: Mapping[str, float] | None = None,
    low_threshold: float = DEFAULT_LOW_ENERGY_REVIEW_THRESHOLD,
    high_threshold: float = DEFAULT_HIGH_ENERGY_REVIEW_THRESHOLD,
) -> dict[str, Any]:
    """Compute initial daily calorie target from TDEE and fitness goal without arbitrary floors."""
    if not _is_valid_number(tdee) or float(tdee) <= 0:
        raise ValueError("TDEE must be a positive number.")

    canonical_goal = normalize_fitness_goal(fitness_goal)
    adjustments = validate_goal_adjustments(goal_adjustments)
    adj_pct = adjustments[canonical_goal]

    target_raw = float(tdee) * (1.0 + adj_pct)
    warnings: list[str] = []
    requires_review = False

    if float(tdee) < low_threshold:
        requires_review = True
        warnings.append(
            f"Estimated TDEE ({round(float(tdee), 2)} kcal/day) is unusually low and requires review by a qualified professional."
        )
    if target_raw < low_threshold:
        requires_review = True
        warnings.append(
            f"Calculated daily calorie target ({round(target_raw, 2)} kcal/day) is below {int(low_threshold)} kcal/day and requires qualified professional review."
        )
    elif target_raw > high_threshold:
        requires_review = True
        warnings.append(
            f"Calculated daily calorie target ({round(target_raw, 2)} kcal/day) is above {int(high_threshold)} kcal/day and requires qualified professional review."
        )

    return {
        "fitness_goal": canonical_goal,
        "goal_adjustment_pct": adj_pct,
        "daily_calorie_target_raw": target_raw,
        "daily_calorie_target": round(target_raw, 2),
        "requires_professional_review": requires_review,
        "warnings": warnings,
    }


def validate_macro_allocation(macro_allocation: Mapping[str, float] | None) -> dict[str, float]:
    """Validate macronutrient percentage shares and confirm they total 100%."""
    if macro_allocation is None:
        return dict(DEFAULT_MACRO_ALLOCATION)

    required_keys = {"protein", "carbohydrates", "fat"}
    provided = {k: macro_allocation.get(k) for k in required_keys}
    if any(not _is_valid_number(v) for v in provided.values()):
        raise ValueError("Macro allocation must include numeric values for protein, carbohydrates, and fat.")

    cleaned = {k: float(v) for k, v in provided.items()}
    if any(v <= 0 or v >= 1 for v in cleaned.values()):
        raise ValueError("Each macro percentage must be strictly between 0 and 1.")

    total = sum(cleaned.values())
    if abs(total - 1.0) > 1e-6:
        raise ValueError(f"Macro allocation percentages must total 100% (1.0), got {total:.4f}.")
    return cleaned


def calculate_macros(
    target_calories: float,
    macro_allocation: Mapping[str, float] | None = None,
) -> dict[str, Any]:
    """
    Calculate macro grams and calories from target calories and validated macro percentages.
    Protein = 4 kcal/g, Carbohydrates = 4 kcal/g, Fat = 9 kcal/g.
    """
    if not _is_valid_number(target_calories) or float(target_calories) <= 0:
        raise ValueError("Target calories must be a positive number.")

    shares = validate_macro_allocation(macro_allocation)
    cals = float(target_calories)

    protein_g = round((cals * shares["protein"]) / 4.0, 2)
    carbs_g = round((cals * shares["carbohydrates"]) / 4.0, 2)
    fat_g = round((cals * shares["fat"]) / 9.0, 2)

    protein_kcal = round(protein_g * 4.0, 2)
    carbs_kcal = round(carbs_g * 4.0, 2)
    fat_kcal = round(fat_g * 9.0, 2)
    total_macro_kcal = round(protein_kcal + carbs_kcal + fat_kcal, 2)

    return {
        "protein_target_g": protein_g,
        "carbohydrate_target_g": carbs_g,
        "fat_target_g": fat_g,
        "macro_calories": {
            "protein": protein_kcal,
            "carbohydrates": carbs_kcal,
            "fat": fat_kcal,
            "total": total_macro_kcal,
        },
        "macro_percentages": shares,
    }


def calculate_bmi(weight_kg: float, height_cm: float, age: int | None = None) -> dict[str, Any]:
    """
    Calculate BMI = weight_kg / (height_m ** 2) to 2 decimal places.
    Adult categories are applied only when age is >= 18 (or unspecified for adult utility checks).
    """
    w = validate_weight_kg(weight_kg)
    h = validate_height_cm(height_cm)
    validated_age = validate_age(age) if age is not None else None

    height_m = h / 100.0
    bmi_val = round(w / (height_m**2), 2)

    if validated_age is not None and validated_age < 18:
        return {
            "bmi": bmi_val,
            "bmi_category": None,
            "is_adult": False,
            "disclaimer": BMI_SCREENING_DISCLAIMER,
            "notice": UNDER_18_GUIDANCE_NOTICE,
        }

    if bmi_val < 18.5:
        category = "Underweight"
    elif bmi_val < 25.0:
        category = "Normal range"
    elif bmi_val < 30.0:
        category = "Overweight"
    else:
        category = "Obesity range"

    return {
        "bmi": bmi_val,
        "bmi_category": category,
        "is_adult": True,
        "disclaimer": BMI_SCREENING_DISCLAIMER,
        "notice": None,
    }


def calculate_user_nutrition(user: Any, app_config: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """
    Centralized personalized nutrition calculation for an authenticated user.
    Never guesses missing biometric inputs or calculation sex from name/gender identity.
    """
    cfg = app_config or {}
    goal_adjustments = cfg.get("NUTRITION_GOAL_ADJUSTMENTS")
    macro_allocation = cfg.get("NUTRITION_MACRO_ALLOCATION")
    low_threshold = float(cfg.get("NUTRITION_LOW_ENERGY_REVIEW_THRESHOLD", DEFAULT_LOW_ENERGY_REVIEW_THRESHOLD))
    high_threshold = float(cfg.get("NUTRITION_HIGH_ENERGY_REVIEW_THRESHOLD", DEFAULT_HIGH_ENERGY_REVIEW_THRESHOLD))

    shares = validate_macro_allocation(macro_allocation)

    warnings: list[str] = []
    missing_fields: list[str] = []

    raw_age = getattr(user, "age", None)
    raw_height = getattr(user, "height", None)
    raw_weight = getattr(user, "weight", None)
    raw_bmr_sex = getattr(user, "bmr_sex", None)
    raw_activity = getattr(user, "activity_level", None)
    raw_goal = getattr(user, "fitness_goal", None)

    age: int | None = None
    height: float | None = None
    weight: float | None = None
    bmr_sex: str | None = None
    activity_level: str | None = None
    fitness_goal: str | None = None

    invalid_errors: list[str] = []

    if raw_age is None:
        missing_fields.append("age")
    else:
        try:
            age = validate_age(raw_age)
        except ValueError as exc:
            invalid_errors.append(str(exc))

    if raw_height is None:
        missing_fields.append("height")
    else:
        try:
            height = validate_height_cm(raw_height)
        except ValueError as exc:
            invalid_errors.append(str(exc))

    if raw_weight is None:
        missing_fields.append("weight")
    else:
        try:
            weight = validate_weight_kg(raw_weight)
        except ValueError as exc:
            invalid_errors.append(str(exc))

    if not raw_bmr_sex:
        missing_fields.append("bmr_sex")
    else:
        try:
            bmr_sex = normalize_calculation_sex(raw_bmr_sex)
        except ValueError as exc:
            invalid_errors.append(str(exc))

    if not raw_activity:
        missing_fields.append("activity_level")
    else:
        try:
            activity_level = normalize_activity_level(raw_activity)
        except ValueError as exc:
            invalid_errors.append(str(exc))

    if not raw_goal:
        missing_fields.append("fitness_goal")
    else:
        try:
            fitness_goal = normalize_fitness_goal(raw_goal)
        except ValueError as exc:
            invalid_errors.append(str(exc))

    bmi_val: float | None = None
    bmi_category: str | None = None
    is_adult: bool | None = None if age is None else (age >= 18)

    if weight is not None and height is not None:
        bmi_result = calculate_bmi(weight, height, age=age)
        bmi_val = bmi_result["bmi"]
        bmi_category = bmi_result["bmi_category"]

    base_assumptions = {
        "bmr_formula": "Mifflin-St Jeor",
        "activity_description": ACTIVITY_DESCRIPTIONS.get(activity_level) if activity_level else None,
        "bmi_disclaimer": BMI_SCREENING_DISCLAIMER,
        "energy_disclaimer": ENERGY_ESTIMATE_DISCLAIMER,
        "macro_note": (
            "Default balanced planning allocation (25% protein, 45% carbohydrates, 30% fat), "
            "not an individualized medical nutrition prescription."
        ),
    }

    if invalid_errors:
        return {
            "bmr": None,
            "tdee": None,
            "bmi": bmi_val,
            "bmi_category": bmi_category,
            "is_adult": is_adult,
            "bmr_sex": bmr_sex,
            "activity_level": activity_level,
            "activity_multiplier": ACTIVITY_MULTIPLIERS.get(activity_level) if activity_level else None,
            "fitness_goal": fitness_goal,
            "goal_adjustment_pct": None,
            "daily_calorie_target": None,
            "protein_target_g": None,
            "carbohydrate_target_g": None,
            "fat_target_g": None,
            "macro_calories": None,
            "macro_percentages": shares,
            "calculation_status": "invalid_profile",
            "missing_fields": missing_fields,
            "requires_professional_review": True,
            "warnings": invalid_errors,
            "assumptions": base_assumptions,
        }

    # Under-18 protection: do not apply adult calorie goals or adult BMI categories
    if age is not None and age < 18:
        warnings.append(UNDER_18_GUIDANCE_NOTICE)
        return {
            "bmr": None,
            "tdee": None,
            "bmi": bmi_val,
            "bmi_category": None,
            "is_adult": False,
            "bmr_sex": bmr_sex,
            "activity_level": activity_level,
            "activity_multiplier": ACTIVITY_MULTIPLIERS.get(activity_level) if activity_level else None,
            "fitness_goal": fitness_goal,
            "goal_adjustment_pct": None,
            "daily_calorie_target": None,
            "protein_target_g": None,
            "carbohydrate_target_g": None,
            "fat_target_g": None,
            "macro_calories": None,
            "macro_percentages": shares,
            "calculation_status": "under_18_guidance_required",
            "missing_fields": missing_fields,
            "requires_professional_review": True,
            "warnings": warnings,
            "assumptions": base_assumptions,
        }

    if missing_fields:
        warnings.append(
            "Complete the required nutrition profile fields ("
            + ", ".join(missing_fields)
            + ") to calculate personalized BMR, TDEE, calorie, and macronutrient targets."
        )
        return {
            "bmr": None,
            "tdee": None,
            "bmi": bmi_val,
            "bmi_category": bmi_category,
            "is_adult": is_adult,
            "bmr_sex": bmr_sex,
            "activity_level": activity_level,
            "activity_multiplier": ACTIVITY_MULTIPLIERS.get(activity_level) if activity_level else None,
            "fitness_goal": fitness_goal,
            "goal_adjustment_pct": None,
            "daily_calorie_target": None,
            "protein_target_g": None,
            "carbohydrate_target_g": None,
            "fat_target_g": None,
            "macro_calories": None,
            "macro_percentages": shares,
            "calculation_status": "incomplete_profile",
            "missing_fields": missing_fields,
            "requires_professional_review": False,
            "warnings": warnings,
            "assumptions": base_assumptions,
        }

    bmr_raw = calculate_bmr_raw(weight, height, age, bmr_sex)
    tdee_raw, canonical_activity, multiplier = calculate_tdee_raw(bmr_raw, activity_level)
    goal_result = calculate_calorie_target(
        tdee_raw,
        fitness_goal,
        goal_adjustments=goal_adjustments,
        low_threshold=low_threshold,
        high_threshold=high_threshold,
    )
    macro_result = calculate_macros(goal_result["daily_calorie_target_raw"], macro_allocation=shares)

    warnings.extend(goal_result["warnings"])
    warnings.append(ENERGY_ESTIMATE_DISCLAIMER)

    return {
        "bmr": round(bmr_raw, 2),
        "tdee": round(tdee_raw, 2),
        "bmi": bmi_val,
        "bmi_category": bmi_category,
        "is_adult": True,
        "bmr_sex": bmr_sex,
        "activity_level": canonical_activity,
        "activity_multiplier": multiplier,
        "fitness_goal": goal_result["fitness_goal"],
        "goal_adjustment_pct": goal_result["goal_adjustment_pct"],
        "daily_calorie_target": goal_result["daily_calorie_target"],
        "protein_target_g": macro_result["protein_target_g"],
        "carbohydrate_target_g": macro_result["carbohydrate_target_g"],
        "fat_target_g": macro_result["fat_target_g"],
        "macro_calories": macro_result["macro_calories"],
        "macro_percentages": macro_result["macro_percentages"],
        "calculation_status": "ok",
        "missing_fields": [],
        "requires_professional_review": goal_result["requires_professional_review"],
        "warnings": warnings,
        "assumptions": base_assumptions,
    }
