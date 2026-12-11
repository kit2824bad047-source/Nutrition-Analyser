"""Authentication, session, and user profile API routes."""

from flask import Blueprint, jsonify, make_response, request, session
from flask_login import current_user, login_required, login_user, logout_user
from werkzeug.security import check_password_hash, generate_password_hash

from backend.database.models import User, db
from backend.utils.security import (
    ensure_csrf_token,
    normalize_and_validate_email,
    rotate_csrf_token,
    validate_password_strength,
    validate_profile_payload,
)

auth_bp = Blueprint("auth", __name__)


@auth_bp.route("/csrf-token", methods=["GET"])
def get_csrf_token():
    """Issue a session-bound CSRF token without caching."""
    token = ensure_csrf_token()
    resp = make_response(jsonify({"csrf_token": token}), 200)
    resp.headers["Cache-Control"] = "no-store"
    return resp


@auth_bp.route("/register", methods=["POST"])
def register():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({"error": "Invalid JSON payload."}), 400

    raw_name = data.get("full_name") if "full_name" in data else data.get("name")
    if not isinstance(raw_name, str) or not (2 <= len(raw_name.strip()) <= 100):
        return jsonify({"error": "Full name must be between 2 and 100 characters."}), 400
    full_name = raw_name.strip()

    email, email_err = normalize_and_validate_email(data.get("email"))
    if email_err:
        return jsonify({"error": email_err}), 400

    password = data.get("password")
    confirm_password = data.get("confirm_password")

    pw_err = validate_password_strength(password)
    if pw_err:
        return jsonify({"error": pw_err}), 400

    if not isinstance(confirm_password, str) or password != confirm_password:
        return jsonify({"error": "Passwords do not match."}), 400

    if User.query.filter_by(email=email).first():
        return jsonify({"error": "An account with this email already exists."}), 409

    # Validate optional biometric profile fields if supplied at registration
    optional_payload = {
        k: data[k]
        for k in ("age", "gender", "bmr_sex", "height", "weight", "activity_level", "fitness_goal")
        if k in data
    }
    cleaned_profile, profile_err, profile_status = validate_profile_payload(optional_payload, current_user_id=-1)
    if profile_err:
        return jsonify({"error": profile_err}), profile_status

    new_user = User(
        name=full_name,
        email=email,
        password=generate_password_hash(password),
        password_reset_required=False,
        age=cleaned_profile.get("age"),
        gender=cleaned_profile.get("gender"),
        bmr_sex=cleaned_profile.get("bmr_sex"),
        height=cleaned_profile.get("height"),
        weight=cleaned_profile.get("weight"),
        activity_level=cleaned_profile.get("activity_level"),
        fitness_goal=cleaned_profile.get("fitness_goal"),
    )
    db.session.add(new_user)
    db.session.commit()

    return jsonify({"message": "User registered successfully.", "user": new_user.to_safe_dict()}), 201


@auth_bp.route("/login", methods=["POST"])
def login():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({"error": "Invalid JSON payload."}), 400

    email, email_err = normalize_and_validate_email(data.get("email"))
    password = data.get("password")
    remember_me = bool(data.get("remember_me", False))

    if email_err or not isinstance(password, str) or not password:
        return jsonify({"error": "Invalid email or password."}), 401

    user = User.query.filter_by(email=email).first()
    if not user or user.password_reset_required or not check_password_hash(user.password, password):
        return jsonify({"error": "Invalid email or password."}), 401

    # Establish a fresh authenticated session to prevent session fixation
    session.clear()
    new_csrf = rotate_csrf_token()
    session.permanent = True
    login_user(user, remember=remember_me)

    return jsonify(
        {
            "message": "Login successful.",
            "user": user.to_safe_dict(),
            "csrf_token": new_csrf,
        }
    ), 200


@auth_bp.route("/logout", methods=["POST"])
@login_required
def logout():
    logout_user()
    session.clear()
    new_csrf = rotate_csrf_token()
    return jsonify({"message": "Logged out successfully.", "csrf_token": new_csrf}), 200


@auth_bp.route("/profile", methods=["GET"])
@login_required
def get_profile():
    return jsonify({"user": current_user.to_safe_dict()}), 200


@auth_bp.route("/profile", methods=["PUT"])
@login_required
def update_profile():
    data = request.get_json(silent=True)
    cleaned, err, status = validate_profile_payload(data, current_user.id)
    if err:
        return jsonify({"error": err}), status

    if not cleaned:
        return jsonify({"error": "No valid profile fields provided to update."}), 400

    for field, value in cleaned.items():
        setattr(current_user, field, value)

    db.session.commit()
    return jsonify({"message": "Profile updated successfully.", "user": current_user.to_safe_dict()}), 200


@auth_bp.route("/change-password", methods=["POST"])
@login_required
def change_password():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({"error": "Invalid JSON payload."}), 400

    current_password = data.get("current_password")
    new_password = data.get("new_password")
    confirm_password = data.get("confirm_password")

    if not isinstance(current_password, str) or not current_password:
        return jsonify({"error": "Current password is required."}), 400

    if not check_password_hash(current_user.password, current_password):
        return jsonify({"error": "Current password is incorrect."}), 401

    pw_err = validate_password_strength(new_password)
    if pw_err:
        return jsonify({"error": pw_err}), 400

    if not isinstance(confirm_password, str) or new_password != confirm_password:
        return jsonify({"error": "New passwords do not match."}), 400

    if new_password == current_password:
        return jsonify({"error": "New password must be different from your current password."}), 400

    current_user.password = generate_password_hash(new_password)
    current_user.password_reset_required = False
    db.session.commit()

    new_csrf = rotate_csrf_token()
    return jsonify({"message": "Password changed successfully.", "csrf_token": new_csrf}), 200
