"""Authenticated food catalogue search and custom food management routes."""

from flask import Blueprint, jsonify, request
from flask_login import current_user, login_required
from sqlalchemy import or_

from backend.database.models import Food, FoodLog, db
from backend.services.food_service import (
    FOOD_CATEGORIES,
    validate_custom_food_payload,
    validate_food_category,
)

foods_bp = Blueprint("foods", __name__)


@foods_bp.route("/search", methods=["GET"])
@login_required
def search_foods():
    q = (request.args.get("q") or "").strip()
    if len(q) > 100:
        return jsonify({"error": "Search query must not exceed 100 characters."}), 400

    raw_category = (request.args.get("category") or "").strip()
    category = None
    if raw_category:
        try:
            category = validate_food_category(raw_category)
        except ValueError as exc:
            return jsonify({"error": str(exc)}), 400

    try:
        limit = int(request.args.get("limit", 20))
        offset = int(request.args.get("offset", 0))
    except (TypeError, ValueError):
        return jsonify({"error": "limit and offset must be integers."}), 400

    if not (1 <= limit <= 50) or offset < 0:
        return jsonify({"error": "limit must be 1..50 and offset must be >= 0."}), 400

    query = Food.query.filter(
        or_(Food.is_custom.is_(False), Food.created_by_user_id == current_user.id)
    )
    if q:
        query = query.filter(Food.name.ilike(f"%{q}%"))
    if category:
        query = query.filter(Food.category == category)

    total = query.count()
    items = query.order_by(Food.is_custom.desc(), Food.name.asc()).offset(offset).limit(limit).all()

    return jsonify(
        {
            "foods": [item.to_dict() for item in items],
            "total": total,
            "limit": limit,
            "offset": offset,
            "categories": FOOD_CATEGORIES,
        }
    ), 200


@foods_bp.route("/<int:food_id>", methods=["GET"])
@login_required
def get_food_detail(food_id: int):
    food = db.session.get(Food, food_id)
    if not food:
        return jsonify({"error": "Food not found."}), 404
    if food.is_custom and food.created_by_user_id != current_user.id:
        return jsonify({"error": "Forbidden: access denied."}), 403
    return jsonify({"food": food.to_dict()}), 200


@foods_bp.route("/custom", methods=["POST"])
@login_required
def create_custom_food():
    data = request.get_json(silent=True)
    try:
        cleaned = validate_custom_food_payload(data)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400

    food = Food(
        name=cleaned["name"],
        category=cleaned["category"],
        calories_per_100g=cleaned["calories_per_100g"],
        protein_per_100g=cleaned["protein_per_100g"],
        carbs_per_100g=cleaned["carbs_per_100g"],
        fat_per_100g=cleaned["fat_per_100g"],
        fiber_per_100g=cleaned["fiber_per_100g"],
        sugar_per_100g=cleaned["sugar_per_100g"],
        source="User-provided",
        data_quality="user_provided",
        serving_conversions=None,
        is_custom=True,
        created_by_user_id=current_user.id,
    )
    db.session.add(food)
    db.session.commit()
    return jsonify({"message": "Custom food created successfully.", "food": food.to_dict()}), 201


@foods_bp.route("/custom/<int:food_id>", methods=["PUT"])
@login_required
def update_custom_food(food_id: int):
    food = db.session.get(Food, food_id)
    if not food:
        return jsonify({"error": "Food not found."}), 404
    if not food.is_custom:
        return jsonify({"error": "Forbidden: global food records cannot be modified."}), 403
    if food.created_by_user_id != current_user.id:
        return jsonify({"error": "Forbidden: cannot modify another user's custom food."}), 403

    data = request.get_json(silent=True)
    try:
        cleaned = validate_custom_food_payload(data)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400

    for key, val in cleaned.items():
        setattr(food, key, val)
    db.session.commit()
    return jsonify({"message": "Custom food updated successfully.", "food": food.to_dict()}), 200


@foods_bp.route("/custom/<int:food_id>", methods=["DELETE"])
@login_required
def delete_custom_food(food_id: int):
    food = db.session.get(Food, food_id)
    if not food:
        return jsonify({"error": "Food not found."}), 404
    if not food.is_custom:
        return jsonify({"error": "Forbidden: global food records cannot be deleted."}), 403
    if food.created_by_user_id != current_user.id:
        return jsonify({"error": "Forbidden: cannot delete another user's custom food."}), 403

    # Preserve historical FoodLog snapshots by detaching reference before removing custom food
    FoodLog.query.filter_by(food_id=food.id).update({"food_id": None})
    db.session.delete(food)
    db.session.commit()
    return jsonify({"message": "Custom food deleted successfully."}), 200
