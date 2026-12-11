"""Idempotent, non-destructive database schema, password hygiene, and food seed migrations."""

import json
import logging
import secrets
from sqlalchemy import text
from werkzeug.security import generate_password_hash

from backend.config import PROJECT_ROOT
from backend.database.models import Food, User, db

logger = logging.getLogger(__name__)


def is_valid_werkzeug_hash(value: str | None) -> bool:
    """Return True if value matches Werkzeug pbkdf2/scrypt hash structure with valid hex digest."""
    if not isinstance(value, str):
        return False
    if not (value.startswith("pbkdf2:") or value.startswith("scrypt:")):
        return False
    parts = value.split("$")
    if len(parts) != 3:
        return False
    salt, digest = parts[1], parts[2]
    if not salt or len(digest) < 32:
        return False
    try:
        bytes.fromhex(digest)
        return True
    except ValueError:
        return False


def _looks_like_broken_hash_placeholder(value: str | None) -> bool:
    """Detect malformed hash strings (such as demo placeholders) that are not plaintext passwords."""
    if not isinstance(value, str) or not value.strip():
        return True
    return value.startswith("pbkdf2:") or value.startswith("scrypt:") or value.startswith("$")


def _seed_global_foods() -> int:
    """Idempotently seed global foods from datasets/seed_foods.json without altering existing rows."""
    seed_path = PROJECT_ROOT / "datasets" / "seed_foods.json"
    if not seed_path.exists():
        logger.warning("Seed foods dataset not found at %s", seed_path)
        return 0

    with open(seed_path, "r", encoding="utf-8") as f:
        items = json.load(f)

    existing_global_names = {
        row[0].strip().lower()
        for row in db.session.query(Food.name).filter(Food.is_custom.is_(False)).all()
    }

    added = 0
    for item in items:
        name = item["name"].strip()
        if name.lower() in existing_global_names:
            continue
        conversions = item.get("serving_conversions")
        food = Food(
            name=name,
            category=item["category"],
            calories_per_100g=float(item["calories_per_100g"]),
            protein_per_100g=float(item["protein_per_100g"]),
            carbs_per_100g=float(item["carbs_per_100g"]),
            fat_per_100g=float(item["fat_per_100g"]),
            fiber_per_100g=float(item["fiber_per_100g"]) if item.get("fiber_per_100g") is not None else None,
            sugar_per_100g=float(item["sugar_per_100g"]) if item.get("sugar_per_100g") is not None else None,
            source=item["source"],
            data_quality=item["data_quality"],
            serving_conversions=json.dumps(conversions) if conversions else None,
            is_custom=False,
            created_by_user_id=None,
        )
        db.session.add(food)
        existing_global_names.add(name.lower())
        added += 1

    if added:
        db.session.commit()
    return added


def run_safe_migrations() -> dict:
    """
    Safely upgrade existing SQLite schema, password storage, and food catalogue in place:
    - Adds User.password_reset_required and User.bmr_sex columns if missing.
    - Adds FoodLog snapshot columns (food_id, portion_grams, meal_type, source_type, created_at) if missing,
      preserving all existing FoodLog records and historical values untouched.
    - Migrates any legacy plaintext passwords to Werkzeug hashes without logging them.
    - Locks invalid placeholder hashes with password_reset_required=True rather than inventing credentials.
    - Normalizes emails to lowercase when safe.
    - Seeds global food catalogue idempotently from datasets/seed_foods.json.
    """
    summary = {
        "added_password_reset_column": False,
        "added_bmr_sex_column": False,
        "added_food_log_columns": [],
        "plaintext_migrated": 0,
        "invalid_hashes_locked": 0,
        "emails_normalized": 0,
        "foods_seeded": 0,
    }

    user_cols = [row[1] for row in db.session.execute(text("PRAGMA table_info(user)")).fetchall()]
    if "password_reset_required" not in user_cols:
        db.session.execute(
            text("ALTER TABLE user ADD COLUMN password_reset_required BOOLEAN NOT NULL DEFAULT 0")
        )
        db.session.commit()
        summary["added_password_reset_column"] = True
    if "bmr_sex" not in user_cols:
        db.session.execute(
            text("ALTER TABLE user ADD COLUMN bmr_sex VARCHAR(20)")
        )
        db.session.commit()
        summary["added_bmr_sex_column"] = True

    log_cols = [row[1] for row in db.session.execute(text("PRAGMA table_info(food_log)")).fetchall()]
    food_log_additions = {
        "food_id": "INTEGER REFERENCES food(id)",
        "portion_grams": "FLOAT",
        "meal_type": "VARCHAR(20)",
        "source_type": "VARCHAR(30)",
        "created_at": "DATETIME",
    }
    for col_name, col_ddl in food_log_additions.items():
        if col_name not in log_cols:
            db.session.execute(text(f"ALTER TABLE food_log ADD COLUMN {col_name} {col_ddl}"))
            summary["added_food_log_columns"].append(col_name)
    if summary["added_food_log_columns"]:
        db.session.commit()

    users = User.query.order_by(User.id.asc()).all()
    seen_emails = {u.email.strip().lower() for u in users if u.email}

    for user in users:
        if user.email:
            normalized = user.email.strip().lower()
            if user.email != normalized and normalized not in (seen_emails - {user.email.lower()}):
                user.email = normalized
                summary["emails_normalized"] += 1

        pw = user.password
        if is_valid_werkzeug_hash(pw):
            continue

        if _looks_like_broken_hash_placeholder(pw):
            user.password = generate_password_hash(secrets.token_urlsafe(32))
            user.password_reset_required = True
            summary["invalid_hashes_locked"] += 1
            logger.warning("User id=%s had an invalid password placeholder and was marked for password reset.", user.id)
        else:
            user.password = generate_password_hash(pw)
            user.password_reset_required = False
            summary["plaintext_migrated"] += 1

    if any(
        [
            summary["plaintext_migrated"],
            summary["invalid_hashes_locked"],
            summary["emails_normalized"],
        ]
    ):
        db.session.commit()

    summary["foods_seeded"] = _seed_global_foods()
    return summary
