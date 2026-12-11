"""Authenticated meal logging, history, targets, BMI, and summary API routes."""

from datetime import date as date_type, datetime, timezone
import json
import math
from flask import Blueprint, current_app, jsonify, request
from flask_login import current_user, login_required
from sqlalchemy.exc import IntegrityError

from backend.database.models import Food, FoodLog, MealConfirmation, User, db
from backend.services.food_service import (
    MEAL_TYPES,
    calculate_portion_nutrition,
    parse_iso_date,
    resolve_portion_grams,
    validate_meal_type,
    validate_portion_grams,
)
from backend.services.nutrition_calculator import (
    BMI_SCREENING_DISCLAIMER,
    UNDER_18_GUIDANCE_NOTICE,
    calculate_user_nutrition,
)

nutrition_bp = Blueprint("nutrition", __name__)


def _serialize_food_log(log: FoodLog) -> dict:
    return {
        "id": log.id,
        "user_id": log.user_id,
        "food_id": log.food_id,
        "food_name": log.food_name,
        "calories": log.calories,
        "protein": log.protein or 0.0,
        "carbs": log.carbs or 0.0,
        "fat": log.fat or 0.0,
        "portion_grams": log.portion_grams,
        "meal_type": log.meal_type,
        "source_type": log.source_type,
        "date": log.date.isoformat() if log.date else None,
        "created_at": log.created_at.isoformat() if log.created_at else None,
    }


def _group_logs_by_meal(logs: list[FoodLog]) -> tuple[dict[str, list[dict]], dict[str, dict]]:
    buckets: dict[str, list[dict]] = {m: [] for m in MEAL_TYPES}
    buckets["uncategorized"] = []

    totals: dict[str, dict] = {
        m: {"calories": 0.0, "protein": 0.0, "carbs": 0.0, "fat": 0.0, "count": 0}
        for m in (*MEAL_TYPES, "uncategorized")
    }

    for log in logs:
        key = log.meal_type if log.meal_type in MEAL_TYPES else "uncategorized"
        serialized = _serialize_food_log(log)
        buckets[key].append(serialized)
        totals[key]["calories"] = round(totals[key]["calories"] + (log.calories or 0.0), 2)
        totals[key]["protein"] = round(totals[key]["protein"] + (log.protein or 0.0), 2)
        totals[key]["carbs"] = round(totals[key]["carbs"] + (log.carbs or 0.0), 2)
        totals[key]["fat"] = round(totals[key]["fat"] + (log.fat or 0.0), 2)
        totals[key]["count"] += 1

    return buckets, totals


def _compute_daily_summary_for_user(user: User, target_date: date_type | None = None) -> dict:
    query_date = target_date or datetime.now(timezone.utc).date()
    logs = (
        FoodLog.query.filter_by(user_id=user.id, date=query_date)
        .order_by(FoodLog.id.asc())
        .all()
    )

    total_calories = round(sum(log.calories or 0.0 for log in logs), 2)
    total_protein = round(sum(log.protein or 0.0 for log in logs), 2)
    total_carbs = round(sum(log.carbs or 0.0 for log in logs), 2)
    total_fat = round(sum(log.fat or 0.0 for log in logs), 2)

    meals, meal_totals = _group_logs_by_meal(logs)

    nutrition = calculate_user_nutrition(user, current_app.config)
    target_calories = nutrition["daily_calorie_target"]
    target_protein = nutrition["protein_target_g"]
    target_carbs = nutrition["carbohydrate_target_g"]
    target_fat = nutrition["fat_target_g"]

    remaining = {
        "calories": max(0.0, round(target_calories - total_calories, 2)) if target_calories is not None else None,
        "protein": max(0.0, round(target_protein - total_protein, 2)) if target_protein is not None else None,
        "carbs": max(0.0, round(target_carbs - total_carbs, 2)) if target_carbs is not None else None,
        "fat": max(0.0, round(target_fat - total_fat, 2)) if target_fat is not None else None,
    }

    return {
        "date": query_date.isoformat(),
        "consumed": {
            "calories": total_calories,
            "protein": total_protein,
            "carbs": total_carbs,
            "fat": total_fat,
        },
        "meal_totals": meal_totals,
        "meals": meals,
        "target": {
            "calories": target_calories,
            "macros": {
                "protein": target_protein,
                "carbs": target_carbs,
                "fat": target_fat,
            },
        },
        "remaining": remaining,
        "nutrition_profile": {
            "calculation_status": nutrition["calculation_status"],
            "missing_fields": nutrition["missing_fields"],
            "requires_professional_review": nutrition["requires_professional_review"],
            "warnings": nutrition["warnings"],
            "bmr": nutrition["bmr"],
            "tdee": nutrition["tdee"],
            "bmi": nutrition["bmi"],
            "bmi_category": nutrition["bmi_category"],
            "activity_level": nutrition["activity_level"],
            "fitness_goal": nutrition["fitness_goal"],
        },
    }


