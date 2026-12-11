"""Security, CSRF, and input validation helpers."""

import hmac
import re
import secrets
from flask import session

from backend.services.nutrition_calculator import (
    normalize_activity_level,
    normalize_calculation_sex,
    normalize_fitness_goal,
    validate_age,
    validate_height_cm,
    validate_weight_kg,
)

_EMAIL_RE = re.compile(r"^[a-z0-9._%+-]+@[a-z0-9.-]+\.[a-z]{2,}$")

_COMMON_WEAK_PASSWORDS = {
    "password",
    "password1",
    "password123",
    "12345678",
    "123456789",
    "qwerty123",
    "admin123",
    "letmein123",
    "welcome123",
}

ALLOWED_GENDERS = {"male", "female", "other", "prefer_not_to_say"}
PROTECTED_PROFILE_FIELDS = {"id", "email", "password", "password_reset_required", "created_at"}


def ensure_csrf_token() -> str:
    """Return the session CSRF token, creating one if absent."""
    token = session.get("_csrf_token")
    if not token:
        token = secrets.token_urlsafe(32)
        session["_csrf_token"] = token
    return token


def rotate_csrf_token() -> str:
    """Generate and store a fresh CSRF token in the current session."""
    token = secrets.token_urlsafe(32)
    session["_csrf_token"] = token
    return token


def verify_csrf_token(provided_token: str | None) -> bool:
    """Verify the provided CSRF token against the session token in constant time."""
    expected = session.get("_csrf_token")
    if not isinstance(provided_token, str) or not isinstance(expected, str):
        return False
    if not provided_token or not expected:
        return False
    return hmac.compare_digest(provided_token, expected)


def normalize_and_validate_email(raw_email: str | None) -> tuple[str | None, str | None]:
    """Normalize and validate an email address. Returns (normalized_email, error_message)."""
    if not isinstance(raw_email, str):
        return None, "A valid email address is required."
    email = raw_email.strip().lower()
    if not email or len(email) > 100 or not _EMAIL_RE.match(email):
        return None, "Invalid email address format."
    return email, None


def validate_password_strength(password: str | None) -> str | None:
    """Validate password complexity. Returns an error message or None if valid."""
    if not isinstance(password, str) or not password:
        return "Password is required."
    if len(password) < 8:
        return "Password must be at least 8 characters long."
    if len(password) > 128:
        return "Password must not exceed 128 characters."
    if password.lower() in _COMMON_WEAK_PASSWORDS:
        return "Password is too common. Please choose a stronger password."
    if not any(c.islower() for c in password):
        return "Password must contain at least one lowercase letter."
    if not any(c.isupper() for c in password):
        return "Password must contain at least one uppercase letter."
    if not any(c.isdigit() for c in password):
        return "Password must contain at least one number."
    return None


def validate_profile_payload(data: dict, current_user_id: int) -> tuple[dict, str | None, int]:
    """
    Validate incoming profile update data using centralized nutrition domain validators.
    Returns (cleaned_fields, error_message, http_status).
    """
    if not isinstance(data, dict):
        return {}, "Invalid JSON payload.", 400

    if "id" in data and data["id"] != current_user_id:
        return {}, "Forbidden: cannot modify another user's profile.", 403

    attempted_protected = [k for k in PROTECTED_PROFILE_FIELDS if k in data and k != "id"]
    if attempted_protected:
        return (
            {},
            f"Protected account fields cannot be modified here: {', '.join(sorted(attempted_protected))}.",
            400,
        )

    cleaned: dict = {}

    if "full_name" in data or "name" in data:
        raw_name = data.get("full_name") if "full_name" in data else data.get("name")
        if not isinstance(raw_name, str) or not (2 <= len(raw_name.strip()) <= 100):
            return {}, "Full name must be between 2 and 100 characters.", 400
        cleaned["name"] = raw_name.strip()

    if "age" in data:
        if data["age"] is None or data["age"] == "":
            cleaned["age"] = None
        else:
            try:
                if isinstance(data["age"], float) and not data["age"].is_integer():
                    raise ValueError("Age must be a whole number of years.")
                cleaned["age"] = validate_age(data["age"])
            except ValueError as exc:
                return {}, str(exc), 400

    if "height" in data:
        if data["height"] is None or data["height"] == "":
            cleaned["height"] = None
        else:
            try:
                cleaned["height"] = round(validate_height_cm(data["height"]), 2)
            except ValueError as exc:
                return {}, str(exc), 400

    if "weight" in data:
        if data["weight"] is None or data["weight"] == "":
            cleaned["weight"] = None
        else:
            try:
                cleaned["weight"] = round(validate_weight_kg(data["weight"]), 2)
            except ValueError as exc:
                return {}, str(exc), 400

    if "gender" in data:
        if data["gender"] is None or data["gender"] == "":
            cleaned["gender"] = None
        else:
            gender = str(data["gender"]).strip().lower().replace(" ", "_")
            if gender not in ALLOWED_GENDERS:
                return {}, "Gender must be one of: male, female, other, prefer_not_to_say.", 400
            cleaned["gender"] = gender

    if "bmr_sex" in data:
        if data["bmr_sex"] is None or data["bmr_sex"] == "":
            cleaned["bmr_sex"] = None
        else:
            try:
                cleaned["bmr_sex"] = normalize_calculation_sex(data["bmr_sex"])
            except ValueError as exc:
                return {}, str(exc), 400

    if "activity_level" in data:
        if data["activity_level"] is None or data["activity_level"] == "":
            cleaned["activity_level"] = None
        else:
            try:
                cleaned["activity_level"] = normalize_activity_level(data["activity_level"])
            except ValueError as exc:
                return {}, str(exc), 400

    if "fitness_goal" in data:
        if data["fitness_goal"] is None or data["fitness_goal"] == "":
            cleaned["fitness_goal"] = None
        else:
            try:
                cleaned["fitness_goal"] = normalize_fitness_goal(data["fitness_goal"])
            except ValueError as exc:
                return {}, str(exc), 400

    return cleaned, None, 200
