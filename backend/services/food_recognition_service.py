"""Structured Gemini food recognition validation and catalogue matching (Phase 6)."""

from __future__ import annotations

import math
import re
from typing import Any
from sqlalchemy import or_

from backend.database.models import Food
from backend.services.food_service import (
    FOOD_CATEGORIES,
    MAX_PORTION_GRAMS,
    MIN_PORTION_GRAMS,
    calculate_portion_nutrition,
    validate_food_category,
)
from backend.utils.gemini_client import GeminiServiceError

AI_ESTIMATE_DISCLAIMER = (
    "AI food recognition provides rough visual estimates only and is not verified nutritional or medical data. "
    "Review and adjust items and portions before confirming."
)


def _is_valid_num(val: Any) -> bool:
    if isinstance(val, bool) or val is None:
        return False
    try:
        return math.isfinite(float(val))
    except (TypeError, ValueError):
        return False


def _validate_non_negative_nutrient(val: Any, name: str, max_val: float) -> float:
    if not _is_valid_num(val):
        raise GeminiServiceError(f"AI response contained an invalid numeric value for '{name}'.")
    num = float(val)
    if num < 0.0 or num > max_val:
        raise GeminiServiceError(f"AI response contained an out-of-range value for '{name}'.")
    return round(num, 2)


def _validate_confidence(val: Any, default: float | None = None) -> float:
    if val is None and default is not None:
        return default
    if not _is_valid_num(val):
        raise GeminiServiceError("AI response contained an invalid confidence value.")
    conf = float(val)
    if conf < 0.0 or conf > 1.0:
        raise GeminiServiceError("AI confidence must be between 0.0 and 1.0.")
    return round(conf, 2)


def _tokenize(text: str) -> set[str]:
    return {tok for tok in re.findall(r"[a-z0-9]+", text.lower()) if len(tok) >= 2}


def find_catalogue_matches(
    food_name: str,
    alternative_names: list[str],
    user_id: int,
    limit: int = 5,
) -> tuple[Food | None, list[Food]]:
    """
    Search global and current-user custom foods for matches.
    Never modifies the Food table and never reads another user's custom foods.
    """
    accessible = Food.query.filter(
        or_(Food.is_custom.is_(False), Food.created_by_user_id == user_id)
    ).all()

    queries = [food_name, *alternative_names]
    scored: list[tuple[float, Food]] = []

    for food in accessible:
        fname_lower = food.name.strip().lower()
        fname_base = re.sub(r"\s*\([^)]*\)", "", fname_lower).strip()
        ftokens = _tokenize(food.name)
        best_score = 0.0

        for idx, q in enumerate(queries):
            q_lower = q.strip().lower()
            if not q_lower:
                continue
            weight = 1.0 if idx == 0 else 0.85

            if q_lower == fname_lower or q_lower == fname_base:
                best_score = max(best_score, 100.0 * weight)
            elif q_lower in fname_lower or fname_base in q_lower:
                best_score = max(best_score, 75.0 * weight)
            else:
                qtokens = _tokenize(q)
                if qtokens and ftokens:
                    overlap = len(qtokens & ftokens) / len(qtokens | ftokens)
                    if overlap >= 0.45:
                        best_score = max(best_score, overlap * 65.0 * weight)

        if best_score > 0:
            # Prefer user's custom or verified_sourced foods slightly on tie
            tie_boost = 0.5 if food.data_quality == "verified_sourced" else 0.0
            scored.append((best_score + tie_boost, food))

    scored.sort(key=lambda pair: (-pair[0], pair[1].name))
    candidates = [pair[1] for pair in scored[:limit]]
    best_match = scored[0][1] if scored and scored[0][0] >= 40.0 else None
    return best_match, candidates


