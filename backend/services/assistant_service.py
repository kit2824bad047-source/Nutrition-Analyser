"""Grounded Gemini nutrition assistant service with strict validation and deterministic fallback (Phase 7 Stage 3)."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import date as date_type, datetime, timezone
from typing import Any

from backend.database.models import User
from backend.services.food_service import validate_meal_type
from backend.services.nutrition_analysis_service import analyze_daily_nutrition
from backend.services.recommendation_engine import generate_food_recommendations
from backend.services.weekly_insights_service import compute_weekly_insights
from backend.utils.gemini_client import (
    GeminiClient,
    GeminiConfigError,
    GeminiRateLimitError,
    GeminiServiceError,
    GeminiTimeoutError,
)

DEFAULT_MAX_QUESTION_CHARS = 300
DEFAULT_MAX_ANSWER_CHARS = 1200

ASSISTANT_EDUCATIONAL_DISCLAIMER = (
    "Educational explanation based strictly on your recorded logs and app catalogue — "
    "not medical diagnosis, deficiency diagnosis, or treatment advice."
)


def validate_user_question(raw_question: Any, max_chars: int = DEFAULT_MAX_QUESTION_CHARS) -> str:
    """Validate and normalize the user's assistant question without executing its content."""
    if not isinstance(raw_question, str):
        raise ValueError("Question must be a non-empty text string.")
    cleaned = " ".join(raw_question.strip().split())
    if not cleaned:
        raise ValueError("Question cannot be empty.")
    if len(cleaned) > max_chars:
        raise ValueError(f"Question must not exceed {max_chars} characters.")
    return cleaned


def build_assistant_context(
    analysis: dict[str, Any],
    rec_result: dict[str, Any],
    weekly: dict[str, Any],
) -> dict[str, Any]:
    """
    Construct a minimal, privacy-safe JSON facts packet for Gemini.
    Never includes email, user_id, name, credentials, cookies, or raw DB models.
    """
    permitted_foods = [
        {
            "food_id": item["food_id"],
            "food_name": item["food_name"],
            "category": item["category"],
            "suggested_portion_grams": item["suggested_portion_grams"],
            "calories": item["calories"],
            "protein": item["protein"],
            "carbs": item["carbs"],
            "fat": item["fat"],
            "data_quality": item["data_quality"],
            "matched_gaps": item["matched_gaps"],
        }
        for item in (rec_result.get("recommendations") or [])
    ]

    return {
        "date": analysis.get("date"),
        "timezone": analysis.get("timezone", "UTC"),
        "meal_type_filter": rec_result.get("meal_type"),
        "target_status": analysis.get("target_status"),
        "is_adult": analysis.get("is_adult"),
        "missing_fields": analysis.get("missing_fields") or [],
        "requires_professional_review": bool(analysis.get("requires_professional_review")),
        "logging_status": analysis.get("logging_status"),
        "entry_count": analysis.get("entry_count", 0),
        "nutrients": analysis.get("nutrients") or {},
        "primary_gaps": analysis.get("primary_gaps") or [],
        "exceeded_nutrients": analysis.get("exceeded_nutrients") or [],
        "log_quality_notes": (analysis.get("log_quality") or {}).get("notes") or [],
        "profile_and_safety_warnings": analysis.get("warnings") or [],
        "recommendation_status": rec_result.get("status"),
        "recommendation_message": rec_result.get("message"),
        "recommended_catalogue_items": permitted_foods,
        "weekly_summary": {
            "days_requested": weekly.get("days_requested"),
            "days_with_records_count": weekly.get("days_with_records_count"),
            "logged_days_count": weekly.get("logged_days_count"),
            "partially_logged_days_count": weekly.get("partially_logged_days_count"),
            "unlogged_days_count": weekly.get("unlogged_days_count"),
            "days_within_target_band": weekly.get("days_within_target_band"),
            "averages_over_days_with_records": weekly.get("averages_over_days_with_records"),
            "top_logged_food_names": [f["food_name"] for f in (weekly.get("top_logged_foods") or [])[:3]],
        },
    }


