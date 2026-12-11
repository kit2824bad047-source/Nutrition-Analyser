"""Macro nutrient distribution calculator delegating to the centralized nutrition service."""

from backend.services.nutrition_calculator import calculate_macros


def get_macro_breakdown(total_calories, goal="maintain"):
    """
    Calculates macro distribution using centralized macro math.
    Protein: 4 kcal/g, Carbs: 4 kcal/g, Fat: 9 kcal/g.
    """
    legacy_ratios = {
        "lose_weight": {"protein": 0.30, "carbohydrates": 0.40, "fat": 0.30},
        "maintain": {"protein": 0.25, "carbohydrates": 0.50, "fat": 0.25},
        "maintain_weight": {"protein": 0.25, "carbohydrates": 0.45, "fat": 0.30},
        "gain_muscle": {"protein": 0.35, "carbohydrates": 0.40, "fat": 0.25},
        "gain_weight": {"protein": 0.25, "carbohydrates": 0.45, "fat": 0.30},
    }

    key = (goal or "maintain").strip().lower().replace(" ", "_")
    ratio = legacy_ratios.get(key, legacy_ratios["maintain"])
    result = calculate_macros(total_calories, macro_allocation=ratio)
    return {
        "protein": result["protein_target_g"],
        "carbs": result["carbohydrate_target_g"],
        "fat": result["fat_target_g"],
    }
