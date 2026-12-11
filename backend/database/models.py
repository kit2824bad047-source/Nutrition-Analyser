"""SQLAlchemy ORM models and SQLite foreign-key enforcement."""

from datetime import datetime, timezone
import json
import sqlite3
from flask_login import UserMixin
from flask_sqlalchemy import SQLAlchemy
from sqlalchemy import Engine, event

db = SQLAlchemy()


@event.listens_for(Engine, "connect")
def _set_sqlite_pragma(dbapi_connection, connection_record):
    """Enable SQLite foreign-key enforcement on every new connection."""
    if isinstance(dbapi_connection, sqlite3.Connection):
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON;")
        cursor.close()


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _utc_today():
    return datetime.now(timezone.utc).date()


class User(UserMixin, db.Model):
    __tablename__ = "user"

    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(100), nullable=False)
    email = db.Column(db.String(100), unique=True, nullable=False, index=True)
    password = db.Column(db.String(200), nullable=False)
    password_reset_required = db.Column(db.Boolean, default=False, nullable=False)
    age = db.Column(db.Integer, nullable=True)
    gender = db.Column(db.String(20), nullable=True)
    bmr_sex = db.Column(db.String(20), nullable=True)
    height = db.Column(db.Float, nullable=True)
    weight = db.Column(db.Float, nullable=True)
    activity_level = db.Column(db.String(50), nullable=True)
    fitness_goal = db.Column(db.String(50), nullable=True)
    created_at = db.Column(db.DateTime, default=_utc_now, nullable=False)

    # Relationships without delete cascades to protect existing user data
    food_logs = db.relationship("FoodLog", back_populates="user", lazy=True)
    progress_records = db.relationship("Progress", back_populates="user", lazy=True)
    custom_foods = db.relationship("Food", back_populates="creator", lazy=True)

    @property
    def is_active(self) -> bool:
        """Inactive accounts (such as pending forced password reset) cannot authenticate."""
        return not bool(self.password_reset_required)

    def to_safe_dict(self) -> dict:
        """Return only safe, non-sensitive user profile fields."""
        return {
            "id": self.id,
            "full_name": self.name,
            "email": self.email,
            "age": self.age,
            "gender": self.gender,
            "bmr_sex": self.bmr_sex,
            "height": self.height,
            "weight": self.weight,
            "activity_level": self.activity_level,
            "fitness_goal": self.fitness_goal,
            "created_at": self.created_at.isoformat() if self.created_at else None,
        }


class Food(db.Model):
    """Global and user-created food nutrition catalogue (per 100g reference)."""

    __tablename__ = "food"

    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(120), nullable=False, index=True)
    category = db.Column(db.String(50), nullable=False, index=True)
    calories_per_100g = db.Column(db.Float, nullable=False)
    protein_per_100g = db.Column(db.Float, nullable=False)
    carbs_per_100g = db.Column(db.Float, nullable=False)
    fat_per_100g = db.Column(db.Float, nullable=False)
    fiber_per_100g = db.Column(db.Float, nullable=True)
    sugar_per_100g = db.Column(db.Float, nullable=True)
    source = db.Column(db.String(160), nullable=False)
    data_quality = db.Column(db.String(40), nullable=False)
    serving_conversions = db.Column(db.Text, nullable=True)
    is_custom = db.Column(db.Boolean, default=False, nullable=False, index=True)
    created_by_user_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=True, index=True)
    created_at = db.Column(db.DateTime, default=_utc_now, nullable=False)

    creator = db.relationship("User", back_populates="custom_foods")
    food_logs = db.relationship("FoodLog", back_populates="food", lazy=True)

    def get_serving_conversions(self) -> dict[str, float]:
        if not self.serving_conversions:
            return {}
        try:
            parsed = json.loads(self.serving_conversions)
            return parsed if isinstance(parsed, dict) else {}
        except (TypeError, ValueError):
            return {}

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "name": self.name,
            "category": self.category,
            "calories_per_100g": self.calories_per_100g,
            "protein_per_100g": self.protein_per_100g,
            "carbs_per_100g": self.carbs_per_100g,
            "fat_per_100g": self.fat_per_100g,
            "fiber_per_100g": self.fiber_per_100g,
            "sugar_per_100g": self.sugar_per_100g,
            "source": self.source,
            "data_quality": self.data_quality,
            "serving_conversions": self.get_serving_conversions(),
            "is_custom": bool(self.is_custom),
            "created_by_user_id": self.created_by_user_id,
        }


class FoodLog(db.Model):
    __tablename__ = "food_log"

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False, index=True)
    food_id = db.Column(db.Integer, db.ForeignKey("food.id"), nullable=True, index=True)
    food_name = db.Column(db.String(100), nullable=False)
    calories = db.Column(db.Float, nullable=False)
    protein = db.Column(db.Float, default=0.0, nullable=True)
    carbs = db.Column(db.Float, default=0.0, nullable=True)
    fat = db.Column(db.Float, default=0.0, nullable=True)
    portion_grams = db.Column(db.Float, nullable=True)
    meal_type = db.Column(db.String(20), nullable=True, index=True)
    source_type = db.Column(db.String(30), nullable=True)
    date = db.Column(db.Date, default=_utc_today, nullable=False, index=True)
    created_at = db.Column(db.DateTime, default=_utc_now, nullable=True)

    user = db.relationship("User", back_populates="food_logs")
    food = db.relationship("Food", back_populates="food_logs")


class MealConfirmation(db.Model):
    """Idempotency record preventing duplicate multi-item meal confirmations."""

    __tablename__ = "meal_confirmation"
    __table_args__ = (
        db.UniqueConstraint("user_id", "confirmation_key", name="uq_meal_confirmation_user_key"),
    )

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False, index=True)
    confirmation_key = db.Column(db.String(64), nullable=False)
    log_ids = db.Column(db.Text, nullable=False, default="[]")
    created_at = db.Column(db.DateTime, default=_utc_now, nullable=False)


class Progress(db.Model):
    __tablename__ = "progress"

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False, index=True)
    weight = db.Column(db.Float, nullable=False)
    bmi = db.Column(db.Float, nullable=True)
    date = db.Column(db.Date, default=_utc_today, nullable=False, index=True)

    user = db.relationship("User", back_populates="progress_records")