def validate_and_enrich_recognition(
    raw_data: Any,
    user_id: int,
) -> dict[str, Any]:
    """
    Validate raw Gemini JSON output, reject invalid/negative nutrients,
    preserve uncertainty honestly, and enrich items with existing Food catalogue matches.
    Never creates any Food or FoodLog records.
    """
    if not isinstance(raw_data, dict):
        raise GeminiServiceError("AI response must be a JSON object.")

    if "is_food" not in raw_data and "items" not in raw_data:
        raise GeminiServiceError("AI response is missing required food recognition fields.")

    is_food = raw_data.get("is_food", True)
    if not isinstance(is_food, bool):
        raise GeminiServiceError("AI response 'is_food' flag must be a boolean.")

    raw_items = raw_data.get("items", [])
    if not isinstance(raw_items, list):
        raise GeminiServiceError("AI response 'items' must be a list.")

    overall_confidence = _validate_confidence(
        raw_data.get("overall_confidence"),
        default=0.0 if not is_food else 0.5,
    )
    uncertainty_reason = str(raw_data.get("uncertainty_reason") or "").strip()
    raw_limitations = raw_data.get("limitations") or []
    limitations = [str(x).strip() for x in raw_limitations if str(x).strip()][:5]
    if not limitations:
        limitations = ["Visual portion and hidden-ingredient estimates from an image are approximate."]

    # Honest uncertainty handling when image is non-food, empty, or too low-confidence
    if not is_food or len(raw_items) == 0 or overall_confidence < 0.25:
        reason = uncertainty_reason or (
            "No identifiable food items were detected clearly enough to estimate nutrition."
        )
        return {
            "recognized": False,
            "uncertain": True,
            "multiple_foods_detected": False,
            "overall_confidence": overall_confidence,
            "uncertainty_reason": reason,
            "limitations": limitations,
            "items": [],
            "disclaimer": AI_ESTIMATE_DISCLAIMER,
            "saved": False,
        }

    enriched_items: list[dict[str, Any]] = []
    for raw_item in raw_items[:10]:
        if not isinstance(raw_item, dict):
            raise GeminiServiceError("Each recognized item must be an object.")

        raw_name = raw_item.get("food_name")
        if not isinstance(raw_name, str) or not (1 <= len(raw_name.strip()) <= 120):
            raise GeminiServiceError("Recognized food item is missing a valid food_name.")
        food_name = raw_name.strip()

        raw_alts = raw_item.get("alternative_names") or []
        alt_names = [str(a).strip() for a in raw_alts if isinstance(a, str) and a.strip()][:4]

        raw_cat = raw_item.get("category")
        try:
            category = validate_food_category(raw_cat) if raw_cat else "other_foods"
        except ValueError:
            category = "other_foods"

        raw_portion = raw_item.get("estimated_portion_grams")
        if not _is_valid_num(raw_portion):
            raise GeminiServiceError("AI response contained an invalid estimated_portion_grams.")
        portion_grams = float(raw_portion)
        if portion_grams < MIN_PORTION_GRAMS or portion_grams > MAX_PORTION_GRAMS:
            raise GeminiServiceError("AI portion estimate is outside acceptable bounds (0.5g–5000g).")
        portion_grams = round(portion_grams, 2)

        ai_calories = _validate_non_negative_nutrient(raw_item.get("calories"), "calories", 5000.0)
        ai_protein = _validate_non_negative_nutrient(raw_item.get("protein"), "protein", 1000.0)
        ai_carbs = _validate_non_negative_nutrient(raw_item.get("carbs"), "carbs", 1000.0)
        ai_fat = _validate_non_negative_nutrient(raw_item.get("fat"), "fat", 1000.0)

        fiber = (
            _validate_non_negative_nutrient(raw_item.get("fiber"), "fiber", 500.0)
            if raw_item.get("fiber") is not None
            else None
        )
        sugar = (
            _validate_non_negative_nutrient(raw_item.get("sugar"), "sugar", 500.0)
            if raw_item.get("sugar") is not None
            else None
        )

        item_conf = _validate_confidence(raw_item.get("confidence"), default=overall_confidence)
        item_uncertainty = str(raw_item.get("uncertainty_note") or "").strip()
        if item_conf < 0.6 and not item_uncertainty:
            item_uncertainty = "Moderate/low visual confidence — please verify food name and portion."

        best_match, candidates = find_catalogue_matches(food_name, alt_names, user_id=user_id)

        if best_match is not None:
            scaled = calculate_portion_nutrition(best_match, portion_grams)
            item_out = {
                "food_name": best_match.name,
                "ai_detected_name": food_name,
                "alternative_names": alt_names,
                "category": best_match.category,
                "category_label": FOOD_CATEGORIES.get(best_match.category, best_match.category),
                "portion_grams": scaled["portion_grams"],
                "calories": scaled["calories"],
                "protein": scaled["protein"],
                "carbs": scaled["carbs"],
                "fat": scaled["fat"],
                "fiber": scaled.get("fiber", fiber),
                "sugar": scaled.get("sugar", sugar),
                "confidence": item_conf,
                "uncertainty_note": item_uncertainty,
                "nutrition_source": "custom_food" if best_match.is_custom else "catalogue",
                "data_quality": best_match.data_quality,
                "source": best_match.source,
                "matched_food": best_match.to_dict(),
                "catalogue_candidates": [c.to_dict() for c in candidates],
            }
        else:
            item_out = {
                "food_name": food_name,
                "ai_detected_name": food_name,
                "alternative_names": alt_names,
                "category": category,
                "category_label": FOOD_CATEGORIES.get(category, category),
                "portion_grams": portion_grams,
                "calories": ai_calories,
                "protein": ai_protein,
                "carbs": ai_carbs,
                "fat": ai_fat,
                "fiber": fiber,
                "sugar": sugar,
                "confidence": item_conf,
                "uncertainty_note": item_uncertainty or "No exact catalogue match; values are AI estimates.",
                "nutrition_source": "ai_estimate",
                "data_quality": "ai_estimate",
                "source": "AI estimate (Gemini) — unverified visual estimate",
                "matched_food": None,
                "catalogue_candidates": [c.to_dict() for c in candidates],
            }

        enriched_items.append(item_out)

    multiple_detected = bool(raw_data.get("multiple_foods_detected")) or len(enriched_items) > 1
    uncertain = overall_confidence < 0.6 or bool(uncertainty_reason)

    return {
        "recognized": True,
        "uncertain": uncertain,
        "multiple_foods_detected": multiple_detected,
        "overall_confidence": overall_confidence,
        "uncertainty_reason": uncertainty_reason,
        "limitations": limitations,
        "items": enriched_items,
        "disclaimer": AI_ESTIMATE_DISCLAIMER,
        "saved": False,
    }