def _resolve_food_for_user(food_id: int) -> tuple[Food | None, tuple | None]:
    food = db.session.get(Food, food_id)
    if not food:
        return None, (jsonify({"error": "Food not found."}), 404)
    if food.is_custom and food.created_by_user_id != current_user.id:
        return None, (jsonify({"error": "Forbidden: cannot use another user's custom food."}), 403)
    return food, None


def _is_finite_non_bool(value) -> bool:
    if isinstance(value, bool) or value is None:
        return False
    try:
        return math.isfinite(float(value))
    except (TypeError, ValueError):
        return False


def _build_food_log_from_item(
    data: dict,
    default_meal_type: str = "snacks",
    default_log_date: date_type | None = None,
) -> tuple[FoodLog | None, str | None, int]:
    """
    Validate a single meal item payload and build an unsaved FoodLog snapshot.
    Recalculates nutrition from Food per-100g when food_id is provided.
    Returns (FoodLog, error_message, status_code).
    """
    if not isinstance(data, dict):
        return None, "Each item must be a JSON object.", 400

    if "user_id" in data and data["user_id"] is not None:
        if isinstance(data["user_id"], bool):
            return None, "Invalid user_id.", 400
        try:
            requested_uid = int(data["user_id"])
        except (TypeError, ValueError):
            return None, "Invalid user_id.", 400
        if requested_uid != current_user.id:
            return None, "Forbidden: cannot log food for another user.", 403

    try:
        meal_type = validate_meal_type(data.get("meal_type") or default_meal_type)
        log_date = (
            parse_iso_date(data["date"], "date")
            if data.get("date")
            else (default_log_date or datetime.now(timezone.utc).date())
        )
    except ValueError as exc:
        return None, str(exc), 400

    food_id = data.get("food_id")
    if food_id is not None:
        if isinstance(food_id, bool):
            return None, "Invalid food_id.", 400
        try:
            food_id_int = int(food_id)
        except (TypeError, ValueError):
            return None, "Invalid food_id.", 400

        food = db.session.get(Food, food_id_int)
        if not food:
            return None, "Food not found.", 404
        if food.is_custom and food.created_by_user_id != current_user.id:
            return None, "Forbidden: cannot use another user's custom food.", 403

        unit = data.get("unit", "g")
        quantity = data.get("quantity") if data.get("quantity") is not None else data.get("portion_grams")
        try:
            portion_grams = resolve_portion_grams(food, quantity, unit)
            snapshot = calculate_portion_nutrition(food, portion_grams)
        except ValueError as exc:
            return None, str(exc), 400

        return (
            FoodLog(
                user_id=current_user.id,
                food_id=food.id,
                food_name=food.name[:100],
                calories=snapshot["calories"],
                protein=snapshot["protein"],
                carbs=snapshot["carbs"],
                fat=snapshot["fat"],
                portion_grams=snapshot["portion_grams"],
                meal_type=meal_type,
                source_type="custom_food" if food.is_custom else "catalogue",
                date=log_date,
            ),
            None,
            200,
        )

    food_name = data.get("food_name")
    if not isinstance(food_name, str) or not food_name.strip():
        return None, "food_name is required.", 400

    raw_cals = data.get("calories")
    raw_pro = data.get("protein", 0.0)
    raw_carbs = data.get("carbs", 0.0)
    raw_fat = data.get("fat", 0.0)
    if raw_pro is None or raw_pro == "":
        raw_pro = 0.0
    if raw_carbs is None or raw_carbs == "":
        raw_carbs = 0.0
    if raw_fat is None or raw_fat == "":
        raw_fat = 0.0

    if not all(_is_finite_non_bool(v) for v in (raw_cals, raw_pro, raw_carbs, raw_fat)):
        return None, "Nutrition values must be valid finite numbers.", 400

    calories = float(raw_cals)
    protein = float(raw_pro)
    carbs = float(raw_carbs)
    fat = float(raw_fat)

    if calories < 0 or protein < 0 or carbs < 0 or fat < 0:
        return None, "Nutrition values cannot be negative.", 400
    if calories > 10000 or protein > 2000 or carbs > 2000 or fat > 2000:
        return None, "Nutrition values exceed reasonable per-item bounds.", 400

    portion_grams = None
    if data.get("portion_grams") is not None and data.get("portion_grams") != "":
        try:
            portion_grams = round(validate_portion_grams(data.get("portion_grams")), 2)
        except ValueError as exc:
            return None, str(exc), 400

    raw_source = str(data.get("source_type") or "manual").strip().lower()
    source_type = raw_source if raw_source in {"manual", "gemini_scan"} else "manual"

    return (
        FoodLog(
            user_id=current_user.id,
            food_id=None,
            food_name=food_name.strip()[:100],
            calories=round(calories, 2),
            protein=round(protein, 2),
            carbs=round(carbs, 2),
            fat=round(fat, 2),
            portion_grams=portion_grams,
            meal_type=meal_type,
            source_type=source_type,
            date=log_date,
        ),
        None,
        200,
    )


