"""Database-backed nutrition recommender replacing legacy serialized pickle lookups (Phase 7 Stage 2)."""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any
from flask import has_app_context
from sqlalchemy import or_

from backend.config import PROJECT_ROOT
from backend.database.models import Food, User

logger = logging.getLogger(__name__)

_SEED_FOODS_PATH: Path = PROJECT_ROOT / "datasets" / "seed_foods.json"


def _load_seed_food_dicts() -> list[dict[str, Any]]:
    if not _SEED_FOODS_PATH.exists():
        logger.warning("Seed foods dataset not found at %s", _SEED_FOODS_PATH)
        return []
    try:
        with open(_SEED_FOODS_PATH, "r", encoding="utf-8") as handle:
            data = json.load(handle)
        return data if isinstance(data, list) else []
    except Exception as exc:
        logger.warning("Failed to load seed_foods.json: %s", exc)
        return []


def _load_candidate_records(user: User | None = None) -> list[dict[str, Any]]:
    """Load food candidates from the SQLite Food table when in Flask app context, else from seed_foods.json."""
    if has_app_context():
        try:
            query = Food.query
            if user is not None and getattr(user, "id", None) is not None:
                query = query.filter(or_(Food.is_custom.is_(False), Food.created_by_user_id == user.id))
            else:
                query = query.filter(Food.is_custom.is_(False))
            foods = query.order_by(Food.id.asc()).all()
            if foods:
                return [
                    {
                        "name": f.name,
                        "calories_per_100g": float(f.calories_per_100g or 0.0),
                        "protein_per_100g": float(f.protein_per_100g or 0.0),
                        "carbs_per_100g": float(f.carbs_per_100g or 0.0),
                        "fat_per_100g": float(f.fat_per_100g or 0.0),
                        "data_quality": f.data_quality,
                    }
                    for f in foods
                ]
        except Exception as exc:
            logger.warning("Database query unavailable in NutritionRecommender fallback: %s", exc)

    return _load_seed_food_dicts()


def _sort_key_for_deficiency(deficiency_type: str, item: dict[str, Any]) -> tuple:
    cal = max(float(item.get("calories_per_100g") or 0.0), 1.0)
    pro = float(item.get("protein_per_100g") or 0.0)
    carb = float(item.get("carbs_per_100g") or 0.0)
    fat = float(item.get("fat_per_100g") or 0.0)
    quality_bonus = 1 if item.get("data_quality") == "verified_sourced" else 0

    if deficiency_type == "protein":
        # Balance protein density per 100 kcal and absolute protein per 100g
        density = (pro / cal) * 100.0
        return (-(pro * 0.6 + density * 1.2), -quality_bonus, item.get("name", ""))
    if deficiency_type == "carbs":
        density = (carb / cal) * 100.0
        return (-(carb * 0.6 + density * 1.0), -quality_bonus, item.get("name", ""))
    if deficiency_type == "fat":
        density = (fat / cal) * 100.0
        return (-(fat * 0.6 + density * 0.8), -quality_bonus, item.get("name", ""))
    # General calorie gap: prefer moderate, balanced energy-contributing foods over 1 kcal beverages
    usable = 1 if cal >= 40.0 else 0
    balance = min(pro, 30.0) + min(carb, 60.0)
    return (-usable, -balance, -cal, -quality_bonus, item.get("name", ""))


class NutritionRecommender:
    """Backward-compatible rule-based recommender backed by the SQLite Food catalogue."""

    def __init__(self):
        pass

    def recommend_food(self, deficiency_type: str, top_n: int = 3, user: User | None = None) -> list[str]:
        """
        Recommend food names from the Food catalogue (or seed dataset outside app context)
        for a given deficiency ('protein', 'carbs', 'fat', 'calories').
        """
        candidates = _load_candidate_records(user=user)
        if not candidates:
            return ["No food data available."]

        valid = [c for c in candidates if float(c.get("calories_per_100g") or 0.0) >= 10.0]
        pool = valid if valid else candidates
        ranked = sorted(pool, key=lambda item: _sort_key_for_deficiency(deficiency_type, item))
        return [str(item["name"]) for item in ranked[: max(1, int(top_n))]]

    def get_advice(
        self,
        current_stats: dict[str, Any],
        targets: dict[str, Any],
        user: User | None = None,
    ) -> list[str]:
        """Provide concise gap-based guidance using Food catalogue items."""
        advice: list[str] = []
        target_protein = targets.get("protein") or 0
        target_carbs = targets.get("carbs") or 0
        target_fat = targets.get("fat")
        target_calories = targets.get("calories")

        consumed_protein = current_stats.get("protein") or 0
        consumed_carbs = current_stats.get("carbs") or 0
        consumed_fat = current_stats.get("fat") or 0
        consumed_calories = current_stats.get("calories") or 0

        p_diff = target_protein - consumed_protein
        c_diff = target_carbs - consumed_carbs
        f_diff = (target_fat - consumed_fat) if target_fat else 0

        if p_diff > 20:
            rec = self.recommend_food("protein", top_n=2, user=user)
            advice.append(
                f"You're below your protein target ({round(consumed_protein, 1)}g / {round(target_protein, 1)}g). "
                f"Try adding {', '.join(rec)}."
            )

        if c_diff > 50:
            rec = self.recommend_food("carbs", top_n=2, user=user)
            advice.append(
                f"You're below your carbohydrate target ({round(consumed_carbs, 1)}g / {round(target_carbs, 1)}g). "
                f"Consider {', '.join(rec)}."
            )

        if target_fat and f_diff > 15 and (not target_calories or consumed_calories < target_calories):
            rec = self.recommend_food("fat", top_n=2, user=user)
            advice.append(
                f"You're below your fat target ({round(consumed_fat, 1)}g / {round(target_fat, 1)}g). "
                f"Options include {', '.join(rec)}."
            )

        if target_fat and consumed_fat > target_fat * 1.15:
            advice.append(
                f"Fat intake ({round(consumed_fat, 1)}g) is above your daily planning target ({round(target_fat, 1)}g)."
            )

        if target_calories and consumed_calories > target_calories * 1.1:
            advice.append(
                f"Calorie intake ({round(consumed_calories)} kcal) exceeds your daily target ({round(target_calories)} kcal)."
            )

        if not advice:
            advice.append("Your logged intake is tracking close to your personalized daily targets.")

        return advice
