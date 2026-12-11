"""Phase 7 Stage 4 integration tests for /api/recommendation/* routes, security, rate limiting, and legacy compatibility."""

from datetime import date, datetime, timedelta, timezone
import pytest

from backend.app import create_app
from backend.database.models import Food, FoodLog, db
from backend.utils.gemini_client import GeminiConfigError


@pytest.fixture
def app(tmp_path):
    db_file = tmp_path / "phase7_stage4_test.db"
    return create_app(
        {
            "TESTING": True,
            "SECRET_KEY": "test-secret-key-phase7-stage4-32b",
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


def _register_login_and_profile(
    client,
    full_name: str,
    email: str,
    password: str = "StrongPass123",
    age: int | None = 28,
    bmr_sex: str | None = "male",
    height: float | None = 175.0,
    weight: float | None = 72.0,
    activity_level: str | None = "moderately_active",
    fitness_goal: str | None = "maintain_weight",
):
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
    auth_csrf = login.get_json()["csrf_token"]
    user_dict = login.get_json()["user"]

    profile_payload = {
        k: v
        for k, v in {
            "age": age,
            "bmr_sex": bmr_sex,
            "height": height,
            "weight": weight,
            "activity_level": activity_level,
            "fitness_goal": fitness_goal,
        }.items()
        if v is not None
    }
    if profile_payload:
        prof = client.put(
            "/api/auth/profile",
            headers={"X-CSRF-Token": auth_csrf},
            json=profile_payload,
        )
        assert prof.status_code == 200
        user_dict = prof.get_json()["user"]

    return auth_csrf, user_dict


# ==============================================================================
# 1. Authentication & Cross-User Isolation
# ==============================================================================

def test_authentication_and_cross_user_isolation(app, client):
    anon_csrf = _get_csrf(client)
    assert client.get("/api/recommendation/analysis").status_code == 401
    assert client.get("/api/recommendation/foods").status_code == 401
    assert client.get("/api/recommendation/weekly-insights").status_code == 401
    assert (
        client.post(
            "/api/recommendation/assistant",
            headers={"X-CSRF-Token": anon_csrf},
            json={"question": "Why is my protein low?"},
        ).status_code
        == 401
    )

    client_a = app.test_client()
    client_b = app.test_client()
    csrf_a, user_a = _register_login_and_profile(client_a, "User A", "s4_a@example.com", weight=70.0)
    csrf_b, user_b = _register_login_and_profile(client_b, "User B", "s4_b@example.com", weight=110.0)

    # Create User B custom food & food log
    custom_b = client_b.post(
        "/api/foods/custom",
        headers={"X-CSRF-Token": csrf_b},
        json={
            "name": "User B Secret Protein Shake",
            "category": "beverages",
            "calories_per_100g": 120,
            "protein_per_100g": 28,
            "carbs_per_100g": 2,
            "fat_per_100g": 0.5,
        },
    )
    assert custom_b.status_code == 201

    today_iso = datetime.now(timezone.utc).date().isoformat()
    log_b = client_b.post(
        "/api/nutrition/log",
        headers={"X-CSRF-Token": csrf_b},
        json={
            "food_name": "User B Massive Burger",
            "calories": 950,
            "protein": 45,
            "carbs": 70,
            "fat": 50,
            "portion_grams": 300,
            "meal_type": "lunch",
            "date": today_iso,
        },
    )
    assert log_b.status_code == 201

    # Passing ?user_id=<user_b> on GET routes never returns User B's targets or logs
    ana_a = client_a.get(f"/api/recommendation/analysis?user_id={user_b['id']}")
    assert ana_a.status_code == 200
    assert ana_a.get_json()["nutrients"]["calories"]["consumed"] == 0.0

    foods_a = client_a.get(f"/api/recommendation/foods?limit=10&user_id={user_b['id']}")
    assert foods_a.status_code == 200
    names_a = [r["food_name"] for r in foods_a.get_json()["recommendations"]]
    assert "User B Secret Protein Shake" not in names_a

    wk_a = client_a.get(f"/api/recommendation/weekly-insights?user_id={user_b['id']}")
    assert wk_a.status_code == 200
    assert wk_a.get_json()["days_with_records_count"] == 0

    # Supplying user_id in POST /assistant body is rejected
    spoof_resp = client_a.post(
        "/api/recommendation/assistant",
        headers={"X-CSRF-Token": csrf_a},
        json={"question": "How am I doing?", "user_id": user_b["id"]},
    )
    assert spoof_resp.status_code == 400


# ==============================================================================
# 2. Analysis Endpoint Tests
# ==============================================================================

def test_analysis_endpoint_dates_empty_incomplete_and_under_18(app, client):
    csrf, user = _register_login_and_profile(client, "Analysis Tester", "s4_ana@example.com")

    # Missing date defaults to UTC today; empty history works cleanly
    today_iso = datetime.now(timezone.utc).date().isoformat()
    r_today = client.get("/api/recommendation/analysis")
    assert r_today.status_code == 200
    data_today = r_today.get_json()
    assert data_today["date"] == today_iso
    assert data_today["logging_status"] == "unlogged"
    assert data_today["nutrients"]["calories"]["status"] == "empty"

    # Valid explicit date with logged food
    past_date = "2026-11-20"
    rice = client.get("/api/foods/search?q=Plain Rice").get_json()["foods"][0]
    client.post(
        "/api/nutrition/log",
        headers={"X-CSRF-Token": csrf},
        json={"food_id": rice["id"], "quantity": 200, "unit": "g", "meal_type": "lunch", "date": past_date},
    )
    r_past = client.get(f"/api/recommendation/analysis?date={past_date}")
    assert r_past.status_code == 200
    assert r_past.get_json()["date"] == past_date
    assert r_past.get_json()["nutrients"]["calories"]["consumed"] == 260.0

    # Invalid date formats -> 400
    assert client.get("/api/recommendation/analysis?date=not-a-date").status_code == 400
    assert client.get("/api/recommendation/analysis?date=").status_code == 400

    # Incomplete profile
    client_inc = app.test_client()
    _register_login_and_profile(
        client_inc, "Incomplete", "s4_inc@example.com",
        age=None, bmr_sex=None, height=None, weight=None, activity_level=None, fitness_goal=None,
    )
    r_inc = client_inc.get("/api/recommendation/analysis")
    assert r_inc.status_code == 200
    assert r_inc.get_json()["target_status"] == "incomplete_profile"
    assert r_inc.get_json()["nutrients"]["calories"]["target"] is None

    # Under-18 profile
    client_u18 = app.test_client()
    _register_login_and_profile(client_u18, "Youth", "s4_youth@example.com", age=15)
    r_u18 = client_u18.get("/api/recommendation/analysis")
    assert r_u18.status_code == 200
    assert r_u18.get_json()["target_status"] == "under_18_guidance_required"
    assert r_u18.get_json()["is_adult"] is False


# ==============================================================================
# 3. Food Recommendations Endpoint Tests
# ==============================================================================

def test_foods_recommendation_endpoint_filtering_validation_and_safety(app, client):
    csrf, user = _register_login_and_profile(client, "Food Rec User", "s4_foodrec@example.com")

    # Valid recommendations with meal_type & limit
    resp = client.get("/api/recommendation/foods?meal_type=lunch&limit=3")
    assert resp.status_code == 200
    payload = resp.get_json()
    assert payload["status"] == "ok"
    assert payload["meal_type"] == "lunch"
    assert payload["auto_logged"] is False
    assert len(payload["recommendations"]) == 3
    for item in payload["recommendations"]:
        assert item["suggested_portion_grams"] > 0
        assert item["calories"] >= 0

    # Validation errors -> 400
    assert client.get("/api/recommendation/foods?limit=0").status_code == 400
    assert client.get("/api/recommendation/foods?limit=11").status_code == 400
    assert client.get("/api/recommendation/foods?limit=abc").status_code == 400
    assert client.get("/api/recommendation/foods?meal_type=brunch").status_code == 400
    assert client.get("/api/recommendation/foods?date=2026-99-99").status_code == 400

    # Empty catalogue yields explicit safe empty response without fabricated values
    with app.app_context():
        Food.query.delete()
        db.session.commit()
    empty_resp = client.get("/api/recommendation/foods")
    assert empty_resp.status_code == 200
    assert empty_resp.get_json()["status"] == "empty_catalogue"
    assert empty_resp.get_json()["recommendations"] == []


# ==============================================================================
# 4. Weekly Insights Endpoint Tests
# ==============================================================================

def test_weekly_insights_endpoint_periods_validation_and_completeness(app, client):
    csrf, user = _register_login_and_profile(client, "Weekly User", "s4_wk@example.com")

    end_day = date(2026, 12, 11)
    # 1 partial day inside window
    client.post(
        "/api/nutrition/log",
        headers={"X-CSRF-Token": csrf},
        json={
            "food_name": "Single Snack",
            "calories": 250,
            "protein": 8,
            "carbs": 35,
            "fat": 7,
            "portion_grams": 100,
            "meal_type": "snacks",
            "date": end_day.isoformat(),
        },
    )

    # Default period (7 days)
    r_default = client.get(f"/api/recommendation/weekly-insights?end_date={end_day.isoformat()}")
    assert r_default.status_code == 200
    d_def = r_default.get_json()
    assert d_def["days_requested"] == 7
    assert d_def["partially_logged_days_count"] == 1
    assert d_def["logged_days_count"] == 0
    assert d_def["unlogged_days_count"] == 6
    assert not any("complete day" in note.lower() for note in d_def["data_quality_notes"])

    # Custom & max periods
    assert client.get("/api/recommendation/weekly-insights?days=14").status_code == 200
    assert client.get("/api/recommendation/weekly-insights?days=31").status_code == 200

    # Over-max & invalid period / date -> 400
    assert client.get("/api/recommendation/weekly-insights?days=32").status_code == 400
    assert client.get("/api/recommendation/weekly-insights?days=0").status_code == 400
    assert client.get("/api/recommendation/weekly-insights?days=seven").status_code == 400
    assert client.get("/api/recommendation/weekly-insights?end_date=bad").status_code == 400


# ==============================================================================
# 5. Assistant Endpoint, Validation, Fallback, CSRF & Rate Limit Tests
# ==============================================================================

def test_assistant_endpoint_validation_fallback_and_rate_limiting(monkeypatch, app, client):
    csrf_a, user_a = _register_login_and_profile(client, "Asst User A", "s4_asst_a@example.com")

    # CSRF protection required on POST /assistant
    assert (
        client.post("/api/recommendation/assistant", json={"question": "Hello?"}).status_code
        == 403
    )

    # Validation errors -> 400 (do NOT consume rate-limit slots or mutate DB)
    for bad_body in (
        "not json",
        {},
        {"question": ""},
        {"question": "   "},
        {"question": 12345},
        {"question": "q" * 301},
        {"question": "Valid question?", "date": "2026-13-40"},
        {"question": "Valid question?", "meal_type": "midnight_feast"},
        {"question": "Valid question?", "meal_type": ""},
    ):
        resp = (
            client.post(
                "/api/recommendation/assistant",
                headers={"X-CSRF-Token": csrf_a},
                data=bad_body,
                content_type="application/json",
            )
            if isinstance(bad_body, str)
            else client.post(
                "/api/recommendation/assistant",
                headers={"X-CSRF-Token": csrf_a},
                json=bad_body,
            )
        )
        assert resp.status_code == 400

    with app.app_context():
        logs_before = FoodLog.query.count()
        foods_before = Food.query.count()

    # 1. Grounded Gemini success (mocked)
    monkeypatch.setattr(
        "backend.services.assistant_service.GeminiClient.generate_nutrition_explanation",
        lambda self, structured_context, user_question: {
            "answer": "You have 0 kcal logged today against your personalized target.",
            "referenced_food_ids": [structured_context["recommended_catalogue_items"][0]["food_id"]],
            "key_points": ["Daily calorie budget is open."],
            "limitations": ["No meals logged yet."],
        },
    )
    ok_resp = client.post(
        "/api/recommendation/assistant",
        headers={"X-CSRF-Token": csrf_a},
        json={"question": "Explain my nutrition today.", "meal_type": "lunch"},
    )
    assert ok_resp.status_code == 200
    ok_json = ok_resp.get_json()
    assert ok_json["mode"] == "gemini_ai"
    assert ok_json["auto_logged"] is False
    assert len(ok_json["referenced_foods"]) == 1

    # 2. Deterministic fallback when Gemini raises config/service errors
    monkeypatch.setattr(
        "backend.services.assistant_service.GeminiClient.generate_nutrition_explanation",
        lambda self, structured_context, user_question: (_ for _ in ()).throw(GeminiConfigError("No key configured")),
    )
    fb_resp = client.post(
        "/api/recommendation/assistant",
        headers={"X-CSRF-Token": csrf_a},
        json={"question": "What should I eat?"},
    )
    assert fb_resp.status_code == 200
    fb_json = fb_resp.get_json()
    assert fb_json["mode"] == "deterministic_fallback"
    assert fb_json["fallback_reason"] is not None
    assert "No key configured" not in fb_json["answer"]

    # 3. Rate limit hits HTTP 429 on 11th request (2 valid already used above -> 8 more allowed, 11th -> 429)
    for _ in range(8):
        r = client.post(
            "/api/recommendation/assistant",
            headers={"X-CSRF-Token": csrf_a},
            json={"question": "Status check"},
        )
        assert r.status_code == 200

    limited = client.post(
        "/api/recommendation/assistant",
        headers={"X-CSRF-Token": csrf_a},
        json={"question": "One too many"},
    )
    assert limited.status_code == 429
    assert "Retry-After" in limited.headers
    assert int(limited.headers["Retry-After"]) >= 1
    assert "error" in limited.get_json()

    # 4. Different user retains independent rate limit bucket
    client_b = app.test_client()
    csrf_b, _ = _register_login_and_profile(client_b, "Asst User B", "s4_asst_b@example.com")
    resp_b = client_b.post(
        "/api/recommendation/assistant",
        headers={"X-CSRF-Token": csrf_b},
        json={"question": "Status check for user B"},
    )
    assert resp_b.status_code == 200

    with app.app_context():
        assert FoodLog.query.count() == logs_before
        assert Food.query.count() == foods_before


# ==============================================================================
# 6. Legacy /get-advice Compatibility
# ==============================================================================

def test_legacy_get_advice_compatibility_and_date_support(app, client):
    csrf_a, user_a = _register_login_and_profile(client, "Legacy A", "s4_leg_a@example.com")
    client_b = app.test_client()
    _, user_b = _register_login_and_profile(client_b, "Legacy B", "s4_leg_b@example.com")

    # Preserve exact legacy keys
    resp = client.get("/api/recommendation/get-advice")
    assert resp.status_code == 200
    payload = resp.get_json()
    for required_key in ("recommendations", "dynamic_target", "status", "missing_fields"):
        assert required_key in payload
    assert payload["status"] == "personalized"
    assert isinstance(payload["recommendations"], list)
    assert payload["dynamic_target"] is not None

    # Optional ?date= works and invalid ?date= returns 400
    past = "2026-10-05"
    resp_past = client.get(f"/api/recommendation/get-advice?date={past}")
    assert resp_past.status_code == 200
    assert resp_past.get_json()["date"] == past
    assert client.get("/api/recommendation/get-advice?date=invalid").status_code == 400

    # Ownership check on legacy /get-advice/<int:user_id>
    assert client.get(f"/api/recommendation/get-advice/{user_a['id']}").status_code == 200
    assert client.get(f"/api/recommendation/get-advice/{user_b['id']}").status_code == 403
