"""Historical weekly nutrition insights service using UTC FoodLog aggregation (Phase 7 Stage 1)."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping
from datetime import date as date_type, datetime, timedelta, timezone
from typing import Any
from sqlalchemy.orm import joinedload

from backend.database.models import FoodLog, User
from backend.services.food_service import MEAL_TYPES
from backend.services.nutrition_analysis_service import (
    ANALYSIS_DISCLAIMER,
    ON_TRACK_HIGH_RATIO,
    ON_TRACK_LOW_RATIO,
    _safe_float,
    classify_day_completeness,
    classify_food_log_reliability,
    summarize_log_reliability,
)
from backend.services.nutrition_calculator import calculate_user_nutrition

DEFAULT_WEEKLY_DAYS = 7
MAX_WEEKLY_DAYS = 31


def _validate_window_days(days: Any, max_days: int) -> int:
    if isinstance(days, bool) or days is None:
        raise ValueError(f"days must be an integer between 1 and {max_days}.")
    try:
        parsed = int(days)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"days must be an integer between 1 and {max_days}.") from exc
    if isinstance(days, float) and not days.is_integer():
        raise ValueError("days must be a whole integer.")
    if not (1 <= parsed <= max_days):
        raise ValueError(f"days must be between 1 and {max_days}.")
    return parsed


def compute_weekly_insights(
    user: User,
    end_date: date_type | None = None,
    days: int = DEFAULT_WEEKLY_DAYS,
    app_config: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """
    Aggregate historical FoodLog records over a UTC calendar-date window [start_date, end_date].
    Excludes unlogged days from intake averages and preserves explicit completeness labels.
    """
    cfg = app_config or {}
    max_days = int(cfg.get("WEEKLY_INSIGHTS_MAX_DAYS", MAX_WEEKLY_DAYS))
    low_ratio = float(cfg.get("NUTRITION_TARGET_TOLERANCE_LOW", ON_TRACK_LOW_RATIO))
    high_ratio = float(cfg.get("NUTRITION_TARGET_TOLERANCE_HIGH", ON_TRACK_HIGH_RATIO))

    window_days = _validate_window_days(days, max_days=max_days)
    end_day = end_date or datetime.now(timezone.utc).date()
    start_day = end_day - timedelta(days=window_days - 1)

    nutrition = calculate_user_nutrition(user, cfg)
    target_calories = nutrition["daily_calorie_target"] if nutrition["calculation_status"] == "ok" else None
    target_protein = nutrition["protein_target_g"] if nutrition["calculation_status"] == "ok" else None

    logs = (
        FoodLog.query.options(joinedload(FoodLog.food))
        .filter(
            FoodLog.user_id == user.id,
            FoodLog.date >= start_day,
            FoodLog.date <= end_day,
        )
        .order_by(FoodLog.date.asc(), FoodLog.id.asc())
        .all()
    )

    logs_by_date: dict[date_type, list[FoodLog]] = defaultdict(list)
    for log in logs:
        if log.date is not None:
            logs_by_date[log.date].append(log)

    meal_distribution: dict[str, float] = {m: 0.0 for m in (*MEAL_TYPES, "uncategorized")}
    food_freq: dict[str, dict[str, Any]] = {}

    for log in logs:
        cals = _safe_float(log.calories)
        bucket = log.meal_type if log.meal_type in MEAL_TYPES else "uncategorized"
        meal_distribution[bucket] = round(meal_distribution[bucket] + cals, 2)

        raw_name = (log.food_name or "Unknown food").strip()
        key = raw_name.lower()
        if key not in food_freq:
            food_freq[key] = {
                "food_name": raw_name,
                "entry_count": 0,
                "total_calories": 0.0,
                "reliability_tiers": set(),
            }
        food_freq[key]["entry_count"] += 1
        food_freq[key]["total_calories"] = round(food_freq[key]["total_calories"] + cals, 2)
        food_freq[key]["reliability_tiers"].add(classify_food_log_reliability(log))

    top_logged_foods = [
        {
            "food_name": info["food_name"],
            "entry_count": info["entry_count"],
            "total_calories": info["total_calories"],
            "reliability_tiers": sorted(info["reliability_tiers"]),
        }
        for info in sorted(
            food_freq.values(),
            key=lambda item: (-item["entry_count"], -item["total_calories"], item["food_name"].lower()),
        )[:5]
    ]

    daily_series: list[dict[str, Any]] = []
    days_with_records: list[dict[str, Any]] = []
    logged_days: list[dict[str, Any]] = []

    logged_days_count = 0
    partially_logged_days_count = 0
    unlogged_days_count = 0
    days_within_target_band = 0

    for offset in range(window_days):
        day = start_day + timedelta(days=offset)
        day_logs = logs_by_date.get(day, [])
        logging_status = classify_day_completeness(day_logs)
        day_reliability = summarize_log_reliability(day_logs)

        day_cals = round(sum(_safe_float(l.calories) for l in day_logs), 2)
        day_pro = round(sum(_safe_float(l.protein) for l in day_logs), 2)
        day_carbs = round(sum(_safe_float(l.carbs) for l in day_logs), 2)
        day_fat = round(sum(_safe_float(l.fat) for l in day_logs), 2)

        within_target: bool | None = None
        if logging_status == "unlogged":
            unlogged_days_count += 1
        else:
            if logging_status == "logged":
                logged_days_count += 1
                if target_calories and target_calories > 0:
                    ratio = day_cals / float(target_calories)
                    within_target = low_ratio <= ratio <= high_ratio
                    if within_target:
                        days_within_target_band += 1
            else:
                partially_logged_days_count += 1

        day_record = {
            "date": day.isoformat(),
            "logging_status": logging_status,
            "entry_count": len(day_logs),
            "calories": day_cals,
            "protein": day_pro,
            "carbs": day_carbs,
            "fat": day_fat,
            "within_target_band": within_target,
            "has_unverified_ai_estimates": day_reliability["has_unverified_ai_estimates"],
            "has_custom_entries": day_reliability["has_custom_entries"],
        }
        daily_series.append(day_record)

        if logging_status != "unlogged":
            days_with_records.append(day_record)
        if logging_status == "logged":
            logged_days.append(day_record)

    days_with_records_count = len(days_with_records)

    def _compute_averages(records: list[dict[str, Any]]) -> dict[str, float] | None:
        if not records:
            return None
        n = len(records)
        return {
            "calories": round(sum(r["calories"] for r in records) / n, 2),
            "protein": round(sum(r["protein"] for r in records) / n, 2),
            "carbs": round(sum(r["carbs"] for r in records) / n, 2),
            "fat": round(sum(r["fat"] for r in records) / n, 2),
        }

    averages_recorded = _compute_averages(days_with_records)
    averages_logged_only = _compute_averages(logged_days)

    # Trend across recorded days only when sufficient history exists (>= 4 days with logs)
    if days_with_records_count >= 4:
        mid = days_with_records_count // 2
        earlier = days_with_records[:mid]
        recent = days_with_records[mid:]
        earlier_avg_cal = sum(r["calories"] for r in earlier) / len(earlier)
        recent_avg_cal = sum(r["calories"] for r in recent) / len(recent)
        delta_cal = round(recent_avg_cal - earlier_avg_cal, 2)
        trend = {
            "status": "available",
            "earlier_avg_calories": round(earlier_avg_cal, 2),
            "recent_avg_calories": round(recent_avg_cal, 2),
            "calorie_delta": delta_cal,
        }
    else:
        trend = {
            "status": "insufficient_data",
            "earlier_avg_calories": None,
            "recent_avg_calories": None,
            "calorie_delta": None,
        }

    window_reliability = summarize_log_reliability(logs)
    notes: list[str] = []
    if unlogged_days_count > 0:
        notes.append(
            f"{unlogged_days_count} of {window_days} day(s) have no logged entries (unlogged) "
            "and are excluded from intake averages."
        )
    if partially_logged_days_count > 0:
        notes.append(
            f"{partially_logged_days_count} day(s) are partially_logged (fewer than two main meal categories "
            "or incomplete portion metadata) and are excluded from target-adherence counts."
        )
    if logged_days_count > 0:
        notes.append(
            "'logged' indicates multiple meal categories recorded with positive values; "
            "it cannot independently prove every consumed food was recorded."
        )
    notes.extend([n for n in window_reliability["notes"] if n != "No food entries recorded for this period."])

    return {
        "start_date": start_day.isoformat(),
        "end_date": end_day.isoformat(),
        "timezone": "UTC",
        "days_requested": window_days,
        "target_status": nutrition["calculation_status"],
        "missing_fields": nutrition["missing_fields"],
        "daily_calorie_target": target_calories,
        "daily_protein_target_g": target_protein,
        "days_with_records_count": days_with_records_count,
        "logged_days_count": logged_days_count,
        "partially_logged_days_count": partially_logged_days_count,
        "unlogged_days_count": unlogged_days_count,
        "days_within_target_band": days_within_target_band if target_calories else None,
        "averages_over_days_with_records": averages_recorded,
        "averages_over_logged_days": averages_logged_only,
        "meal_calorie_distribution": meal_distribution,
        "top_logged_foods": top_logged_foods,
        "trend": trend,
        "daily_series": daily_series,
        "data_quality": window_reliability,
        "data_quality_notes": notes,
        "disclaimer": ANALYSIS_DISCLAIMER,
    }
