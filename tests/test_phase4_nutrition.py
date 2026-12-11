"""Phase 4 automated unit and integration tests for personalized nutrition calculation engine."""

from types import SimpleNamespace
import pytest

from backend.app import create_app
from backend.services.nutrition_calculator import (
    ACTIVITY_MULTIPLIERS,
    calculate_bmi,
    calculate_bmr_raw,
    calculate_calorie_target,
    calculate_macros,
    calculate_tdee_raw,
    calculate_user_nutrition,
    normalize_activity_level,
    validate_macro_allocation,
)


@pytest.fixture
def app(tmp_path):
    db_file = tmp_path / "phase4_test.db"
    return create_app(
        {
            "TESTING": True,
            "SECRET_KEY": "test-secret-key-phase4-32bytes-min",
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


# ---------------- BMR UNIT TESTS ----------------


def test_bmr_valid_male_and_female_reference_calculations():
    # Male: (10 * 70) + (6.25 * 175) - (5 * 25) + 5 = 700 + 1093.75 - 125 + 5 = 1673.75
    assert calculate_bmr_raw(70, 175, 25, "male") == pytest.approx(1673.75)
    # Female: (10 * 60) + (6.25 * 165) - (5 * 30) - 161 = 600 + 1031.25 - 150 - 161 = 1320.25
    assert calculate_bmr_raw(60, 165, 30, "female") == pytest.approx(1320.25)


@pytest.mark.parametrize("bad_age", [0, -5, 12, 121, 25.5, True, None, "abc"])
def test_bmr_invalid_age_rejected(bad_age):
    with pytest.raises(ValueError):
        calculate_bmr_raw(70, 175, bad_age, "male")


@pytest.mark.parametrize("bad_height", [0, -10, 49.9, 280.1, False, None, "tall"])
def test_bmr_invalid_height_rejected(bad_height):
    with pytest.raises(ValueError):
        calculate_bmr_raw(70, bad_height, 25, "male")


@pytest.mark.parametrize("bad_weight", [0, -1, 19.9, 500.1, True, None, "heavy"])
def test_bmr_invalid_weight_rejected(bad_weight):
    with pytest.raises(ValueError):
        calculate_bmr_raw(bad_weight, 175, 25, "female")


@pytest.mark.parametrize("bad_sex", [None, "", "other", "nonbinary", "unknown"])
def test_bmr_missing_or_invalid_calculation_sex_rejected(bad_sex):
    with pytest.raises(ValueError):
        calculate_bmr_raw(70, 175, 25, bad_sex)


def test_bmr_sex_never_inferred_from_name_or_gender_identity():
    # User has name="John" and gender="male" but did not set bmr_sex
    user = SimpleNamespace(
        name="John",
        age=28,
        height=180.0,
        weight=75.0,
        gender="male",
        bmr_sex=None,
        activity_level="moderately_active",
        fitness_goal="maintain_weight",
    )
    res = calculate_user_nutrition(user)
    assert res["calculation_status"] == "incomplete_profile"
    assert "bmr_sex" in res["missing_fields"]
    assert res["bmr"] is None
    assert res["daily_calorie_target"] is None
    # BMI does not require bmr_sex and still computes cleanly
    assert res["bmi"] == 23.15


# ---------------- TDEE UNIT TESTS ----------------


@pytest.mark.parametrize(
    "level,expected_multiplier",
    [
        ("sedentary", 1.20),
        ("lightly_active", 1.375),
        ("moderately_active", 1.55),
        ("very_active", 1.725),
        ("extra_active", 1.90),
    ],
)
def test_tdee_all_activity_multipliers(level, expected_multiplier):
    bmr = 1600.0
    tdee, canonical, mult = calculate_tdee_raw(bmr, level)
    assert canonical == level
    assert mult == expected_multiplier
    assert tdee == pytest.approx(bmr * expected_multiplier)


def test_tdee_legacy_activity_normalization():
    assert normalize_activity_level("moderate") == "moderately_active"
    tdee, canonical, mult = calculate_tdee_raw(1500.0, "moderate")
    assert canonical == "moderately_active"
    assert mult == 1.55
    assert tdee == pytest.approx(1500.0 * 1.55)
    assert ACTIVITY_MULTIPLIERS[canonical] == 1.55


@pytest.mark.parametrize("bad_level", ["", None, "super_athlete", "inactive"])
def test_tdee_invalid_activity_level_rejected(bad_level):
    with pytest.raises(ValueError):
        calculate_tdee_raw(1600.0, bad_level)


# ---------------- CALORIE GOALS UNIT TESTS ----------------


def test_calorie_goals_loss_maintain_gain_and_configurable_adjustments():
    tdee = 2400.0

    loss = calculate_calorie_target(tdee, "lose_weight")
    assert loss["goal_adjustment_pct"] == -0.125
    assert loss["daily_calorie_target"] == 2100.0
    assert loss["requires_professional_review"] is False

    maint = calculate_calorie_target(tdee, "maintain_weight")
    assert maint["goal_adjustment_pct"] == 0.0
    assert maint["daily_calorie_target"] == 2400.0

    gain = calculate_calorie_target(tdee, "gain_weight")
    assert gain["goal_adjustment_pct"] == 0.075
    assert gain["daily_calorie_target"] == 2580.0

    # Configurable conservative adjustments
    custom_loss = calculate_calorie_target(
        tdee,
        "lose_weight",
        goal_adjustments={"lose_weight": -0.10, "maintain_weight": 0.0, "gain_weight": 0.05},
    )
    assert custom_loss["daily_calorie_target"] == 2160.0

    # Aggressive automatic adjustment rejected
    with pytest.raises(ValueError):
        calculate_calorie_target(tdee, "lose_weight", goal_adjustments={"lose_weight": -0.40})


def test_calorie_goal_flags_unusually_low_or_high_without_arbitrary_floor():
    # Low TDEE=1150, weight loss -> 1006.25 (NOT clamped to 1200, flagged for professional review)
    low_res = calculate_calorie_target(1150.0, "lose_weight")
    assert low_res["daily_calorie_target"] == pytest.approx(1006.25)
    assert low_res["requires_professional_review"] is True
    assert len(low_res["warnings"]) >= 1

    # Very high target > 4500 flagged
    high_res = calculate_calorie_target(4400.0, "gain_weight")
    assert high_res["daily_calorie_target"] == pytest.approx(4730.0)
    assert high_res["requires_professional_review"] is True


# ---------------- MACRONUTRIENT UNIT TESTS ----------------


def test_macro_calculations_and_calorie_consistency():
    # Default 25% protein, 45% carbs, 30% fat on 2000 kcal
    res = calculate_macros(2000.0)
    assert res["protein_target_g"] == 125.0      # (2000 * 0.25) / 4
    assert res["carbohydrate_target_g"] == 225.0 # (2000 * 0.45) / 4
    assert res["fat_target_g"] == 66.67          # (2000 * 0.30) / 9

    mc = res["macro_calories"]
    assert mc["protein"] == 500.0
    assert mc["carbohydrates"] == 900.0
    assert mc["fat"] == pytest.approx(600.03)
    assert abs(mc["total"] - 2000.0) < 0.5


def test_macro_percentage_validation():
    with pytest.raises(ValueError):
        validate_macro_allocation({"protein": 0.30, "carbohydrates": 0.45, "fat": 0.30})  # sums to 1.05
    with pytest.raises(ValueError):
        validate_macro_allocation({"protein": 0.0, "carbohydrates": 0.50, "fat": 0.50})
    with pytest.raises(ValueError):
        validate_macro_allocation({"protein": 0.25, "carbohydrates": 0.45})


# ---------------- BMI UNIT TESTS ----------------


def test_bmi_valid_and_adult_classification_boundaries():
    assert calculate_bmi(70.0, 175.0, age=25)["bmi"] == 22.86
    assert calculate_bmi(50.0, 170.0, age=25)["bmi_category"] == "Underweight"       # 17.30
    assert calculate_bmi(53.46, 170.0, age=25)["bmi_category"] == "Normal range"   # 18.50
    assert calculate_bmi(72.22, 170.0, age=25)["bmi_category"] == "Normal range"   # 24.99
    assert calculate_bmi(72.25, 170.0, age=25)["bmi_category"] == "Overweight"     # 25.00
    assert calculate_bmi(86.67, 170.0, age=25)["bmi_category"] == "Overweight"     # 29.99
    assert calculate_bmi(86.70, 170.0, age=25)["bmi_category"] == "Obesity range"  # 30.00


def test_bmi_invalid_inputs_and_under_18_handling():
    with pytest.raises(ValueError):
        calculate_bmi(70.0, 0)
    with pytest.raises(ValueError):
        calculate_bmi(-5.0, 175.0)

    minor_bmi = calculate_bmi(55.0, 165.0, age=16)
    assert minor_bmi["bmi"] == 20.20
    assert minor_bmi["is_adult"] is False
    assert minor_bmi["bmi_category"] is None
    assert "under 18" in minor_bmi["notice"].lower()

    minor_user = SimpleNamespace(
        age=16,
        height=165.0,
        weight=55.0,
        bmr_sex="female",
        activity_level="moderately_active",
        fitness_goal="lose_weight",
    )
    minor_nutrition = calculate_user_nutrition(minor_user)
    assert minor_nutrition["calculation_status"] == "under_18_guidance_required"
    assert minor_nutrition["daily_calorie_target"] is None
    assert minor_nutrition["bmi_category"] is None
    assert minor_nutrition["requires_professional_review"] is True


# ---------------- API INTEGRATION TESTS ----------------


def test_unauthenticated_nutrition_endpoints_rejected(client):
    assert client.get("/api/nutrition/targets").status_code == 401
    assert client.get("/api/nutrition/bmi").status_code == 401
    assert client.get("/api/nutrition/calculation-details").status_code == 401
    assert client.get("/api/nutrition/daily-summary").status_code == 401
    assert client.get("/api/recommendation/get-advice").status_code == 401


def test_user_specific_targets_profile_updates_and_daily_summary_consistency(app):
    client_a = app.test_client()
    client_b = app.test_client()

    csrf_a, _ = _register_and_login(
        client_a,
        "User A",
        "usera_p4@example.com",
        age=25,
        height=175,
        weight=70,
        bmr_sex="male",
        activity_level="moderate",  # Legacy value normalized to moderately_active (1.55)
        fitness_goal="maintain_weight",
    )
    _, _ = _register_and_login(
        client_b,
        "User B",
        "userb_p4@example.com",
        age=32,
        height=162,
        weight=68,
        bmr_sex="female",
        activity_level="sedentary",
        fitness_goal="lose_weight",
    )

    targets_a = client_a.get("/api/nutrition/targets").get_json()
    targets_b = client_b.get("/api/nutrition/targets").get_json()

    # User A: BMR = 1673.75, TDEE = 1673.75 * 1.55 = 2594.3125 -> 2594.31 kcal
    assert targets_a["calculation_status"] == "ok"
    assert targets_a["activity_level"] == "moderately_active"
    assert targets_a["daily_calorie_target"] == pytest.approx(2594.31)
    assert targets_a["daily_calorie_target"] not in {2200, 2500}

    # User B: BMR = 680 + 1012.5 - 160 - 161 = 1371.5, TDEE = 1371.5 * 1.2 = 1645.8, -12.5% = 1440.075 -> 1440.08
    assert targets_b["calculation_status"] == "ok"
    assert targets_b["daily_calorie_target"] == pytest.approx(1440.08)
    assert targets_a["daily_calorie_target"] != targets_b["daily_calorie_target"]

    # Log 500 kcal for User A and verify daily-summary & get-advice match personalized target
    log_resp = client_a.post(
        "/api/nutrition/log",
        headers={"X-CSRF-Token": csrf_a},
        json={"food_name": "Chicken Bowl", "calories": 500, "protein": 40, "carbs": 50, "fat": 15},
    )
    assert log_resp.status_code == 201

    summary_a = client_a.get("/api/nutrition/daily-summary").get_json()
    advice_a = client_a.get("/api/recommendation/get-advice").get_json()

    assert summary_a["consumed"]["calories"] == 500.0
    assert summary_a["target"]["calories"] == targets_a["daily_calorie_target"]
    assert summary_a["remaining"]["calories"] == pytest.approx(2594.31 - 500.0)
    assert summary_a["target"]["macros"]["protein"] == targets_a["protein_target_g"]
    assert summary_a["target"]["macros"]["carbs"] == targets_a["carbohydrate_target_g"]
    assert summary_a["target"]["macros"]["fat"] == targets_a["fat_target_g"]
    assert advice_a["dynamic_target"] == targets_a["daily_calorie_target"]

    # Update User A profile -> targets immediately recalculate
    upd = client_a.put(
        "/api/auth/profile",
        headers={"X-CSRF-Token": csrf_a},
        json={"fitness_goal": "lose_weight", "activity_level": "lightly_active"},
    )
    assert upd.status_code == 200

    recalculated = client_a.get("/api/nutrition/targets").get_json()
    # BMR 1673.75 * 1.375 = 2301.40625 * 0.875 = 2013.73
    assert recalculated["daily_calorie_target"] == pytest.approx(2013.73)

    summary_after = client_a.get("/api/nutrition/daily-summary").get_json()
    assert summary_after["target"]["calories"] == recalculated["daily_calorie_target"]
    assert summary_after["remaining"]["calories"] == pytest.approx(2013.73 - 500.0)


def test_incomplete_profile_has_no_fabricated_defaults(client):
    _register_and_login(client, "New User", "incomplete@example.com")

    targets = client.get("/api/nutrition/targets").get_json()
    summary = client.get("/api/nutrition/daily-summary").get_json()
    advice = client.get("/api/recommendation/get-advice").get_json()
    bmi = client.get("/api/nutrition/bmi").get_json()

    assert targets["calculation_status"] == "incomplete_profile"
    assert targets["daily_calorie_target"] is None
    assert summary["target"]["calories"] is None
    assert summary["remaining"]["calories"] is None
    assert advice["dynamic_target"] is None
    assert bmi["bmi"] is None