def _parse_confirmation_key(data: dict, required: bool = True) -> tuple[str | None, str | None]:
    """Validate optional/required idempotency key from JSON confirmation_id or Idempotency-Key header."""
    has_body_key = "confirmation_id" in data
    raw_header = request.headers.get("Idempotency-Key")
    if not has_body_key and raw_header is None:
        if required:
            return None, "confirmation_id is required and must be a string between 8 and 64 characters."
        return None, None

    raw_conf = data["confirmation_id"] if has_body_key else raw_header
    if raw_conf is None:
        if required:
            return None, "confirmation_id is required and must be a string between 8 and 64 characters."
        return None, None
    if not isinstance(raw_conf, str):
        return None, "confirmation_id is required and must be a string between 8 and 64 characters."

    conf_key = raw_conf.strip()
    if not (8 <= len(conf_key) <= 64) or any(ch.isspace() for ch in conf_key):
        return None, "confirmation_id must be a non-whitespace string between 8 and 64 characters."
    return conf_key, None


def _get_existing_confirmation_logs(user_id: int, conf_key: str) -> tuple[MealConfirmation | None, list[FoodLog]]:
    existing = MealConfirmation.query.filter_by(user_id=user_id, confirmation_key=conf_key).first()
    if not existing:
        return None, []
    saved_ids = json.loads(existing.log_ids or "[]")
    saved_logs = (
        FoodLog.query.filter(FoodLog.user_id == user_id, FoodLog.id.in_(saved_ids))
        .order_by(FoodLog.id.asc())
        .all()
        if saved_ids
        else []
    )
    return existing, saved_logs


@nutrition_bp.route("/log", methods=["POST"])
@login_required
def log_food():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({"error": "Invalid JSON payload."}), 400

    conf_key, conf_err = _parse_confirmation_key(data, required=False)
    if conf_err:
        return jsonify({"error": conf_err}), 400

    if conf_key:
        existing, saved_logs = _get_existing_confirmation_logs(current_user.id, conf_key)
        if existing:
            serialized = [_serialize_food_log(l) for l in saved_logs]
            return jsonify(
                {
                    "message": "This meal confirmation was already saved.",
                    "duplicate": True,
                    "log": serialized[0] if serialized else None,
                    "logs": serialized,
                }
            ), 200

    new_log, err_msg, err_status = _build_food_log_from_item(data)
    if err_msg:
        return jsonify({"error": err_msg}), err_status

    try:
        db.session.add(new_log)
        db.session.flush()
        if conf_key:
            db.session.add(
                MealConfirmation(
                    user_id=current_user.id,
                    confirmation_key=conf_key,
                    log_ids=json.dumps([new_log.id]),
                )
            )
        db.session.commit()
    except IntegrityError:
        db.session.rollback()
        if conf_key:
            existing, saved_logs = _get_existing_confirmation_logs(current_user.id, conf_key)
            if existing:
                serialized = [_serialize_food_log(l) for l in saved_logs]
                return jsonify(
                    {
                        "message": "This meal confirmation was already saved.",
                        "duplicate": True,
                        "log": serialized[0] if serialized else None,
                        "logs": serialized,
                    }
                ), 200
        return jsonify({"error": "Failed to save food log due to a data constraint."}), 400

    return jsonify(
        {
            "message": "Food logged successfully",
            "duplicate": False,
            "log": _serialize_food_log(new_log),
        }
    ), 201


