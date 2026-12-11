"""Authenticated nutrition analysis, food recommendation, weekly insights, and assistant routes (Phase 7 Stage 4)."""

from datetime import date as date_type
import logging
import math
import threading
from flask import Blueprint, current_app, jsonify, make_response, request
from flask_login import current_user, login_required

from backend.database.models import User
from backend.services.assistant_service import answer_nutrition_question, validate_user_question
from backend.services.food_service import parse_iso_date, validate_meal_type
from backend.services.nutrition_analysis_service import analyze_daily_nutrition
from backend.services.recommendation_engine import generate_food_recommendations
from backend.services.weekly_insights_service import compute_weekly_insights
from backend.utils.rate_limiter import SlidingWindowRateLimiter

logger = logging.getLogger(__name__)

recommendation_bp = Blueprint("recommendation", __name__)
_limiter_lock = threading.Lock()


def _get_assistant_rate_limiter() -> SlidingWindowRateLimiter:
    """Return the app-process shared SlidingWindowRateLimiter instance for the assistant."""
    limiter = current_app.extensions.get("assistant_rate_limiter")
    if limiter is None:
        with _limiter_lock:
            limiter = current_app.extensions.get("assistant_rate_limiter")
            if limiter is None:
                max_requests = int(current_app.config.get("ASSISTANT_RATE_LIMIT_PER_MIN", 10))
                window_seconds = int(current_app.config.get("ASSISTANT_RATE_LIMIT_WINDOW_SECONDS", 60))
                limiter = SlidingWindowRateLimiter(
                    max_requests=max_requests,
                    window_seconds=window_seconds,
                )
                current_app.extensions["assistant_rate_limiter"] = limiter
    return limiter


def _parse_query_date(param_name: str = "date") -> date_type | None:
    """Strictly parse optional YYYY-MM-DD query parameter; returns None when omitted."""
    if param_name not in request.args:
        return None
    raw = request.args.get(param_name)
    return parse_iso_date(raw, param_name)


def _parse_strict_int(raw_val: str | None, field_name: str, minimum: int, maximum: int) -> int:
    """Parse an integer query parameter strictly within [minimum, maximum]."""
    if raw_val is None or not str(raw_val).strip():
        raise ValueError(f"{field_name} must be an integer between {minimum} and {maximum}.")
    text = str(raw_val).strip()
    if text.lower() in {"true", "false"}:
        raise ValueError(f"{field_name} must be an integer between {minimum} and {maximum}.")
    try:
        parsed = int(text)
    except ValueError as exc:
        raise ValueError(f"{field_name} must be an integer between {minimum} and {maximum}.") from exc
    if not (minimum <= parsed <= maximum):
        raise ValueError(f"{field_name} must be between {minimum} and {maximum}.")
    return parsed


def _build_legacy_advice_strings(analysis: dict, rec_result: dict) -> list[str]:
    """Build backward-compatible plain-text advice strings from Stage 1 and Stage 2 outputs."""
    advice: list[str] = []
    nutrients = analysis.get("nutrients") or {}
    rec_items = rec_result.get("recommendations") or []
    rec_names = [item["food_name"] for item in rec_items[:2]]

    pro = nutrients.get("protein") or {}
    carb = nutrients.get("carbs") or {}
    fat = nutrients.get("fat") or {}
    cal = nutrients.get("calories") or {}

    if (pro.get("remaining") or 0.0) > 20.0:
        msg = f"You're below your protein target ({round(pro['consumed'], 1)}g / {round(pro['target'], 1)}g)."
        pro_names = [r["food_name"] for r in rec_items if "protein" in (r.get("matched_gaps") or [])][:2]
        suggestions = pro_names or rec_names
        if suggestions:
            msg += f" Try adding {', '.join(suggestions)}."
        advice.append(msg)

    if (carb.get("remaining") or 0.0) > 50.0:
        msg = f"You're below your carbohydrate target ({round(carb['consumed'], 1)}g / {round(carb['target'], 1)}g)."
        carb_names = [r["food_name"] for r in rec_items if "carbs" in (r.get("matched_gaps") or [])][:2]
        if carb_names:
            msg += f" Consider {', '.join(carb_names)}."
        advice.append(msg)

    if (fat.get("excess") or 0.0) > 0.0 and fat.get("status") == "over_target":
        advice.append(
            f"Fat intake ({round(fat['consumed'], 1)}g) is above your daily planning target ({round(fat['target'], 1)}g)."
        )

    if (cal.get("excess") or 0.0) > 0.0 and cal.get("status") == "over_target":
        advice.append(
            f"Calorie intake ({round(cal['consumed'])} kcal) exceeds your daily target ({round(cal['target'])} kcal)."
        )

    if not advice:
        if analysis.get("entry_count", 0) == 0 and rec_names:
            advice.append(
                f"No meals logged yet today. Catalogue options include {', '.join(rec_names)}."
            )
        else:
            advice.append("Your logged intake is tracking close to your personalized daily targets.")

    return advice


def _build_advice_response(user: User, target_date: date_type | None = None):
    analysis = analyze_daily_nutrition(user, target_date=target_date, app_config=current_app.config)
    status = analysis["target_status"]

    if status != "ok":
        return jsonify(
            {
                "recommendations": analysis["warnings"],
                "dynamic_target": None,
                "status": status,
                "missing_fields": analysis["missing_fields"],
                "date": analysis["date"],
            }
        ), 200

    rec_result = generate_food_recommendations(
        user,
        analysis,
        meal_type=None,
        limit=4,
        app_config=current_app.config,
    )
    advice = _build_legacy_advice_strings(analysis, rec_result)

    return jsonify(
        {
            "recommendations": advice,
            "dynamic_target": analysis["nutrients"]["calories"]["target"],
            "status": "personalized",
            "missing_fields": [],
            "date": analysis["date"],
        }
    ), 200


