"""Phase 2 non-destructive backend regression test suite (updated for Phase 3 auth enforcement)."""

import io
import warnings

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from backend.app import create_app
from backend.config import PROJECT_ROOT
from backend.database.models import FoodLog, Progress, User, db
from backend.utils.bmr_calculator import calculate_bmr, calculate_tdee, predict_tdee_ai
from backend.utils.gemini_client import GeminiClient, GeminiConfigError
from backend.utils.goal_predictor import predict_goal_ai
from backend.utils.macro_calculator import get_macro_breakdown
from backend.utils.recommender import NutritionRecommender


def test_authoritative_database_preserved():
    """Verify authoritative instance/nutrition.db exists and preserves existing user and logs."""
    auth_db = PROJECT_ROOT / "instance" / "nutrition.db"
    stale_db = PROJECT_ROOT / "backend" / "instance" / "nutrition.db"
    assert auth_db.exists()
    assert not stale_db.exists()

    app = create_app()
    with app.app_context():
        users = User.query.all()
        logs = FoodLog.query.all()
        progress = Progress.query.all()
        assert len(users) == 1
        assert users[0].id == 1
        assert users[0].email == "demo@example.com"
        assert users[0].password_reset_required is True
        assert len(logs) == 4
        assert len(progress) == 0


def test_health_and_auth_guards_against_authoritative_db():
    """Verify /api/health returns 200 and protected endpoints require authentication."""
    app = create_app()
    client = app.test_client()

    health = client.get("/api/health")
    assert health.status_code == 200
    assert health.get_json()["status"] == "healthy"

    # Protected endpoints reject unauthenticated access
    assert client.get("/api/auth/profile").status_code == 401
    assert client.get("/api/nutrition/daily-summary/1").status_code == 401
    assert client.get("/api/nutrition/ai-goal-recommendation/1").status_code == 401
    assert client.get("/api/recommendation/get-advice/1").status_code == 401


def test_sqlite_foreign_keys_enabled(tmp_path):
    """Verify PRAGMA foreign_keys=ON is enforced on SQLite connections."""
    db_file = tmp_path / "fk_test.db"
    app = create_app(
        {
            "TESTING": True,
            "SQLALCHEMY_DATABASE_URI": f"sqlite:///{db_file.as_posix()}",
        }
    )
    with app.app_context():
        fk_status = db.session.execute(text("PRAGMA foreign_keys;")).scalar()
        assert fk_status == 1

        orphan = FoodLog(user_id=999, food_name="Orphan Food", calories=100.0)
        db.session.add(orphan)
        with pytest.raises(IntegrityError):
            db.session.commit()
        db.session.rollback()


def test_callable_date_defaults_and_relationships(tmp_path):
    """Verify callable date defaults and ORM relationships without cascading deletes."""
    db_file = tmp_path / "rel_test.db"
    app = create_app(
        {
            "TESTING": True,
            "SQLALCHEMY_DATABASE_URI": f"sqlite:///{db_file.as_posix()}",
        }
    )
    assert callable(FoodLog.__table__.c.date.default.arg)
    assert callable(Progress.__table__.c.date.default.arg)

    with app.app_context():
        user = User(name="Test", email="test@example.com", password="hash")
        db.session.add(user)
        db.session.commit()

        log = FoodLog(user_id=user.id, food_name="Oats", calories=150.0)
        prog = Progress(user_id=user.id, weight=70.0, bmi=22.9)
        db.session.add_all([log, prog])
        db.session.commit()

        assert len(user.food_logs) == 1
        assert len(user.progress_records) == 1
        assert log.user.id == user.id


def test_gemini_lazy_init_without_api_key(monkeypatch, tmp_path):
    """Verify app starts and GeminiClient initializes lazily even when GEMINI_API_KEY is missing."""
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)

    client_wrapper = GeminiClient()
    with pytest.raises(GeminiConfigError):
        client_wrapper.analyze_food_image(b"fake-bytes", "image/jpeg")

    db_file = tmp_path / "gemini_test.db"
    app = create_app(
        {
            "TESTING": True,
            "SQLALCHEMY_DATABASE_URI": f"sqlite:///{db_file.as_posix()}",
        }
    )
    test_client = app.test_client()
    assert test_client.get("/api/health").status_code == 200

    csrf = test_client.get("/api/auth/csrf-token").get_json()["csrf_token"]
    reg_resp = test_client.post(
        "/api/auth/register",
        headers={"X-CSRF-Token": csrf},
        json={
            "full_name": "Gemini Tester",
            "email": "gemini@example.com",
            "password": "StrongGeminiPass9",
            "confirm_password": "StrongGeminiPass9",
        },
    )
    assert reg_resp.status_code == 201
    login_resp = test_client.post(
        "/api/auth/login",
        headers={"X-CSRF-Token": csrf},
        json={"email": "gemini@example.com", "password": "StrongGeminiPass9"},
    )
    assert login_resp.status_code == 200
    auth_csrf = login_resp.get_json()["csrf_token"]

    from PIL import Image
    buf = io.BytesIO()
    Image.new("RGB", (32, 32), (100, 180, 120)).save(buf, format="JPEG")
    buf.seek(0)

    resp = test_client.post(
        "/api/food/recognize",
        headers={"X-CSRF-Token": auth_csrf},
        data={"image": (buf, "meal.jpg")},
        content_type="multipart/form-data",
    )
    assert resp.status_code == 503
    assert "GEMINI_API_KEY" in resp.get_json()["error"]


def test_production_config_requires_secret_key():
    """Verify production config fails safely if SECRET_KEY is missing or insecure."""
    with pytest.raises(RuntimeError):
        create_app({"APP_ENV": "production", "SECRET_KEY": "dev-only-secret-key-change-me"})


def test_nutrition_helpers_and_ml_artifacts_compatibility():
    """Verify nutrition calculators and sklearn 1.8.0 model artifacts load without version warnings."""
    bmr = calculate_bmr(70, 175, 25, "male")
    assert bmr == 1673.75
    assert calculate_tdee(bmr, "moderately_active") == pytest.approx(1673.75 * 1.55)
    assert get_macro_breakdown(2000, "maintain") == {"protein": 125.0, "carbs": 250.0, "fat": 55.56}

    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        tdee_ai = predict_tdee_ai(25, 70, 175, "male", "moderate")
        goal = predict_goal_ai(25, 70, 175)
        rec = NutritionRecommender()
        advice = rec.get_advice(
            {"protein": 10, "carbs": 20, "calories": 200},
            {"protein": 150, "carbs": 300, "calories": 2200},
        )
        assert tdee_ai is not None
        assert goal in {"Lose Weight", "Maintain", "Gain Muscle"}
        assert len(advice) >= 1
        sklearn_warnings = [w for w in caught if "InconsistentVersionWarning" in w.category.__name__]
        assert sklearn_warnings == []
