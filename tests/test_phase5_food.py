"""Phase 5 automated tests for food database, custom foods, portions, meal CRUD, and snapshots."""

from types import SimpleNamespace
import sqlite3
import pytest

from backend.app import create_app
from backend.database.models import Food, FoodLog, db
from backend.services.food_service import calculate_portion_nutrition, resolve_portion_grams


@pytest.fixture
def app(tmp_path):
    db_file = tmp_path / "phase5_test.db"
    return create_app(
        {
            "TESTING": True,
            "SECRET_KEY": "test-secret-key-phase5-32bytes-min",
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


def _register_and_login(client, full_name, email, password="StrongPass1", **profile_fields):
    csrf = _get_csrf(client)
    reg = client.post(
        "/api/auth/register",
        headers={"X-CSRF-Token": csrf},
        json={
            "full_name": full_name,
            "email": email,
            "password": password,
            "confirm_password": password,
            **profile_fields,
        },
    )
    assert reg.status_code == 201, reg.get_json()
    login = client.post(
        "/api/auth/login",
        headers={"X-CSRF-Token": csrf},
        json={"email": email, "password": password},
    )
    assert login.status_code == 200
    return login.get_json()["csrf_token"], login.get_json()["user"]


# ---------------- FOOD DATABASE & SEARCH ----------------


def test_food_search_case_insensitive_partial_category_detail_and_empty(client):
    _register_and_login(client, "Alice", "alice_p5@example.com")

    # Case-insensitive & partial search
    r1 = client.get("/api/foods/search?q=IDLI")
    assert r1.status_code == 200
    assert any(f["name"] == "Idli" for f in r1.get_json()["foods"])

    r2 = client.get("/api/foods/search?q=dos")
    assert r2.status_code == 200
    assert any("Dosa" in f["name"] for f in r2.get_json()["foods"])

    # Category filter
    r3 = client.get("/api/foods/search?category=indian_breakfast")
    assert r3.status_code == 200
    foods_ib = r3.get_json()["foods"]
    assert len(foods_ib) >= 2
    assert all(f["category"] == "indian_breakfast" for f in foods_ib)

    # Invalid category rejected
    assert client.get("/api/foods/search?category=nonexistent_cat").status_code == 400

    # Detail retrieval & 404
    food_id = foods_ib[0]["id"]
    detail = client.get(f"/api/foods/{food_id}")
    assert detail.status_code == 200
    assert detail.get_json()["food"]["id"] == food_id
    assert client.get("/api/foods/999999").status_code == 404

    # Empty search results
    empty = client.get("/api/foods/search?q=zzznonexistentfood999")
    assert empty.status_code == 200
    assert empty.get_json()["foods"] == []
    assert empty.get_json()["total"] == 0


def test_seed_dataset_includes_required_indian_and_staple_foods(app):
    with app.app_context():
        names = [f.name.lower() for f in Food.query.filter(Food.is_custom.is_(False)).all()]
        for expected in [
            "idli",
            "dosa",
            "plain rice",
            "chapati",
            "sambar",
            "curd",
            "dal",
            "boiled egg",
            "banana",
            "apple",
            "milk",
            "paneer",
        ]:
            assert any(expected in n for n in names), f"Missing seeded food matching '{expected}'"


# ---------------- CUSTOM FOODS & OWNERSHIP ----------------


def test_custom_foods_creation_validation_and_cross_user_isolation(app):
    client_a = app.test_client()
    client_b = app.test_client()

    csrf_a, user_a = _register_and_login(client_a, "User A", "a_custom@example.com")
    csrf_b, _ = _register_and_login(client_b, "User B", "b_custom@example.com")

    # Invalid nutrition rejected
    assert (
        client_a.post(
            "/api/foods/custom",
            headers={"X-CSRF-Token": csrf_a},
            json={
                "name": "Bad Food",
                "category": "snacks",
                "calories_per_100g": -10,
                "protein_per_100g": 5,
                "carbs_per_100g": 10,
                "fat_per_100g": 2,
            },
        ).status_code
        == 400
    )
    assert (
        client_a.post(
            "/api/foods/custom",
            headers={"X-CSRF-Token": csrf_a},
            json={
                "name": "Impossible Macros",
                "category": "snacks",
                "calories_per_100g": 500,
                "protein_per_100g": 60,
                "carbs_per_100g": 60,
                "fat_per_100g": 10,
            },
        ).status_code
        == 400
    )

    # Create valid custom food for User A
    create_resp = client_a.post(
        "/api/foods/custom",
        headers={"X-CSRF-Token": csrf_a},
        json={
            "name": "A Protein Oats Mix",
            "category": "snacks",
            "calories_per_100g": 380,
            "protein_per_100g": 25,
            "carbs_per_100g": 50,
            "fat_per_100g": 8,
            "fiber_per_100g": 7,
        },
    )
    assert create_resp.status_code == 201
    custom_food = create_resp.get_json()["food"]
    assert custom_food["is_custom"] is True
    assert custom_food["data_quality"] == "user_provided"
    assert custom_food["created_by_user_id"] == user_a["id"]
    cf_id = custom_food["id"]

    # Visible to A, hidden from B
    assert any(f["id"] == cf_id for f in client_a.get("/api/foods/search?q=Oats").get_json()["foods"])
    assert not any(f["id"] == cf_id for f in client_b.get("/api/foods/search?q=Oats").get_json()["foods"])

    # Cross-user detail/edit/delete rejected
    assert client_b.get(f"/api/foods/{cf_id}").status_code == 403
    assert (
        client_b.put(
            f"/api/foods/custom/{cf_id}",
            headers={"X-CSRF-Token": csrf_b},
            json={
                "name": "Hacked",
                "category": "snacks",
                "calories_per_100g": 100,
                "protein_per_100g": 1,
                "carbs_per_100g": 1,
                "fat_per_100g": 1,
            },
        ).status_code
        == 403
    )
    assert client_b.delete(f"/api/foods/custom/{cf_id}", headers={"X-CSRF-Token": csrf_b}).status_code == 403

    # Global food modification rejected
    global_food = client_a.get("/api/foods/search?q=Idli").get_json()["foods"][0]
    assert client_a.delete(f"/api/foods/custom/{global_food['id']}", headers={"X-CSRF-Token": csrf_a}).status_code == 403


# ---------------- PORTION CALCULATION ----------------


def test_portion_calculation_reference_decimal_and_invalid_quantities():
    ref_food = SimpleNamespace(
        calories_per_100g=150.0,
        protein_per_100g=5.0,
        carbs_per_100g=30.0,
        fat_per_100g=1.0,
        fiber_per_100g=4.0,
        sugar_per_100g=2.0,
        get_serving_conversions=lambda: {"1 cup (200g)": 200.0},
    )

    res = calculate_portion_nutrition(ref_food, 200.0)
    assert res["calories"] == 300.0
    assert res["protein"] == 10.0
    assert res["carbs"] == 60.0
    assert res["fat"] == 2.0
    assert res["fiber"] == 8.0
    assert res["sugar"] == 4.0

    # Decimal quantity
    dec = calculate_portion_nutrition(ref_food, 125.5)
    assert dec["calories"] == 188.25
    assert dec["protein"] == 6.28

    # Verified conversion vs unverified unit
    assert resolve_portion_grams(ref_food, 1.5, "1 cup (200g)") == 300.0
    with pytest.raises(ValueError):
        resolve_portion_grams(ref_food, 2, "piece")

    # Invalid quantities rejected
    for bad_qty in [0, -10, 5000.1, True, None, "abc"]:
        with pytest.raises(ValueError):
            calculate_portion_nutrition(ref_food, bad_qty)


# ---------------- MEAL LOGGING, EDIT, DELETE, SNAPSHOTS, SUMMARY ----------------


def test_meal_logging_all_categories_multiple_foods_and_historical_dates(client):
    csrf, user = _register_and_login(
        client,
        "Meal User",
        "meals@example.com",
        age=25,
        height=175,
        weight=70,
        bmr_sex="male",
        activity_level="moderately_active",
        fitness_goal="maintain_weight",
    )

    idli = client.get("/api/foods/search?q=Idli").get_json()["foods"][0]
    rice = client.get("/api/foods/search?q=Plain Rice").get_json()["foods"][0]
    egg = client.get("/api/foods/search?q=Boiled Egg").get_json()["foods"][0]
    apple = client.get("/api/foods/search?q=Apple").get_json()["foods"][0]

    # Breakfast (two foods), Lunch, Dinner, Snacks on 2026-03-10
    for payload in [
        {"food_id": idli["id"], "portion_grams": 150, "meal_type": "breakfast", "date": "2026-03-10"},
        {"food_id": egg["id"], "quantity": 2, "unit": "1 large boiled egg (50g)", "meal_type": "breakfast", "date": "2026-03-10"},
        {"food_id": rice["id"], "portion_grams": 200, "meal_type": "lunch", "date": "2026-03-10"},
        {"food_id": apple["id"], "portion_grams": 150, "meal_type": "dinner", "date": "2026-03-10"},
        {"food_name": "Roasted Nuts", "calories": 180, "protein": 6, "carbs": 5, "fat": 15, "meal_type": "snacks", "date": "2026-03-10"},
    ]:
        r = client.post("/api/nutrition/log", headers={"X-CSRF-Token": csrf}, json=payload)
        assert r.status_code == 201, r.get_json()
        assert r.get_json()["log"]["user_id"] == user["id"]

    # Historical date entry on 2026-03-01
    hist_resp = client.post(
        "/api/nutrition/log",
        headers={"X-CSRF-Token": csrf},
        json={"food_id": apple["id"], "portion_grams": 100, "meal_type": "snacks", "date": "2026-03-01"},
    )
    assert hist_resp.status_code == 201

    # Check date + meal filtering
    logs_mar10 = client.get("/api/nutrition/logs?date=2026-03-10").get_json()
    assert logs_mar10["total"] == 5
    breakfast_only = client.get("/api/nutrition/logs?date=2026-03-10&meal_type=breakfast").get_json()
    assert breakfast_only["total"] == 2

    # Daily summary for 2026-03-10 integrates personalized targets and meal totals
    summary = client.get("/api/nutrition/daily-summary?date=2026-03-10").get_json()
    # Idli 150g (195) + 2 eggs 100g (155) + Rice 200g (260) + Apple 150g (78) + Nuts (180) = 868
    assert summary["consumed"]["calories"] == pytest.approx(868.0)
    assert summary["meal_totals"]["breakfast"]["calories"] == pytest.approx(350.0)
    assert summary["meal_totals"]["lunch"]["calories"] == pytest.approx(260.0)
    assert summary["meal_totals"]["dinner"]["calories"] == pytest.approx(78.0)
    assert summary["meal_totals"]["snacks"]["calories"] == pytest.approx(180.0)
    assert summary["target"]["calories"] == pytest.approx(2594.31)
    assert summary["remaining"]["calories"] == pytest.approx(2594.31 - 868.0)


def test_edit_delete_and_cross_user_log_protection(app):
    client_a = app.test_client()
    client_b = app.test_client()

    csrf_a, _ = _register_and_login(client_a, "User A", "edit_a@example.com")
    csrf_b, _ = _register_and_login(client_b, "User B", "edit_b@example.com")

    rice = client_a.get("/api/foods/search?q=Plain Rice").get_json()["foods"][0]
    add_resp = client_a.post(
        "/api/nutrition/log",
        headers={"X-CSRF-Token": csrf_a},
        json={"food_id": rice["id"], "portion_grams": 100, "meal_type": "lunch", "date": "2026-03-11"},
    )
    assert add_resp.status_code == 201
    log_id = add_resp.get_json()["log"]["id"]
    assert add_resp.get_json()["log"]["calories"] == pytest.approx(130.0)

    # Cross-user edit & delete rejected
    assert (
        client_b.put(
            f"/api/nutrition/log/{log_id}",
            headers={"X-CSRF-Token": csrf_b},
            json={"portion_grams": 200},
        ).status_code
        == 403
    )
    assert client_b.delete(f"/api/nutrition/log/{log_id}", headers={"X-CSRF-Token": csrf_b}).status_code == 403

    # Edit portion & meal_type -> recalculates snapshot cleanly
    upd_resp = client_a.put(
        f"/api/nutrition/log/{log_id}",
        headers={"X-CSRF-Token": csrf_a},
        json={"portion_grams": 250, "meal_type": "dinner"},
    )
    assert upd_resp.status_code == 200
    upd_log = upd_resp.get_json()["log"]
    assert upd_log["calories"] == pytest.approx(325.0)
    assert upd_log["protein"] == pytest.approx(6.75)
    assert upd_log["meal_type"] == "dinner"

    # Delete own entry
    assert client_a.delete(f"/api/nutrition/log/{log_id}", headers={"X-CSRF-Token": csrf_a}).status_code == 200
    assert client_a.get("/api/nutrition/logs?date=2026-03-11").get_json()["total"] == 0


def test_historical_snapshot_preserved_when_custom_food_edited_or_deleted(client):
    csrf, _ = _register_and_login(client, "Snap User", "snap@example.com")

    cf = client.post(
        "/api/foods/custom",
        headers={"X-CSRF-Token": csrf},
        json={
            "name": "Custom Shake",
            "category": "beverages",
            "calories_per_100g": 100,
            "protein_per_100g": 10,
            "carbs_per_100g": 10,
            "fat_per_100g": 2,
        },
    ).get_json()["food"]

    log_resp = client.post(
        "/api/nutrition/log",
        headers={"X-CSRF-Token": csrf},
        json={"food_id": cf["id"], "portion_grams": 200, "meal_type": "breakfast", "date": "2026-03-08"},
    )
    assert log_resp.status_code == 201
    log_id = log_resp.get_json()["log"]["id"]
    assert log_resp.get_json()["log"]["calories"] == 200.0

    # Edit custom food nutrition to 400 kcal/100g
    upd_cf = client.put(
        f"/api/foods/custom/{cf['id']}",
        headers={"X-CSRF-Token": csrf},
        json={
            "name": "Custom Shake v2",
            "category": "beverages",
            "calories_per_100g": 400,
            "protein_per_100g": 40,
            "carbs_per_100g": 40,
            "fat_per_100g": 8,
        },
    )
    assert upd_cf.status_code == 200

    # Historical log snapshot remains unchanged!
    hist_logs = client.get("/api/nutrition/logs?date=2026-03-08").get_json()["logs"]
    assert len(hist_logs) == 1
    assert hist_logs[0]["id"] == log_id
    assert hist_logs[0]["food_name"] == "Custom Shake"
    assert hist_logs[0]["calories"] == 200.0

    # Delete custom food -> historical log still preserved with detached food_id
    assert client.delete(f"/api/foods/custom/{cf['id']}", headers={"X-CSRF-Token": csrf}).status_code == 200
    hist_after_del = client.get("/api/nutrition/logs?date=2026-03-08").get_json()["logs"]
    assert len(hist_after_del) == 1
    assert hist_after_del[0]["food_id"] is None
    assert hist_after_del[0]["calories"] == 200.0


def test_legacy_records_without_portion_or_meal_type_preserved(tmp_path):
    legacy_db = tmp_path / "legacy_food_logs.db"
    conn = sqlite3.connect(legacy_db)
    conn.executescript(
        """
        CREATE TABLE user (
            id INTEGER PRIMARY KEY,
            name VARCHAR(100) NOT NULL,
            email VARCHAR(100) NOT NULL UNIQUE,
            password VARCHAR(200) NOT NULL,
            age INTEGER,
            gender VARCHAR(20),
            height FLOAT,
            weight FLOAT,
            activity_level VARCHAR(50),
            fitness_goal VARCHAR(50),
            created_at DATETIME
        );
        CREATE TABLE food_log (
            id INTEGER PRIMARY KEY,
            user_id INTEGER NOT NULL,
            food_name VARCHAR(100) NOT NULL,
            calories FLOAT NOT NULL,
            protein FLOAT,
            carbs FLOAT,
            fat FLOAT,
            date DATE,
            FOREIGN KEY(user_id) REFERENCES user (id)
        );
        INSERT INTO user (id, name, email, password) VALUES (1, 'Legacy', 'legacy_log@example.com', 'LegacyPass1');
        INSERT INTO food_log (id, user_id, food_name, calories, protein, carbs, fat, date)
        VALUES (1, 1, 'Masala Dosa', 168.0, 3.9, 26.2, 5.2, '2026-03-05');
        """
    )
    conn.close()

    app = create_app({"TESTING": True, "SQLALCHEMY_DATABASE_URI": f"sqlite:///{legacy_db.as_posix()}"})
    c = app.test_client()
    csrf = _get_csrf(c)
    assert c.post(
        "/api/auth/login",
        headers={"X-CSRF-Token": csrf},
        json={"email": "legacy_log@example.com", "password": "LegacyPass1"},
    ).status_code == 200

    summary = c.get("/api/nutrition/daily-summary?date=2026-03-05").get_json()
    assert summary["consumed"]["calories"] == 168.0
    uncat = summary["meals"]["uncategorized"]
    assert len(uncat) == 1
    assert uncat[0]["food_name"] == "Masala Dosa"
    assert uncat[0]["portion_grams"] is None
    assert uncat[0]["meal_type"] is None


def test_unauthenticated_and_csrf_guards_on_phase5_routes(client):
    assert client.get("/api/foods/search?q=idli").status_code == 401
    assert client.get("/api/foods/1").status_code == 401
    assert client.get("/api/nutrition/logs").status_code == 401

    _register_and_login(client, "CSRF User", "csrf5@example.com")
    # Missing CSRF token rejected
    assert (
        client.post(
            "/api/foods/custom",
            json={"name": "NoCSRF", "category": "snacks", "calories_per_100g": 100, "protein_per_100g": 1, "carbs_per_100g": 1, "fat_per_100g": 1},
        ).status_code
        == 403
    )
    assert client.put("/api/nutrition/log/1", json={"portion_grams": 100}).status_code == 403
    assert client.delete("/api/nutrition/log/1").status_code == 403
