"""Phase 7B Stage 5 meal-logging safety audit tests (single-food vs multi-food atomic endpoints)."""

import pytest

from backend.app import create_app
from backend.database.models import Food, FoodLog, MealConfirmation, db
from backend.services.nutrition_analysis_service import analyze_daily_nutrition
from backend.services.recommendation_engine import generate_food_recommendations


@pytest.fixture
def app(tmp_path):
    db_file = tmp_path / "phase7_stage5_logging_safety.db"
    return create_app(
        {
            "TESTING": True,
            "SECRET_KEY": "test-secret-key-phase7-s5-audit",
            "SQLALCHEMY_DATABASE_URI": f"sqlite:///{db_file.as_posix()}",
        }
    )


@pytest.fixture
def client(app):
    return app.test_client()


def _register_and_login(client, full_name: str, email: str, password: str = "StrongPass123"):
    csrf = client.get("/api/auth/csrf-token").get_json()["csrf_token"]
    reg = client.post(
        "/api/auth/register",
        headers={"X-CSRF-Token": csrf},
        json={
            "full_name": full_name,
            "email": email,
            "password": password,
            "confirm_password": password,
            "age": 28,
            "bmr_sex": "male",
            "height": 175.0,
            "weight": 72.0,
            "activity_level": "moderately_active",
            "fitness_goal": "maintain_weight",
        },
    )
    assert reg.status_code == 201
    login = client.post(
        "/api/auth/login",
        headers={"X-CSRF-Token": csrf},
        json={"email": email, "password": password},
    )
    assert login.status_code == 200
    return login.get_json()["csrf_token"], login.get_json()["user"]


def test_recommendation_single_food_logging_recalculation_validation_csrf_and_ownership(app, client):
    csrf_a, user_a = _register_and_login(client, "Audit User A", "audit_a@example.com")
    client_b = app.test_client()
    csrf_b, user_b = _register_and_login(client_b, "Audit User B", "audit_b@example.com")

    # Fetch real Phase 7 recommendation for User A
    recs_resp = client.get("/api/recommendation/foods?limit=3")
    assert recs_resp.status_code == 200
    rec = recs_resp.get_json()["recommendations"][0]
    food_id = rec["food_id"]
    portions = rec["suggested_portion_grams"]

    # 1. CSRF rejection -> 403
    assert (
        client.post(
            "/api/nutrition/log",
            json={"food_id": food_id, "quantity": portions, "unit": "g", "meal_type": "lunch"},
        ).status_code
        == 403
    )

    # 2. Server-side recalculation ignores tampered frontend calories/macros
    ok_resp = client.post(
        "/api/nutrition/log",
        headers={"X-CSRF-Token": csrf_a},
        json={
            "food_id": food_id,
            "quantity": portions,
            "unit": "g",
            "meal_type": "lunch",
            "calories": 1.0,
            "protein": 999.0,
            "carbs": 999.0,
            "fat": 999.0,
            "confirmation_id": "modal-rec-conf-001",
        },
    )
    assert ok_resp.status_code == 201
    saved = ok_resp.get_json()["log"]
    assert saved["calories"] == rec["calories"]
    assert saved["protein"] == rec["protein"]
    assert saved["carbs"] == rec["carbs"]
    assert saved["fat"] == rec["fat"]
    assert saved["source_type"] == "catalogue"

    # 3. Duplicate submission / network retry with same confirmation_id creates ZERO extra logs
    dup_resp = client.post(
        "/api/nutrition/log",
        headers={"X-CSRF-Token": csrf_a},
        json={
            "food_id": food_id,
            "quantity": portions,
            "unit": "g",
            "meal_type": "lunch",
            "confirmation_id": "modal-rec-conf-001",
        },
    )
    assert dup_resp.status_code == 200
    assert dup_resp.get_json()["duplicate"] is True
    assert dup_resp.get_json()["log"]["id"] == saved["id"]

    # 4. Invalid confirmation_id rejected when provided malformed
    assert (
        client.post(
            "/api/nutrition/log",
            headers={"X-CSRF-Token": csrf_a},
            json={"food_id": food_id, "quantity": 100, "unit": "g", "confirmation_id": "bad"},
        ).status_code
        == 400
    )

    # 5. Invalid portion rejection
    for bad_qty in (0, -10, 5001, "invalid"):
        assert (
            client.post(
                "/api/nutrition/log",
                headers={"X-CSRF-Token": csrf_a},
                json={"food_id": food_id, "quantity": bad_qty, "unit": "g", "meal_type": "lunch"},
            ).status_code
            == 400
        )

    # 6. Invalid food_id rejection
    assert (
        client.post(
            "/api/nutrition/log",
            headers={"X-CSRF-Token": csrf_a},
            json={"food_id": 999999, "quantity": 100, "unit": "g", "meal_type": "lunch"},
        ).status_code
        == 404
    )
    assert (
        client.post(
            "/api/nutrition/log",
            headers={"X-CSRF-Token": csrf_a},
            json={"food_id": True, "quantity": 100, "unit": "g", "meal_type": "lunch"},
        ).status_code
        == 400
    )

    # 7. Ownership checks: cannot spoof user_id or use another user's custom food
    custom_b = client_b.post(
        "/api/foods/custom",
        headers={"X-CSRF-Token": csrf_b},
        json={
            "name": "B Secret Custom Food",
            "category": "snacks",
            "calories_per_100g": 200,
            "protein_per_100g": 10,
            "carbs_per_100g": 25,
            "fat_per_100g": 6,
        },
    ).get_json()["food"]

    assert (
        client.post(
            "/api/nutrition/log",
            headers={"X-CSRF-Token": csrf_a},
            json={"food_id": custom_b["id"], "quantity": 100, "unit": "g", "meal_type": "snacks"},
        ).status_code
        == 403
    )
    assert (
        client.post(
            "/api/nutrition/log",
            headers={"X-CSRF-Token": csrf_a},
            json={"user_id": user_b["id"], "food_id": food_id, "quantity": 100, "unit": "g"},
        ).status_code
        == 403
    )

    with app.app_context():
        assert FoodLog.query.filter_by(user_id=user_a["id"]).count() == 1
        assert FoodLog.query.filter_by(user_id=user_b["id"]).count() == 0
        assert MealConfirmation.query.filter_by(user_id=user_a["id"]).count() == 1