@nutrition_bp.route("/log-meal", methods=["POST"])
@login_required
def log_meal_atomic():
    """Atomically validate and save all items in a confirmed meal inside a single transaction."""
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({"error": "Invalid JSON payload."}), 400

    if "user_id" in data and data["user_id"] is not None:
        if isinstance(data["user_id"], bool):
            return jsonify({"error": "Invalid user_id."}), 400
        try:
            requested_uid = int(data["user_id"])
        except (TypeError, ValueError):
            return jsonify({"error": "Invalid user_id."}), 400
        if requested_uid != current_user.id:
            return jsonify({"error": "Forbidden: cannot log meal for another user."}), 403

    try:
        meal_type = validate_meal_type(data.get("meal_type") or "snacks")
        log_date = parse_iso_date(data["date"], "date") if data.get("date") else datetime.now(timezone.utc).date()
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400

    conf_key, conf_err = _parse_confirmation_key(data, required=True)
    if conf_err:
        return jsonify({"error": conf_err}), 400

    existing, saved_logs = _get_existing_confirmation_logs(current_user.id, conf_key)
    if existing:
        return jsonify(
            {
                "message": "This meal confirmation was already saved.",
                "duplicate": True,
                "logs": [_serialize_food_log(l) for l in saved_logs],
            }
        ), 200

    items = data.get("items")
    if not isinstance(items, list) or len(items) == 0:
        return jsonify({"error": "At least one meal item is required."}), 400
    if len(items) > 25:
        return jsonify({"error": "A single meal confirmation cannot exceed 25 items."}), 400

    logs_to_insert: list[FoodLog] = []
    for idx, item in enumerate(items):
        new_log, err_msg, err_status = _build_food_log_from_item(
            item, default_meal_type=meal_type, default_log_date=log_date
        )
        if err_msg:
            return jsonify({"error": f"Item {idx + 1}: {err_msg}"}), err_status
        logs_to_insert.append(new_log)

    try:
        db.session.add_all(logs_to_insert)
        db.session.flush()

        if conf_key:
            confirmation = MealConfirmation(
                user_id=current_user.id,
                confirmation_key=conf_key,
                log_ids=json.dumps([l.id for l in logs_to_insert]),
            )
            db.session.add(confirmation)

        db.session.commit()
    except IntegrityError:
        db.session.rollback()
        if conf_key:
            existing = MealConfirmation.query.filter_by(
                user_id=current_user.id, confirmation_key=conf_key
            ).first()
            if existing:
                saved_ids = json.loads(existing.log_ids or "[]")
                saved_logs = (
                    FoodLog.query.filter(FoodLog.user_id == current_user.id, FoodLog.id.in_(saved_ids))
                    .order_by(FoodLog.id.asc())
                    .all()
                    if saved_ids
                    else []
                )
                return jsonify(
                    {
                        "message": "This meal confirmation was already saved.",
                        "duplicate": True,
                        "logs": [_serialize_food_log(l) for l in saved_logs],
                    }
                ), 200
        return jsonify({"error": "Failed to save meal due to a data constraint. No items were saved."}), 400
    except Exception:
        db.session.rollback()
        return jsonify({"error": "Failed to save meal. All changes were rolled back."}), 500

    return jsonify(
        {
            "message": f"Saved {len(logs_to_insert)} meal item(s) successfully.",
            "duplicate": False,
            "logs": [_serialize_food_log(l) for l in logs_to_insert],
        }
    ), 201