def validate_assistant_response(
    raw_response: Any,
    allowed_food_ids: set[int],
    max_answer_chars: int = DEFAULT_MAX_ANSWER_CHARS,
) -> dict[str, Any]:
    """
    Strictly validate Gemini's JSON explanation payload.
    Rejects non-strings, oversized answers, invalid/unlisted referenced_food_ids, and malformed lists.
    """
    if not isinstance(raw_response, dict):
        raise GeminiServiceError("Assistant response must be a JSON object.")

    raw_answer = raw_response.get("answer")
    if not isinstance(raw_answer, str) or not raw_answer.strip():
        raise GeminiServiceError("Assistant response is missing a non-empty 'answer'.")
    answer = raw_answer.strip()
    if len(answer) > max_answer_chars:
        raise GeminiServiceError(f"Assistant answer exceeded maximum allowed length ({max_answer_chars} characters).")

    raw_ref_ids = raw_response.get("referenced_food_ids", [])
    if not isinstance(raw_ref_ids, list):
        raise GeminiServiceError("'referenced_food_ids' must be a JSON array.")
    validated_ids: list[int] = []
    for fid in raw_ref_ids:
        if isinstance(fid, bool) or not isinstance(fid, int):
            raise GeminiServiceError("All 'referenced_food_ids' entries must be integers.")
        if fid not in allowed_food_ids:
            raise GeminiServiceError(f"Assistant referenced unlisted or unauthorized food_id {fid}.")
        if fid not in validated_ids:
            validated_ids.append(fid)

    def _validate_string_list(field: str, default: list[str]) -> list[str]:
        val = raw_response.get(field)
        if val is None:
            return default
        if not isinstance(val, list):
            raise GeminiServiceError(f"'{field}' must be an array of strings.")
        cleaned: list[str] = []
        for entry in val[:5]:
            if not isinstance(entry, str) or not entry.strip():
                raise GeminiServiceError(f"All '{field}' entries must be non-empty strings.")
            cleaned.append(entry.strip()[:240])
        return cleaned

    key_points = _validate_string_list("key_points", [])
    limitations = _validate_string_list("limitations", [])

    return {
        "answer": answer,
        "referenced_food_ids": validated_ids,
        "key_points": key_points,
        "limitations": limitations,
    }


def _build_deterministic_fallback(
    analysis: dict[str, Any],
    rec_result: dict[str, Any],
    weekly: dict[str, Any],
    fallback_reason: str,
) -> dict[str, Any]:
    """Generate a factual, safe backend-only explanation when Gemini cannot be used."""
    target_status = analysis.get("target_status")
    nutrients = analysis.get("nutrients") or {}
    recommended = rec_result.get("recommendations") or []
    key_points: list[str] = []

    if target_status != "ok":
        warnings = analysis.get("warnings") or [
            "Complete a valid adult nutrition profile to view personalized calorie and macro calculations."
        ]
        cals_consumed = (nutrients.get("calories") or {}).get("consumed", 0.0)
        answer = (
            f"You have recorded {cals_consumed} kcal on {analysis.get('date')}. "
            f"{warnings[0]}"
        )
        key_points.append(f"Profile target status: {target_status}.")
        if cals_consumed > 0:
            key_points.append(f"Recorded intake on {analysis.get('date')}: {cals_consumed} kcal.")
        limitations = list((analysis.get("log_quality") or {}).get("notes") or [])
        if fallback_reason:
            limitations.append(fallback_reason)
        return {
            "answer": answer[:DEFAULT_MAX_ANSWER_CHARS],
            "referenced_food_ids": [],
            "key_points": key_points[:5],
            "limitations": limitations[:5],
        }

    cal = nutrients["calories"]
    pro = nutrients["protein"]
    carb = nutrients["carbs"]
    fat = nutrients["fat"]

    parts: list[str] = []
    if analysis.get("entry_count", 0) == 0:
        parts.append(
            f"No meals are recorded yet for {analysis.get('date')}. "
            f"Your calculated daily targets are {cal['target']} kcal "
            f"({pro['target']}g protein, {carb['target']}g carbs, {fat['target']}g fat)."
        )
    else:
        parts.append(
            f"For {analysis.get('date')}, you have recorded {cal['consumed']} / {cal['target']} kcal "
            f"and {pro['consumed']}g / {pro['target']}g protein "
            f"(remaining: {cal['remaining']} kcal calories, {pro['remaining']}g protein)."
        )
        key_points.append(f"Calories: {cal['consumed']} / {cal['target']} kcal ({cal['status']}).")
        key_points.append(f"Protein: {pro['consumed']}g / {pro['target']}g ({pro['status']}).")

    if analysis.get("exceeded_nutrients"):
        exc_list = ", ".join(analysis["exceeded_nutrients"])
        parts.append(f"Targets exceeded today: {exc_list}.")
        key_points.append(f"Exceeded targets: {exc_list}.")

    ref_ids: list[int] = []
    if recommended:
        top_items = recommended[:3]
        ref_ids = [item["food_id"] for item in top_items]
        item_summaries = "; ".join(
            f"{item['food_name']} ({item['suggested_portion_grams']}g: "
            f"{item['calories']} kcal, {item['protein']}g protein, quality={item['data_quality']})"
            for item in top_items
        )
        parts.append(f"Catalogue options within your remaining budget include: {item_summaries}.")
        key_points.append(f"Suggested catalogue options available: {len(recommended)}.")
    elif rec_result.get("message"):
        parts.append(rec_result["message"])

    logged_days = weekly.get("days_with_records_count", 0)
    if logged_days > 0 and weekly.get("averages_over_days_with_records"):
        avg_cal = weekly["averages_over_days_with_records"]["calories"]
        key_points.append(f"Weekly average across {logged_days} day(s) with logs: {avg_cal} kcal/day.")

    limitations = list((analysis.get("log_quality") or {}).get("notes") or [])
    limitations.append(fallback_reason)

    return {
        "answer": " ".join(parts)[:DEFAULT_MAX_ANSWER_CHARS],
        "referenced_food_ids": ref_ids,
        "key_points": key_points[:5],
        "limitations": limitations[:5],
    }


