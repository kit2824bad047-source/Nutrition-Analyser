"""Phase 6.1 automated tests for atomic multi-food meal confirmation and idempotency."""

import pytest
from sqlalchemy.exc import SQLAlchemyError

from backend.app import create_app
from backend.database.models import FoodLog, MealConfirmation, db


@pytest.fixture
def app(tmp_path):
    db_file = tmp_path / "phase6_1_test.db"
    return create_app(
        {
            "TESTING": True,
            "SECRET_KEY": "test-secret-key-phase6-1-32bytes",
            "SQLALCHEMY_DATABASE_URI": f"sqlite:///{db_file.as_posix()}",
        }
    )


@pytest.fixture
def client(app):
    return app.test_client()


def _get_csrf(client) -> str:
    resp = client.get("/api/auth/csrf-token")
    assert resp.status_code == 200
    return resp.get_json()["csrf_token"]


def _register_and_login(client, full_name, email, password="StrongPass1"):
    csrf = _get_csrf(client)
    reg = client.post(
        "/api/auth/register",
        headers={"X-CSRF-Token": csrf},
        json={
            "full_name": full_name,
            "email": email,
            "password": password,
            "confirm_password": password,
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


def test_atomic_multi_item_confirmation_recalculates_catalogue_and_preserves_ai(app, client):
    csrf, user = _register_and_login(client, "Atomic User", "atomic1@example.com")

    idli = client.get("/api/foods/search?q=Idli").get_json()["foods"][0]
    rice = client.get("/api/foods/search?q=Plain Rice").get_json()["foods"][0]

    resp = client.post(
        "/api/nutrition/log-meal",
        headers={"X-CSRF-Token": csrf},
        json={
            "meal_type": "lunch",
            "date": "2026-03-15",
            "confirmation_id": "conf-atomic-001",
            "items": [
                {
                    "food_id": idli["id"],
                    "portion_grams": 150,
                    # Spoofed frontend calories must be ignored when food_id is provided
                    "calories": 9999,
                    "protein": 999,
                },
                {
                    "food_id": rice["id"],
                    "portion_grams": 200,
                },
                {
                    "food_name": "Spicy Coconut Chutney",
                    "calories": 95,
                    "protein": 1.5,
                    "carbs": 4.0,
                    "fat": 8.0,
                    "portion_grams": 35,
                    "source_type": "gemini_scan",
                },
            ],
        },
    )
    assert resp.status_code == 201
    body = resp.get_json()
    assert body["duplicate"] is False
    logs = body["logs"]
    assert len(logs) == 3

    # Idli 150g * 130 kcal/100g = 195.0 kcal (spoofed 9999 ignored)
    assert logs[0]["calories"] == pytest.approx(195.0)
    assert logs[0]["source_type"] == "catalogue"
    assert logs[0]["meal_type"] == "lunch"
    assert logs[0]["date"] == "2026-03-15"

    # Rice 200g * 130 kcal/100g = 260.0 kcal
    assert logs[1]["calories"] == pytest.approx(260.0)
    assert logs[1]["source_type"] == "catalogue"

    # AI-estimated item preserved as gemini_scan
    assert logs[2]["food_id"] is None
    assert logs[2]["calories"] == pytest.approx(95.0)
    assert logs[2]["source_type"] == "gemini_scan"

    with app.app_context():
        assert FoodLog.query.filter_by(user_id=user["id"]).count() == 3
        assert MealConfirmation.query.filter_by(user_id=user["id"]).count() == 1


def test_invalid_second_item_causes_zero_items_saved_and_retry_succeeds(app, client):
    csrf, user = _register_and_login(client, "Rollback User", "rollback@example.com")
    idli = client.get("/api/foods/search?q=Idli").get_json()["foods"][0]

    bad_resp = client.post(
        "/api/nutrition/log-meal",
        headers={"X-CSRF-Token": csrf},
        json={
            "meal_type": "breakfast",
            "date": "2026-03-16",
            "confirmation_id": "conf-retry-002",
            "items": [
                {"food_id": idli["id"], "portion_grams": 100},
                {"food_name": "Bad Chutney", "calories": -25, "protein": 1, "carbs": 2, "fat": 1, "source_type": "gemini_scan"},
            ],
        },
    )
    assert bad_resp.status_code == 400
    assert "Item 2" in bad_resp.get_json()["error"]

    # Zero partial saves and confirmation_id not consumed by failed attempt
    with app.app_context():
        assert FoodLog.query.filter_by(user_id=user["id"]).count() == 0
        assert MealConfirmation.query.filter_by(user_id=user["id"]).count() == 0

    # Retrying with fixed second item and same confirmation_id succeeds atomically
    ok_resp = client.post(
        "/api/nutrition/log-meal",
        headers={"X-CSRF-Token": csrf},
        json={
            "meal_type": "breakfast",
            "date": "2026-03-16",
            "confirmation_id": "conf-retry-002",
            "items": [
                {"food_id": idli["id"], "portion_grams": 100},
                {"food_name": "Fixed Chutney", "calories": 60, "protein": 1, "carbs": 3, "fat": 4, "portion_grams": 30, "source_type": "gemini_scan"},
            ],
        },
    )
    assert ok_resp.status_code == 201
    with app.app_context():
        assert FoodLog.query.filter_by(user_id=user["id"]).count() == 2


def test_database_failure_rolls_back_every_item(monkeypatch, app, client):
    csrf, user = _register_and_login(client, "DB Fail User", "dbfail@example.com")
    idli = client.get("/api/foods/search?q=Idli").get_json()["foods"][0]
    rice = client.get("/api/foods/search?q=Plain Rice").get_json()["foods"][0]

    def fail_commit():
        raise SQLAlchemyError("Simulated disk/transaction failure")

    monkeypatch.setattr(db.session, "commit", fail_commit)

    resp = client.post(
        "/api/nutrition/log-meal",
        headers={"X-CSRF-Token": csrf},
        json={
            "meal_type": "dinner",
            "date": "2026-03-17",
            "confirmation_id": "conf-dbfail-003",
            "items": [
                {"food_id": idli["id"], "portion_grams": 150},
                {"food_id": rice["id"], "portion_grams": 200},
            ],
        },
    )
    assert resp.status_code == 500
    assert "rolled back" in resp.get_json()["error"].lower()

    monkeypatch.undo()
    with app.app_context():
        assert FoodLog.query.filter_by(user_id=user["id"]).count() == 0
        assert MealConfirmation.query.filter_by(user_id=user["id"]).count() == 0


def test_duplicate_confirmation_id_prevents_duplicate_logs(app, client):
    csrf, user = _register_and_login(client, "Idempotent User", "idemp@example.com")
    idli = client.get("/api/foods/search?q=Idli").get_json()["foods"][0]

    payload = {
        "meal_type": "breakfast",
        "date": "2026-03-18",
        "confirmation_id": "conf-double-click-004",
        "items": [
            {"food_id": idli["id"], "portion_grams": 120},
            {"food_name": "Filter Coffee", "calories": 70, "protein": 2, "carbs": 8, "fat": 3, "portion_grams": 150, "source_type": "gemini_scan"},
        ],
    }

    first = client.post("/api/nutrition/log-meal", headers={"X-CSRF-Token": csrf}, json=payload)
    assert first.status_code == 201
    assert first.get_json()["duplicate"] is False

    second = client.post("/api/nutrition/log-meal", headers={"X-CSRF-Token": csrf}, json=payload)
    assert second.status_code == 200
    second_body = second.get_json()
    assert second_body["duplicate"] is True
    assert len(second_body["logs"]) == 2

    with app.app_context():
        assert FoodLog.query.filter_by(user_id=user["id"]).count() == 2


def test_auth_csrf_and_cross_user_isolation_on_atomic_endpoint(app):
    client_a = app.test_client()
    client_b = app.test_client()

    # Unauthenticated -> 401
    anon_csrf = _get_csrf(client_a)
    assert (
        client_a.post(
            "/api/nutrition/log-meal",
            headers={"X-CSRF-Token": anon_csrf},
            json={"confirmation_id": "conf-unauth-001", "items": [{"food_name": "Apple", "calories": 52}]},
        ).status_code
        == 401
    )

    csrf_a, user_a = _register_and_login(client_a, "User A", "atomic_a@example.com")
    csrf_b, user_b = _register_and_login(client_b, "User B", "atomic_b@example.com")

    # Missing CSRF -> 403
    assert (
        client_a.post(
            "/api/nutrition/log-meal",
            json={"confirmation_id": "conf-nocsrf-001", "items": [{"food_name": "Apple", "calories": 52}]},
        ).status_code
        == 403
    )

    # User B creates a custom food
    cf_b = client_b.post(
        "/api/foods/custom",
        headers={"X-CSRF-Token": csrf_b},
        json={
            "name": "B Secret Smoothie",
            "category": "beverages",
            "calories_per_100g": 110,
            "protein_per_100g": 8,
            "carbs_per_100g": 15,
            "fat_per_100g": 2,
        },
    ).get_json()["food"]

    idli = client_a.get("/api/foods/search?q=Idli").get_json()["foods"][0]

    # Top-level user_id spoofing -> 403
    assert (
        client_a.post(
            "/api/nutrition/log-meal",
            headers={"X-CSRF-Token": csrf_a},
            json={
                "user_id": user_b["id"],
                "confirmation_id": "conf-spoof-001",
                "items": [{"food_id": idli["id"], "portion_grams": 100}],
            },
        ).status_code
        == 403
    )

    # Second item using User B's custom food -> 403 and ZERO items saved for User A
    cross_item = client_a.post(
        "/api/nutrition/log-meal",
        headers={"X-CSRF-Token": csrf_a},
        json={
            "confirmation_id": "conf-cross-001",
            "items": [
                {"food_id": idli["id"], "portion_grams": 100},
                {"food_id": cf_b["id"], "portion_grams": 200},
            ],
        },
    )
    assert cross_item.status_code == 403

    with app.app_context():
        assert FoodLog.query.filter_by(user_id=user_a["id"]).count() == 0
        assert FoodLog.query.filter_by(user_id=user_b["id"]).count() == 0


@pytest.mark.parametrize(
    "bad_conf_payload",
    [
        {},
        {"confirmation_id": None},
        {"confirmation_id": ""},
        {"confirmation_id": "        "},
        {"confirmation_id": "short"},
        {"confirmation_id": "x" * 65},
        {"confirmation_id": "has space 1234"},
        {"confirmation_id": 12345678},
        {"confirmation_id": True},
    ],
)
def test_missing_empty_or_invalid_confirmation_id_rejected(app, client, bad_conf_payload):
    csrf, user = _register_and_login(client, "Conf Validator", "confval@example.com")
    payload = {
        **bad_conf_payload,
        "items": [{"food_name": "Apple", "calories": 52, "protein": 0.3, "carbs": 13.8, "fat": 0.2}],
    }
    resp = client.post("/api/nutrition/log-meal", headers={"X-CSRF-Token": csrf}, json=payload)
    assert resp.status_code == 400
    assert "confirmation_id" in resp.get_json()["error"]
    with app.app_context():
        assert FoodLog.query.filter_by(user_id=user["id"]).count() == 0
        assert MealConfirmation.query.filter_by(user_id=user["id"]).count() == 0


def test_existing_single_item_log_still_works(client):
    csrf, _ = _register_and_login(client, "Single User", "single@example.com")
    resp = client.post(
        "/api/nutrition/log",
        headers={"X-CSRF-Token": csrf},
        json={"food_name": "Boiled Egg", "calories": 78, "protein": 6.3, "carbs": 0.6, "fat": 5.3, "meal_type": "breakfast"},
    )
    assert resp.status_code == 201
    assert resp.get_json()["log"]["calories"] == 78.0