@recommendation_bp.route("/analysis", methods=["GET"])
@login_required
def get_daily_analysis():
    try:
        target_date = _parse_query_date("date")
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400

    try:
        result = analyze_daily_nutrition(
            current_user,
            target_date=target_date,
            app_config=current_app.config,
        )
        return jsonify(result), 200
    except Exception:
        logger.exception("Unexpected error in /api/recommendation/analysis")
        return jsonify({"error": "Unable to compute daily nutrition analysis."}), 500


@recommendation_bp.route("/foods", methods=["GET"])
@login_required
def get_food_recommendations():
    default_limit = int(current_app.config.get("RECOMMENDATION_DEFAULT_LIMIT", 5))
    max_limit = int(current_app.config.get("RECOMMENDATION_MAX_LIMIT", 10))

    try:
        target_date = _parse_query_date("date")
        raw_meal = request.args.get("meal_type")
        meal_type = validate_meal_type(raw_meal, allow_none=True)
        if "meal_type" in request.args and meal_type is None and (raw_meal is None or not raw_meal.strip()):
            raise ValueError("meal_type must be one of breakfast, lunch, dinner, or snacks when provided.")

        limit = (
            _parse_strict_int(request.args.get("limit"), "limit", 1, max_limit)
            if "limit" in request.args
            else min(default_limit, max_limit)
        )
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400

    try:
        analysis = analyze_daily_nutrition(
            current_user,
            target_date=target_date,
            app_config=current_app.config,
        )
        result = generate_food_recommendations(
            current_user,
            analysis,
            meal_type=meal_type,
            limit=limit,
            app_config=current_app.config,
        )
        return jsonify(result), 200
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    except Exception:
        logger.exception("Unexpected error in /api/recommendation/foods")
        return jsonify({"error": "Unable to generate food recommendations."}), 500


@recommendation_bp.route("/weekly-insights", methods=["GET"])
@login_required
def get_weekly_insights():
    default_days = int(current_app.config.get("WEEKLY_INSIGHTS_DEFAULT_DAYS", 7))
    max_days = int(current_app.config.get("WEEKLY_INSIGHTS_MAX_DAYS", 31))

    try:
        end_date = _parse_query_date("end_date")
        if end_date is None and "date" in request.args:
            end_date = _parse_query_date("date")
        days = (
            _parse_strict_int(request.args.get("days"), "days", 1, max_days)
            if "days" in request.args
            else min(default_days, max_days)
        )
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400

    try:
        insights = compute_weekly_insights(
            current_user,
            end_date=end_date,
            days=days,
            app_config=current_app.config,
        )
        return jsonify(insights), 200
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    except Exception:
        logger.exception("Unexpected error in /api/recommendation/weekly-insights")
        return jsonify({"error": "Unable to compute weekly nutrition insights."}), 500


@recommendation_bp.route("/assistant", methods=["POST"])
@login_required
def ask_nutrition_assistant():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({"error": "Invalid JSON payload."}), 400

    if "user_id" in data and data["user_id"] is not None:
        return jsonify({"error": "Client-supplied user_id is not accepted."}), 400

    max_q = int(current_app.config.get("ASSISTANT_MAX_QUESTION_CHARS", 300))

    try:
        cleaned_question = validate_user_question(data.get("question"), max_chars=max_q)

        target_date = None
        if "date" in data and data["date"] is not None:
            target_date = parse_iso_date(data["date"], "date")

        meal_type = None
        if "meal_type" in data and data["meal_type"] is not None:
            if not isinstance(data["meal_type"], str) or not data["meal_type"].strip():
                raise ValueError("meal_type must be one of breakfast, lunch, dinner, or snacks.")
            meal_type = validate_meal_type(data["meal_type"], allow_none=False)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400

    limiter = _get_assistant_rate_limiter()
    rl = limiter.check_and_record(current_user.id)
    if not rl.allowed:
        retry_after = max(1, int(math.ceil(rl.reset_after_seconds)))
        resp = make_response(
            jsonify(
                {
                    "error": "Too many nutrition assistant requests. Please wait before trying again.",
                    "retry_after_seconds": retry_after,
                    "limit": rl.limit,
                }
            ),
            429,
        )
        resp.headers["Retry-After"] = str(retry_after)
        return resp

    try:
        result = answer_nutrition_question(
            user=current_user,
            user_question=cleaned_question,
            target_date=target_date,
            meal_type=meal_type,
            app_config=current_app.config,
        )
        return jsonify(result), 200
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    except Exception:
        logger.exception("Unexpected error in /api/recommendation/assistant")
        return jsonify({"error": "Unable to generate nutrition explanation right now."}), 500


@recommendation_bp.route("/get-advice", methods=["GET"])
@login_required
def get_my_advice():
    try:
        target_date = _parse_query_date("date")
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    return _build_advice_response(current_user, target_date=target_date)


@recommendation_bp.route("/get-advice/<int:user_id>", methods=["GET"])
@login_required
def get_advice(user_id: int):
    if user_id != current_user.id:
        return jsonify({"error": "Forbidden: access denied."}), 403
    try:
        target_date = _parse_query_date("date")
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    return _build_advice_response(current_user, target_date=target_date)