def answer_nutrition_question(
    user: User,
    user_question: Any,
    target_date: date_type | None = None,
    meal_type: str | None = None,
    app_config: Mapping[str, Any] | None = None,
    gemini_client: GeminiClient | None = None,
) -> dict[str, Any]:
    """
    Answer a user's nutrition question grounded strictly in Stage 1 analysis/weekly data
    and Stage 2 catalogue recommendations. Never logs food or alters database records.
    """
    cfg = app_config or {}
    max_q = int(cfg.get("ASSISTANT_MAX_QUESTION_CHARS", DEFAULT_MAX_QUESTION_CHARS))
    max_a = int(cfg.get("ASSISTANT_MAX_ANSWER_CHARS", DEFAULT_MAX_ANSWER_CHARS))

    cleaned_question = validate_user_question(user_question, max_chars=max_q)
    canonical_meal = validate_meal_type(meal_type, allow_none=True)
    query_date = target_date or datetime.now(timezone.utc).date()

    # Deterministic Stages 1 & 2 ground truth computed first
    analysis = analyze_daily_nutrition(user, target_date=query_date, app_config=cfg)
    rec_result = generate_food_recommendations(
        user,
        analysis,
        meal_type=canonical_meal,
        limit=5,
        app_config=cfg,
    )
    weekly = compute_weekly_insights(user, end_date=query_date, days=7, app_config=cfg)

    recommended_items = rec_result.get("recommendations") or []
    rec_by_id = {item["food_id"]: item for item in recommended_items}
    allowed_ids = set(rec_by_id.keys())

    structured_context = build_assistant_context(analysis, rec_result, weekly)
    client = gemini_client or GeminiClient()

    mode = "gemini_ai"
    fallback_reason: str | None = None

    try:
        raw_ai = client.generate_nutrition_explanation(
            structured_context=structured_context,
            user_question=cleaned_question,
        )
        validated = validate_assistant_response(
            raw_ai,
            allowed_food_ids=allowed_ids,
            max_answer_chars=max_a,
        )
    except GeminiConfigError:
        mode = "deterministic_fallback"
        fallback_reason = "Live AI explanation is not configured; showing verified backend summary instead."
        validated = _build_deterministic_fallback(analysis, rec_result, weekly, fallback_reason)
    except GeminiRateLimitError:
        mode = "deterministic_fallback"
        fallback_reason = "AI explanation service is temporarily rate-limited; showing verified backend summary instead."
        validated = _build_deterministic_fallback(analysis, rec_result, weekly, fallback_reason)
    except GeminiTimeoutError:
        mode = "deterministic_fallback"
        fallback_reason = "AI explanation timed out; showing verified backend summary instead."
        validated = _build_deterministic_fallback(analysis, rec_result, weekly, fallback_reason)
    except GeminiServiceError:
        mode = "deterministic_fallback"
        fallback_reason = "AI explanation could not be verified against safety checks; showing backend summary instead."
        validated = _build_deterministic_fallback(analysis, rec_result, weekly, fallback_reason)
    except Exception:
        mode = "deterministic_fallback"
        fallback_reason = "AI explanation is temporarily unavailable; showing verified backend summary instead."
        validated = _build_deterministic_fallback(analysis, rec_result, weekly, fallback_reason)

    # Always resolve referenced_foods exclusively from backend catalogue records
    referenced_foods = [rec_by_id[fid] for fid in validated["referenced_food_ids"] if fid in rec_by_id]

    warnings = list(analysis.get("warnings") or [])
    if rec_result.get("warnings"):
        for w in rec_result["warnings"]:
            if w not in warnings:
                warnings.append(w)
    if fallback_reason and fallback_reason not in warnings:
        warnings.append(fallback_reason)

    return {
        "mode": mode,
        "date": analysis["date"],
        "target_status": analysis["target_status"],
        "answer": validated["answer"],
        "key_points": validated["key_points"],
        "limitations": validated["limitations"],
        "referenced_food_ids": validated["referenced_food_ids"],
        "referenced_foods": referenced_foods,
        "warnings": warnings,
        "fallback_reason": fallback_reason,
        "auto_logged": False,
        "disclaimer": ASSISTANT_EDUCATIONAL_DISCLAIMER,
    }