@nutrition_bp.route("/log/<int:log_id>", methods=["PUT"])
@login_required
def update_food_log(log_id: int):
    log = db.session.get(FoodLog, log_id)
    if not log:
        return jsonify({"error": "Food log not found."}), 404
    if log.user_id != current_user.id:
        return jsonify({"error": "Forbidden: cannot modify another user's food log."}), 403

    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({"error": "Invalid JSON payload."}), 400

    if "meal_type" in data:
        try:
            log.meal_type = validate_meal_type(data["meal_type"])
        except ValueError as exc:
            return jsonify({"error": str(exc)}), 400

    if "date" in data and data["date"] is not None:
        try:
            log.date = parse_iso_date(data["date"], "date")
        except ValueError as exc:
            return jsonify({"error": str(exc)}), 400

    target_food_id = data.get("food_id", log.food_id)
    if target_food_id is not None:
        try:
            target_food_id_int = int(target_food_id)
        except (TypeError, ValueError):
            return jsonify({"error": "Invalid food_id."}), 400

        food, err_resp = _resolve_food_for_user(target_food_id_int)
        if err_resp:
            return err_resp

        unit = data.get("unit", "g")
        quantity = (
            data.get("quantity")
            if data.get("quantity") is not None
            else (data.get("portion_grams") if "portion_grams" in data else log.portion_grams)
        )
        try:
            portion_grams = resolve_portion_grams(food, quantity, unit)
            snapshot = calculate_portion_nutrition(food, portion_grams)
        except ValueError as exc:
            return jsonify({"error": str(exc)}), 400

        log.food_id = food.id
        log.food_name = food.name[:100]
        log.portion_grams = snapshot["portion_grams"]
        log.calories = snapshot["calories"]
        log.protein = snapshot["protein"]
        log.carbs = snapshot["carbs"]
        log.fat = snapshot["fat"]
        log.source_type = "custom_food" if food.is_custom else "catalogue"
    else:
        if "food_name" in data:
            if not isinstance(data["food_name"], str) or not data["food_name"].strip():
                return jsonify({"error": "food_name must be a non-empty string."}), 400
            log.food_name = data["food_name"].strip()[:100]

        if "portion_grams" in data:
            if data["portion_grams"] is None or data["portion_grams"] == "":
                log.portion_grams = None
            else:
                try:
                    log.portion_grams = round(validate_portion_grams(data["portion_grams"]), 2)
                except ValueError as exc:
                    return jsonify({"error": str(exc)}), 400

        for field in ("calories", "protein", "carbs", "fat"):
            if field in data:
                try:
                    val = float(data[field])
                except (TypeError, ValueError):
                    return jsonify({"error": f"{field} must be a valid number."}), 400
                if val < 0:
                    return jsonify({"error": f"{field} cannot be negative."}), 400
                setattr(log, field, round(val, 2))

    db.session.commit()
    return jsonify({"message": "Food log updated successfully.", "log": _serialize_food_log(log)}), 200


@nutrition_bp.route("/logs", methods=["GET"])
@login_required
def get_my_logs():
    query = FoodLog.query.filter_by(user_id=current_user.id)

    raw_date = request.args.get("date")
    raw_start = request.args.get("start_date")
    raw_end = request.args.get("end_date")
    raw_meal_type = request.args.get("meal_type")

    try:
        if raw_date:
            exact_date = parse_iso_date(raw_date, "date")
            query = query.filter(FoodLog.date == exact_date)
        if raw_start:
            start_date = parse_iso_date(raw_start, "start_date")
            query = query.filter(FoodLog.date >= start_date)
        if raw_end:
            end_date = parse_iso_date(raw_end, "end_date")
            query = query.filter(FoodLog.date <= end_date)
        if raw_meal_type:
            meal_type = validate_meal_type(raw_meal_type)
            query = query.filter(FoodLog.meal_type == meal_type)

        limit = int(request.args.get("limit", 50))
        offset = int(request.args.get("offset", 0))
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400

    if not (1 <= limit <= 100) or offset < 0:
        return jsonify({"error": "limit must be 1..100 and offset must be >= 0."}), 400

    total = query.count()
    logs = query.order_by(FoodLog.date.desc(), FoodLog.id.desc()).offset(offset).limit(limit).all()

    grouped_by_date: dict[str, dict[str, list[dict]]] = {}
    for log in logs:
        d_str = log.date.isoformat() if log.date else "unknown"
        if d_str not in grouped_by_date:
            grouped_by_date[d_str] = {m: [] for m in (*MEAL_TYPES, "uncategorized")}
        bucket = log.meal_type if log.meal_type in MEAL_TYPES else "uncategorized"
        grouped_by_date[d_str][bucket].append(_serialize_food_log(log))

    return jsonify(
        {
            "logs": [_serialize_food_log(log) for log in logs],
            "grouped_by_date": grouped_by_date,
            "total": total,
            "limit": limit,
            "offset": offset,
            "timezone_note": "Dates are stored and queried as calendar dates (YYYY-MM-DD) in UTC by default.",
        }
    ), 200


@nutrition_bp.route("/logs/<int:user_id>", methods=["GET"])
@login_required
def get_user_logs(user_id: int):
    if user_id != current_user.id:
        return jsonify({"error": "Forbidden: access denied."}), 403
    return get_my_logs()


@nutrition_bp.route("/log/<int:log_id>", methods=["DELETE"])
@login_required
def delete_food_log(log_id: int):
    log = db.session.get(FoodLog, log_id)
    if not log:
        return jsonify({"error": "Food log not found."}), 404
    if log.user_id != current_user.id:
        return jsonify({"error": "Forbidden: cannot delete another user's food log."}), 403

    db.session.delete(log)
    db.session.commit()
    return jsonify({"message": "Food log deleted successfully."}), 200


