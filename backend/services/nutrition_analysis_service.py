"""Daily personalized nutrition analysis and data-reliability diagnostics (Phase 7 Stage 1)."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import date as date_type, datetime, timezone
from typing import Any
from sqlalchemy.orm import joinedload

from backend.database.models import FoodLog, User
from backend.services.food_service import MEAL_TYPES
from backend.services.nutrition_calculator import calculate_user_nutrition

ON_TRACK_LOW_RATIO = 0.90
ON_TRACK_HIGH_RATIO = 1.10

MAIN_MEAL_CATEGORIES = frozenset({"breakfast", "lunch", "dinner"})

ANALYSIS_DISCLAIMER = (
    "Nutrition analysis reflects logged food entries only and does not represent medical diagnosis or treatment."
)

RELIABILITY_CATEGORIES: tuple[str, ...] = (
    "verified_catalogue",
    "approximate_catalogue",
    "custom_food",
    "ai_estimate",
    "manual",
    "legacy",
)


def _safe_float(value: Any) -> float:
    if value is None or isinstance(value, bool):
        return 0.0
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def classify_food_log_reliability(log: FoodLog) -> str:
    """
    Classify a single FoodLog entry into an honest data-reliability tier.
    Never treats AI estimates, custom foods, or approximate items as verified facts.
    """
    source_type = (getattr(log, "source_type", None) or "").strip().lower()
    linked_food = getattr(log, "food", None)

    if source_type == "gemini_scan":
        return "ai_estimate"

    if source_type == "custom_food":
        return "custom_food"

    if linked_food is not None:
        if bool(getattr(linked_food, "is_custom", False)) or linked_food.data_quality == "user_provided":
            return "custom_food"
        if linked_food.data_quality == "verified_sourced":
            return "verified_catalogue"
        if linked_food.data_quality == "approximate_estimate":
            return "approximate_catalogue"

    if source_type == "manual":
        return "manual"

    # Null/unknown source_type or unlinked catalogue reference falls back honestly to legacy
    return "legacy"


def summarize_log_reliability(logs: Sequence[FoodLog]) -> dict[str, Any]:
    """Summarize data-provenance counts and honest caveats for a collection of FoodLog records."""
    counts = {category: 0 for category in RELIABILITY_CATEGORIES}
    missing_portion_count = 0
    missing_meal_type_count = 0
    zero_or_null_calorie_count = 0

    for log in logs:
        bucket = classify_food_log_reliability(log)
        counts[bucket] += 1

        if getattr(log, "portion_grams", None) is None:
            missing_portion_count += 1
        meal_type = (getattr(log, "meal_type", None) or "").strip().lower()
        if meal_type not in MEAL_TYPES:
            missing_meal_type_count += 1
        raw_cals = getattr(log, "calories", None)
        if raw_cals is None or _safe_float(raw_cals) <= 0.0:
            zero_or_null_calorie_count += 1

    total = len(logs)
    notes: list[str] = []
    if total == 0:
        notes.append("No food entries recorded for this period.")
    else:
        if counts["ai_estimate"] > 0:
            notes.append(
                f"{counts['ai_estimate']} entry/entries are unverified AI visual estimates; "
                "actual ingredients and portions may vary."
            )
        if counts["approximate_catalogue"] > 0:
            notes.append(
                f"{counts['approximate_catalogue']} entry/entries use approximate culinary catalogue values."
            )
        if counts["custom_food"] > 0:
            notes.append(
                f"{counts['custom_food']} entry/entries come from user-provided custom foods."
            )
        if counts["manual"] > 0:
            notes.append(
                f"{counts['manual']} entry/entries were entered manually without a catalogue reference."
            )
        if counts["legacy"] > 0 or missing_portion_count > 0:
            notes.append(
                "Some entries are legacy or lack gram-portion metadata; totals reflect stored historical snapshots."
            )

    return {
        "total_entries": total,
        "counts": counts,
        "missing_portion_count": missing_portion_count,
        "missing_meal_type_count": missing_meal_type_count,
        "zero_or_null_calorie_count": zero_or_null_calorie_count,
        "has_verified_entries": counts["verified_catalogue"] > 0,
        "has_approximate_entries": counts["approximate_catalogue"] > 0,
        "has_custom_entries": counts["custom_food"] > 0,
        "has_unverified_ai_estimates": counts["ai_estimate"] > 0,
        "has_manual_entries": counts["manual"] > 0,
        "has_legacy_or_incomplete_entries": (
            counts["legacy"] > 0 or missing_portion_count > 0 or missing_meal_type_count > 0
        ),
        "notes": notes,
    }


def classify_day_completeness(logs: Sequence[FoodLog]) -> str:
    """
    Classify a single UTC calendar day as 'unlogged', 'partially_logged', or 'logged'.
    Never claims complete nutrition tracking without evidence.
    """
    if not logs:
        return "unlogged"

    main_meals_present: set[str] = set()
    total_calories = 0.0
    has_missing_fields = False

    for log in logs:
        cals = getattr(log, "calories", None)
        if cals is None or getattr(log, "portion_grams", None) is None:
            has_missing_fields = True
        total_calories += _safe_float(cals)

        meal_type = (getattr(log, "meal_type", None) or "").strip().lower()
        if meal_type in MAIN_MEAL_CATEGORIES:
            main_meals_present.add(meal_type)

    if len(main_meals_present) >= 2 and total_calories > 0.0 and not has_missing_fields:
        return "logged"
    return "partially_logged"


def _analyze_single_nutrient(
    consumed: float,
    target: float | None,
    has_logs: bool,
    low_ratio: float,
    high_ratio: float,
) -> dict[str, Any]:
    consumed_clean = round(float(consumed), 2)
    if target is None or float(target) <= 0.0:
        return {
            "consumed": consumed_clean,
            "target": None,
            "remaining": None,
            "excess": None,
            "percent": None,
            "status": "no_target",
        }

    target_val = round(float(target), 2)
    diff = target_val - consumed_clean
    remaining = round(max(0.0, diff), 2)
    excess = round(max(0.0, -diff), 2)
    ratio = consumed_clean / target_val
    percent = round(ratio * 100.0, 1)

    if not has_logs:
        status = "empty"
    elif ratio < low_ratio:
        status = "under_target"
    elif ratio > high_ratio:
        status = "over_target"
    else:
        status = "on_track"

    return {
        "consumed": consumed_clean,
        "target": target_val,
        "remaining": remaining,
        "excess": excess,
        "percent": percent,
        "status": status,
    }


def analyze_daily_nutrition(
    user: User,
    target_date: date_type | None = None,
    app_config: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """
    Analyze authenticated user's consumed intake vs centralized Phase 4 targets for a UTC calendar date.
    Never modifies FoodLog records and never invents nutrition targets when profile is incomplete/under-18.
    """
    cfg = app_config or {}
    low_ratio = float(cfg.get("NUTRITION_TARGET_TOLERANCE_LOW", ON_TRACK_LOW_RATIO))
    high_ratio = float(cfg.get("NUTRITION_TARGET_TOLERANCE_HIGH", ON_TRACK_HIGH_RATIO))

    query_date = target_date or datetime.now(timezone.utc).date()
    nutrition = calculate_user_nutrition(user, cfg)

    logs = (
        FoodLog.query.options(joinedload(FoodLog.food))
        .filter_by(user_id=user.id, date=query_date)
        .order_by(FoodLog.id.asc())
        .all()
    )

    consumed_totals = {
        "calories": round(sum(_safe_float(log.calories) for log in logs), 2),
        "protein": round(sum(_safe_float(log.protein) for log in logs), 2),
        "carbs": round(sum(_safe_float(log.carbs) for log in logs), 2),
        "fat": round(sum(_safe_float(log.fat) for log in logs), 2),
    }

    target_map = {
        "calories": nutrition["daily_calorie_target"],
        "protein": nutrition["protein_target_g"],
        "carbs": nutrition["carbohydrate_target_g"],
        "fat": nutrition["fat_target_g"],
    }

    has_logs = len(logs) > 0
    nutrients = {
        key: _analyze_single_nutrient(
            consumed=consumed_totals[key],
            target=target_map[key],
            has_logs=has_logs,
            low_ratio=low_ratio,
            high_ratio=high_ratio,
        )
        for key in ("calories", "protein", "carbs", "fat")
    }

    primary_gaps: list[str] = []
    exceeded_nutrients: list[str] = []
    over_tolerance_nutrients: list[str] = []

    if nutrition["calculation_status"] == "ok":
        gap_candidates: list[tuple[float, str]] = []
        for key in ("protein", "calories", "carbs", "fat"):
            info = nutrients[key]
            target_val = info["target"] or 0.0
            remaining_val = info["remaining"] or 0.0
            excess_val = info["excess"] or 0.0
            if excess_val > 0.0:
                exceeded_nutrients.append(key)
            if info["status"] == "over_target":
                over_tolerance_nutrients.append(key)
            if target_val > 0.0 and remaining_val > 0.0 and info["status"] in {"under_target", "empty"}:
                gap_candidates.append((remaining_val / target_val, key))

        gap_candidates.sort(key=lambda pair: -pair[0])
        primary_gaps = [key for _, key in gap_candidates]
    else:
        for key in ("calories", "protein", "carbs", "fat"):
            if nutrients[key]["excess"] and nutrients[key]["excess"] > 0.0:
                exceeded_nutrients.append(key)

    log_quality = summarize_log_reliability(logs)
    logging_status = classify_day_completeness(logs)

    warnings = list(nutrition["warnings"])
    warnings.extend(log_quality["notes"])

    return {
        "date": query_date.isoformat(),
        "timezone": "UTC",
        "target_status": nutrition["calculation_status"],
        "missing_fields": nutrition["missing_fields"],
        "requires_professional_review": nutrition["requires_professional_review"],
        "is_adult": nutrition["is_adult"],
        "logging_status": logging_status,
        "entry_count": len(logs),
        "nutrients": nutrients,
        "primary_gaps": primary_gaps,
        "exceeded_nutrients": exceeded_nutrients,
        "over_tolerance_nutrients": over_tolerance_nutrients,
        "log_quality": log_quality,
        "warnings": warnings,
        "disclaimer": ANALYSIS_DISCLAIMER,
    }
