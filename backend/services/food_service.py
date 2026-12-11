"""Centralized food validation, portion calculation, and meal helpers (Phase 5)."""

from __future__ import annotations

from datetime import date, datetime
import math
from typing import Any

FOOD_CATEGORIES: dict[str, str] = {
    "indian_breakfast": "Indian breakfast",
    "rice_and_grains": "Rice and grains",
    "vegetables": "Vegetables",
    "fruits": "Fruits",
    "dairy": "Dairy",
    "meat_and_poultry": "Meat and poultry",
    "seafood": "Seafood",
    "eggs": "Eggs",
    "snacks": "Snacks",
    "beverages": "Beverages",
    "nuts_and_seeds": "Nuts and seeds",
    "other_foods": "Other foods",
}

MEAL_TYPES: tuple[str, ...] = ("breakfast", "lunch", "dinner", "snacks")

MIN_PORTION_GRAMS = 0.5
MAX_PORTION_GRAMS = 5000.0


def _is_finite_number(value: Any) -> bool:
    if isinstance(value, bool) or value is None:
        return False
    try:
        num = float(value)
    except (TypeError, ValueError):
        return False
    return math.isfinite(num)


def validate_food_category(category: Any) -> str:
    if not isinstance(category, str) or not category.strip():
        raise ValueError("Food category is required.")
    key = category.strip().lower().replace("-", "_").replace(" ", "_")
    if key not in FOOD_CATEGORIES:
        valid = ", ".join(FOOD_CATEGORIES.keys())
        raise ValueError(f"Invalid food category '{category}'. Allowed: {valid}.")
    return key


def validate_meal_type(meal_type: Any, allow_none: bool = False) -> str | None:
    if meal_type is None or (isinstance(meal_type, str) and not meal_type.strip()):
        if allow_none:
            return None
        raise ValueError("Meal type is required.")
    if not isinstance(meal_type, str):
        raise ValueError("Meal type must be a valid string.")
    key = meal_type.strip().lower()
    if key == "snack":
        key = "snacks"
    if key not in MEAL_TYPES:
        raise ValueError(f"Invalid meal type '{meal_type}'. Allowed: {', '.join(MEAL_TYPES)}.")
    return key


def validate_portion_grams(grams: Any) -> float:
    if not _is_finite_number(grams):
        raise ValueError("Portion quantity in grams must be a valid positive number.")
    val = float(grams)
    if val < MIN_PORTION_GRAMS or val > MAX_PORTION_GRAMS:
        raise ValueError(
            f"Portion must be between {MIN_PORTION_GRAMS}g and {int(MAX_PORTION_GRAMS)}g."
        )
    return val


def resolve_portion_grams(food: Any, quantity: Any, unit: str | None = "g") -> float:
    """
    Convert a user-supplied quantity + unit into canonical grams.
    Only accepts 'g'/'grams' or verified household conversions explicitly stored on the food record.
    Never invents piece-to-gram conversions.
    """
    if not _is_finite_number(quantity):
        raise ValueError("Quantity must be a valid positive number.")
    qty = float(quantity)
    if qty <= 0:
        raise ValueError("Quantity must be greater than zero.")

    unit_clean = (unit or "g").strip()
    if unit_clean.lower() in {"g", "gram", "grams"}:
        return validate_portion_grams(qty)

    conversions = food.get_serving_conversions() if hasattr(food, "get_serving_conversions") else {}
    if unit_clean not in conversions:
        raise ValueError(f"Unsupported or unverified portion unit '{unit_clean}' for this food. Use grams (g).")

    grams_per_unit = float(conversions[unit_clean])
    return validate_portion_grams(qty * grams_per_unit)


def calculate_portion_nutrition(food: Any, portion_grams: Any) -> dict[str, Any]:
    """
    Calculate nutrition for a selected portion from per-100g reference values:
    Nutrient for selected portion = (Nutrient per 100g * Portion grams) / 100
    """
    grams = validate_portion_grams(portion_grams)

    cal_100 = float(food.calories_per_100g)
    pro_100 = float(food.protein_per_100g)
    carb_100 = float(food.carbs_per_100g)
    fat_100 = float(food.fat_per_100g)

    result: dict[str, Any] = {
        "portion_grams": round(grams, 2),
        "calories": round((cal_100 * grams) / 100.0, 2),
        "protein": round((pro_100 * grams) / 100.0, 2),
        "carbs": round((carb_100 * grams) / 100.0, 2),
        "fat": round((fat_100 * grams) / 100.0, 2),
    }

    if getattr(food, "fiber_per_100g", None) is not None:
        result["fiber"] = round((float(food.fiber_per_100g) * grams) / 100.0, 2)
    if getattr(food, "sugar_per_100g", None) is not None:
        result["sugar"] = round((float(food.sugar_per_100g) * grams) / 100.0, 2)

    return result


def parse_iso_date(raw_date: Any, field_name: str = "date") -> date:
    """Parse YYYY-MM-DD string into a Python date object."""
    if not isinstance(raw_date, str) or not raw_date.strip():
        raise ValueError(f"{field_name} must be in YYYY-MM-DD format.")
    try:
        return datetime.strptime(raw_date.strip(), "%Y-%m-%d").date()
    except ValueError as exc:
        raise ValueError(f"Invalid {field_name} '{raw_date}'. Expected YYYY-MM-DD.") from exc


def validate_custom_food_payload(data: dict) -> dict[str, Any]:
    """Validate incoming payload for creating or updating a user custom food (per 100g)."""
    if not isinstance(data, dict):
        raise ValueError("Invalid JSON payload.")

    raw_name = data.get("name")
    if not isinstance(raw_name, str) or not (2 <= len(raw_name.strip()) <= 120):
        raise ValueError("Food name must be between 2 and 120 characters.")
    name = raw_name.strip()

    category = validate_food_category(data.get("category"))

    required_fields = {
        "calories_per_100g": (0.0, 950.0),
        "protein_per_100g": (0.0, 100.0),
        "carbs_per_100g": (0.0, 100.0),
        "fat_per_100g": (0.0, 100.0),
    }
    parsed: dict[str, Any] = {"name": name, "category": category}

    for field, (low, high) in required_fields.items():
        val = data.get(field)
        if not _is_finite_number(val):
            raise ValueError(f"{field} must be a valid number.")
        num = float(val)
        if num < low or num > high:
            raise ValueError(f"{field} must be between {low} and {high}.")
        parsed[field] = round(num, 2)

    if parsed["protein_per_100g"] + parsed["carbs_per_100g"] + parsed["fat_per_100g"] > 105.0:
        raise ValueError("Combined protein, carbohydrates, and fat per 100g cannot exceed 105g.")

    for opt_field in ("fiber_per_100g", "sugar_per_100g"):
        raw_opt = data.get(opt_field)
        if raw_opt is None or raw_opt == "":
            parsed[opt_field] = None
        else:
            if not _is_finite_number(raw_opt):
                raise ValueError(f"{opt_field} must be a valid number.")
            num = float(raw_opt)
            if num < 0.0 or num > 100.0:
                raise ValueError(f"{opt_field} must be between 0 and 100g per 100g.")
            parsed[opt_field] = round(num, 2)

    return parsed