def test_scanner_atomic_multi_food_and_idempotency_unaffected(app, client):
    csrf, user = _register_and_login(client, "Scanner Audit", "scanner_audit@example.com")
    foods = client.get("/api/foods/search?limit=2").get_json()["foods"]
    assert len(foods) >= 2

    # Atomic failure creates ZERO partial records
    fail_resp = client.post(
        "/api/nutrition/log-meal",
        headers={"X-CSRF-Token": csrf},
        json={
            "meal_type": "dinner",
            "confirmation_id": "scan-atomic-audit-01",
            "items": [
                {"food_id": foods[0]["id"], "portion_grams": 100},
                {"food_name": "Invalid Item", "calories": -20, "portion_grams": 100},
            ],
        },
    )
    assert fail_resp.status_code == 400
    with app.app_context():
        assert FoodLog.query.filter_by(user_id=user["id"]).count() == 0

    # Valid batch with same confirmation_id commits atomically once
    ok_resp = client.post(
        "/api/nutrition/log-meal",
        headers={"X-CSRF-Token": csrf},
        json={
            "meal_type": "dinner",
            "confirmation_id": "scan-atomic-audit-01",
            "items": [
                {"food_id": foods[0]["id"], "portion_grams": 100},
                {"food_id": foods[1]["id"], "portion_grams": 150},
            ],
        },
    )
    assert ok_resp.status_code == 201
    assert ok_resp.get_json()["duplicate"] is False

    # Replay does not add duplicate rows
    replay_resp = client.post(
        "/api/nutrition/log-meal",
        headers={"X-CSRF-Token": csrf},
        json={
            "meal_type": "dinner",
            "confirmation_id": "scan-atomic-audit-01",
            "items": [
                {"food_id": foods[0]["id"], "portion_grams": 100},
                {"food_id": foods[1]["id"], "portion_grams": 150},
            ],
        },
    )
    assert replay_resp.status_code == 200
    assert replay_resp.get_json()["duplicate"] is True

    with app.app_context():
        assert FoodLog.query.filter_by(user_id=user["id"]).count() == 2
        assert MealConfirmation.query.filter_by(user_id=user["id"]).count() == 1