@nutrition_bp.route("/targets", methods=["GET"])
@login_required
def get_my_targets():
    nutrition = calculate_user_nutrition(current_user, current_app.config)
    return jsonify(
        {
            "calculation_status": nutrition["calculation_status"],
            "missing_fields": nutrition["missing_fields"],
            "requires_professional_review": nutrition["requires_professional_review"],
            "activity_level": nutrition["activity_level"],
            "fitness_goal": nutrition["fitness_goal"],
            "daily_calorie_target": nutrition["daily_calorie_target"],
            "protein_target_g": nutrition["protein_target_g"],
            "carbohydrate_target_g": nutrition["carbohydrate_target_g"],
            "fat_target_g": nutrition["fat_target_g"],
            "macro_calories": nutrition["macro_calories"],
            "macro_percentages": nutrition["macro_percentages"],
            "warnings": nutrition["warnings"],
        }
    ), 200


@nutrition_bp.route("/bmi", methods=["GET"])
@login_required
def get_my_bmi():
    nutrition = calculate_user_nutrition(current_user, current_app.config)
    return jsonify(
        {
            "bmi": nutrition["bmi"],
            "bmi_category": nutrition["bmi_category"],
            "is_adult": nutrition["is_adult"],
            "calculation_status": nutrition["calculation_status"],
            "missing_fields": [f for f in nutrition["missing_fields"] if f in {"height", "weight", "age"}],
            "disclaimer": BMI_SCREENING_DISCLAIMER,
            "notice": UNDER_18_GUIDANCE_NOTICE if nutrition["is_adult"] is False else None,
        }
    ), 200


@nutrition_bp.route("/calculation-details", methods=["GET"])
@login_required
def get_my_calculation_details():
    nutrition = calculate_user_nutrition(current_user, current_app.config)
    return jsonify(nutrition), 200


@nutrition_bp.route("/daily-summary", methods=["GET"])
@login_required
def get_my_daily_summary():
    raw_date = request.args.get("date")
    target_date = None
    if raw_date:
        try:
            target_date = parse_iso_date(raw_date, "date")
        except ValueError as exc:
            return jsonify({"error": str(exc)}), 400
    return jsonify(_compute_daily_summary_for_user(current_user, target_date=target_date)), 200


@nutrition_bp.route("/daily-summary/<int:user_id>", methods=["GET"])
@login_required
def get_daily_summary(user_id: int):
    if user_id != current_user.id:
        return jsonify({"error": "Forbidden: access denied."}), 403
    return get_my_daily_summary()


@nutrition_bp.route("/ai-goal-recommendation", methods=["GET"])
@login_required
def get_my_ai_goal_recommendation():
    nutrition = calculate_user_nutrition(current_user, current_app.config)

    if nutrition["is_adult"] is False:
        return jsonify(
            {
                "current_goal": current_user.fitness_goal,
                "recommended_goal": None,
                "bmi": nutrition["bmi"],
                "bmi_category": None,
                "message": UNDER_18_GUIDANCE_NOTICE,
            }
        ), 200

    bmi = nutrition["bmi"]
    category = nutrition["bmi_category"]
    if bmi is None:
        return jsonify(
            {
                "current_goal": current_user.fitness_goal,
                "recommended_goal": None,
                "bmi": None,
                "bmi_category": None,
                "message": "Enter your height, weight, and age in your profile to view BMI-based goal context.",
            }
        ), 200

    if bmi < 18.5:
        recommended_goal = "gain_weight"
    elif bmi < 25.0:
        recommended_goal = "maintain_weight"
    else:
        recommended_goal = "lose_weight"

    return jsonify(
        {
            "current_goal": current_user.fitness_goal,
            "recommended_goal": recommended_goal,
            "bmi": bmi,
            "bmi_category": category,
            "message": (
                f"Based on adult BMI screening ({bmi} — {category}), a general starting goal is "
                f"{recommended_goal.replace('_', ' ')}. {BMI_SCREENING_DISCLAIMER}"
            ),
        }
    ), 200


@nutrition_bp.route("/ai-goal-recommendation/<int:user_id>", methods=["GET"])
@login_required
def ai_goal_recommendation(user_id: int):
    if user_id != current_user.id:
        return jsonify({"error": "Forbidden: access denied."}), 403
    return get_my_ai_goal_recommendation()
