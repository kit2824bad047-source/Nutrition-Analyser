"""Centralized configuration for the AI-Powered Smart Nutrition Analyser backend."""

from datetime import timedelta
import os
from pathlib import Path
from dotenv import load_dotenv

BACKEND_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = BACKEND_DIR.parent
FRONTEND_DIR = PROJECT_ROOT / "frontend"
MODELS_DIR = BACKEND_DIR / "models"
INSTANCE_DIR = PROJECT_ROOT / "instance"
DEFAULT_DB_PATH = INSTANCE_DIR / "nutrition.db"

load_dotenv(PROJECT_ROOT / ".env")

_INSECURE_SECRET_PLACEHOLDERS = {
    "",
    "dev-secret-key-123",
    "dev-only-secret-key-change-me",
    "change-me-in-production",
    "your-secret-key-here",
}


class Config:
    """Application configuration loaded from environment variables."""

    APP_ENV = os.getenv("APP_ENV", os.getenv("FLASK_ENV", "development")).strip().lower()
    DEBUG = os.getenv("FLASK_DEBUG", "false").strip().lower() in {"1", "true", "yes"}

    SECRET_KEY = os.getenv("SECRET_KEY") or "dev-only-secret-key-change-me"

    SQLALCHEMY_DATABASE_URI = os.getenv("DATABASE_URL") or f"sqlite:///{DEFAULT_DB_PATH.as_posix()}"
    SQLALCHEMY_TRACK_MODIFICATIONS = False

    # Session & cookie security
    SESSION_COOKIE_HTTPONLY = True
    SESSION_COOKIE_SAMESITE = "Lax"
    SESSION_COOKIE_SECURE = APP_ENV == "production"
    REMEMBER_COOKIE_HTTPONLY = True
    REMEMBER_COOKIE_SAMESITE = "Lax"
    REMEMBER_COOKIE_SECURE = APP_ENV == "production"
    REMEMBER_COOKIE_DURATION = timedelta(days=14)
    PERMANENT_SESSION_LIFETIME = timedelta(hours=12)
    SESSION_REFRESH_EACH_REQUEST = True
    CSRF_ENABLED = True

    GEMINI_API_KEY = os.getenv("GEMINI_API_KEY")
    GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-2.5-flash")
    MAX_IMAGE_UPLOAD_BYTES = 8 * 1024 * 1024  # 8 MB limit for meal photos
    MAX_CONTENT_LENGTH = 9 * 1024 * 1024      # Request payload ceiling slightly above 8 MB

    # Phase 4: Configurable nutrition calculation defaults (starting planning estimates)
    NUTRITION_GOAL_ADJUSTMENTS = {
        "lose_weight": -0.125,     # 12.5% below TDEE (10-15% initial policy)
        "maintain_weight": 0.0,    # Equal to TDEE
        "gain_weight": 0.075,      # 7.5% above TDEE (5-10% initial policy)
    }
    NUTRITION_MACRO_ALLOCATION = {
        "protein": 0.25,
        "carbohydrates": 0.45,
        "fat": 0.30,
    }
    NUTRITION_LOW_ENERGY_REVIEW_THRESHOLD = 1200.0
    NUTRITION_HIGH_ENERGY_REVIEW_THRESHOLD = 4500.0

    # Phase 7: Nutrition analysis, weekly insights, and assistant safety configuration
    NUTRITION_TARGET_TOLERANCE_LOW = 0.90
    NUTRITION_TARGET_TOLERANCE_HIGH = 1.10
    WEEKLY_INSIGHTS_DEFAULT_DAYS = 7
    WEEKLY_INSIGHTS_MAX_DAYS = 31
    RECOMMENDATION_DEFAULT_LIMIT = 5
    RECOMMENDATION_MAX_LIMIT = 10
    ASSISTANT_RATE_LIMIT_PER_MIN = 10
    ASSISTANT_RATE_LIMIT_WINDOW_SECONDS = 60
    ASSISTANT_MAX_QUESTION_CHARS = 300
    ASSISTANT_MAX_ANSWER_CHARS = 1200

    _raw_origins = os.getenv("CORS_ORIGINS", "*").strip()
    CORS_ORIGINS = "*" if _raw_origins == "*" else [o.strip() for o in _raw_origins.split(",") if o.strip()]

    @classmethod
    def validate(cls, app_config: dict) -> None:
        """Fail safely when required production configuration is missing or insecure."""
        env = str(app_config.get("APP_ENV", cls.APP_ENV)).lower()
        secret = (app_config.get("SECRET_KEY") or "").strip()
        if env == "production" and secret in _INSECURE_SECRET_PLACEHOLDERS:
            raise RuntimeError(
                "SECRET_KEY environment variable must be set to a secure non-default value in production."
            )
