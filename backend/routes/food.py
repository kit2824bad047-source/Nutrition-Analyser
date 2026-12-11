"""Authenticated food image recognition API blueprint (Phase 6)."""

from flask import Blueprint, current_app, jsonify, request
from flask_login import current_user, login_required

from backend.services.food_recognition_service import validate_and_enrich_recognition
from backend.services.image_validation import ImageValidationError, validate_uploaded_image
from backend.utils.food_recognizer import FoodRecognizer
from backend.utils.gemini_client import (
    GeminiConfigError,
    GeminiRateLimitError,
    GeminiServiceError,
    GeminiTimeoutError,
)

food_bp = Blueprint("food", __name__)
recognizer = FoodRecognizer()


@food_bp.route("/recognize", methods=["POST"])
@login_required
def recognize_food():
    if "image" not in request.files:
        return jsonify({"error": "No image uploaded."}), 400

    file = request.files["image"]
    max_bytes = current_app.config.get("MAX_IMAGE_UPLOAD_BYTES", 8 * 1024 * 1024)

    try:
        image_data, canonical_mime = validate_uploaded_image(file, max_bytes=max_bytes)
    except ImageValidationError as exc:
        return jsonify({"error": str(exc)}), exc.status_code

    try:
        raw_result = recognizer.recognize_image_data(image_data, canonical_mime)
        enriched = validate_and_enrich_recognition(raw_result, user_id=current_user.id)
        return jsonify(enriched), 200
    except GeminiConfigError as exc:
        return jsonify({"error": str(exc)}), 503
    except GeminiRateLimitError as exc:
        return jsonify({"error": str(exc)}), 429
    except GeminiTimeoutError as exc:
        return jsonify({"error": str(exc)}), 504
    except GeminiServiceError as exc:
        return jsonify({"error": str(exc)}), 502
    except Exception:
        return jsonify({"error": "Unexpected food recognition error. Please try again or log manually."}), 500
