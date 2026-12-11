"""Phase 7 Stage 2 automated tests for deterministic catalogue recommendations and legacy recommender cleanup."""

from datetime import date
from pathlib import Path
import inspect
import pytest
from werkzeug.security import generate_password_hash

from backend.app import create_app
from backend.database.models import Food, FoodLog, User, db
from backend.services.food_service import MIN_PORTION_GRAMS, calculate_portion_nutrition
from backend.services.nutrition_analysis_service import analyze_daily_nutrition
from backend.services.recommendation_engine import generate_food_recommendations
from backend.utils import recommender as recommender_module
from backend.utils.recommender import NutritionRecommender


@pytest.fixture
def app(tmp_path):
    db_file = tmp_path / "phase7_stage2_test.db"
    return create_app(
        {
            "TESTING": True,
            "SECRET_KEY": "test-secret-key-phase7-stage2-32b",
            "SQLALCHEMY_DATABASE_URI": f"sqlite:///{db_file.as_posix()}",
        }
    )


def _create_user(
    email: str,
    name: str = "Stage2 User",
    age: int | None = 28,
    bmr_sex: str | None = "male",
    height: float | None = 175.0,
    weight: float | None = 72.0,
    activity_level: str | None = "moderately_active",
    fitness_goal: str | None = "maintain_weight",
) -> User:
    user = User(
        name=name,
        email=email,
        password=generate_password_hash("StrongPass123"),
        password_reset_required=False,
        age=age,
        bmr_sex=bmr_sex,
        height=height,
        weight=weight,
        activity_level=activity_level,
        fitness_goal=fitness_goal,
    )
    db.session.add(user)
    db.session.commit()
    return user


def _make_synthetic_analysis(
    cal_rem: float,
    cal_target: float,
    pro_rem: float,
    pro_target: float,
    carb_rem: float,
    carb_target: float,
    fat_rem: float,
    fat_target: float,
    primary_gaps: list[str],
    cal_excess: float = 0.0,
    fat_excess: float = 0.0,
    target_status: str = "ok",
    warnings: list[str] | None = None,
) -> dict:
    return {
        "date": "2026-12-11",
        "timezone": "UTC",
        "target_status": target_status,
        "missing_fields": ["age"] if target_status == "incomplete_profile" else [],
        "requires_professional_review": target_status == "under_18_guidance_required",
        "nutrients": {
            "calories": {
                "consumed": round(max(0.0, cal_target - cal_rem + cal_excess), 2),
                "target": cal_target,
                "remaining": cal_rem,
                "excess": cal_excess,
                "status": "over_target" if cal_excess > 0 else ("under_target" if cal_rem > 0 else "on_track"),
            },
            "protein": {
                "consumed": round(max(0.0, pro_target - pro_rem), 2),
                "target": pro_target,
                "remaining": pro_rem,
                "excess": 0.0,
                "status": "under_target" if pro_rem > 0 else "on_track",
            },
            "carbs": {
                "consumed": round(max(0.0, carb_target - carb_rem), 2),
                "target": carb_target,
                "remaining": carb_rem,
                "excess": 0.0,
                "status": "under_target" if carb_rem > 0 else "on_track",
            },
            "fat": {
                "consumed": round(max(0.0, fat_target - fat_rem + fat_excess), 2),
                "target": fat_target,
                "remaining": fat_rem,
                "excess": fat_excess,
                "status": "over_target" if fat_excess > 0 else ("under_target" if fat_rem > 0 else "on_track"),
            },
        },
        "primary_gaps": primary_gaps,
        "warnings": warnings or [],
    }


def test_macro_and_calorie_gap_ranking_behavior(app):
    with app.app_context():
        user = _create_user("rank@example.com")

        # 1. Protein-gap ranking (fat and carbs already met, big protein deficit & calorie room)
        protein_gap = _make_synthetic_analysis(
            cal_rem=500.0, cal_target=2500.0,
            pro_rem=70.0, pro_target=160.0,
            carb_rem=0.0, carb_target=280.0,
            fat_rem=0.0, fat_target=80.0,
            primary_gaps=["protein", "calories"],
            fat_excess=5.0,
        )
        res_p = generate_food_recommendations(user, protein_gap, limit=5, app_config=app.config)
        assert res_p["status"] == "ok"
        assert res_p["auto_logged"] is False
        top_p_names = [item["food_name"] for item in res_p["recommendations"][:3]]
        assert "Grilled Chicken Breast" in top_p_names
        assert "Tofu (Firm)" in top_p_names or "Boiled Egg" in top_p_names
        assert "Apple" not in top_p_names
        assert "Peanut Butter (Smooth)" not in top_p_names[:2]  # should not beat lean protein when fat exceeded

        # 2. Carbohydrate-gap ranking (protein and fat met, large carb deficit)
        carb_gap = _make_synthetic_analysis(
            cal_rem=700.0, cal_target=2500.0,
            pro_rem=0.0, pro_target=150.0,
            carb_rem=140.0, carb_target=280.0,
            fat_rem=0.0, fat_target=80.0,
            primary_gaps=["carbs", "calories"],
        )
        res_c = generate_food_recommendations(user, carb_gap, limit=5, app_config=app.config)
        assert res_c["status"] == "ok"
        top_c_names = [item["food_name"] for item in res_c["recommendations"][:3]]
        assert any(n in top_c_names for n in ("Plain Rice (Cooked)", "Rolled Oats (Dry)", "Brown Rice (Cooked)", "Banana"))
        assert "Grilled Chicken Breast" not in top_c_names

        # 3. Fat-gap ranking without untracked health claims
        fat_gap = _make_synthetic_analysis(
            cal_rem=450.0, cal_target=2500.0,
            pro_rem=0.0, pro_target=150.0,
            carb_rem=0.0, carb_target=280.0,
            fat_rem=40.0, fat_target=80.0,
            primary_gaps=["fat", "calories"],
        )
        res_f = generate_food_recommendations(user, fat_gap, limit=5, app_config=app.config)
        assert res_f["status"] == "ok"
        top_f = res_f["recommendations"][0]
        assert top_f["fat"] >= 5.0
        for item in res_f["recommendations"]:
            reason_lower = item["reason"].lower()
            assert "unsaturated" not in reason_lower
            assert "vitamin" not in reason_lower
            assert "mineral" not in reason_lower
            assert "omega" not in reason_lower

        # 4. General calorie-gap ranking (zero-calorie beverages must not top energy gap)
        cal_gap = _make_synthetic_analysis(
            cal_rem=900.0, cal_target=2500.0,
            pro_rem=45.0, pro_target=150.0,
            carb_rem=110.0, carb_target=280.0,
            fat_rem=25.0, fat_target=80.0,
            primary_gaps=["calories", "protein", "carbs", "fat"],
        )
        res_cal = generate_food_recommendations(user, cal_gap, limit=5, app_config=app.config)
        assert res_cal["status"] == "ok"
        returned_names = [item["food_name"] for item in res_cal["recommendations"]]
        assert "Green Tea (Unsweetened)" not in returned_names
        assert "Black Coffee (Brewed)" not in returned_names


def test_exact_portion_calculations_and_portion_bounds(app):
    with app.app_context():
        user = _create_user("portions@example.com")
        large_gap = _make_synthetic_analysis(
            cal_rem=2200.0, cal_target=2600.0,
            pro_rem=140.0, pro_target=160.0,
            carb_rem=240.0, carb_target=290.0,
            fat_rem=70.0, fat_target=85.0,
            primary_gaps=["protein", "calories", "carbs", "fat"],
        )

        # Default max 300g enforcement and exact calculate_portion_nutrition verification
        res = generate_food_recommendations(user, large_gap, limit=10, app_config=app.config)
        assert res["status"] == "ok"
        assert len(res["recommendations"]) > 0
        for item in res["recommendations"]:
            grams = item["suggested_portion_grams"]
            assert MIN_PORTION_GRAMS <= grams <= 300.0
            food = db.session.get(Food, item["food_id"])
            expected = calculate_portion_nutrition(food, grams)
            assert item["calories"] == expected["calories"]
            assert item["protein"] == expected["protein"]
            assert item["carbs"] == expected["carbs"]
            assert item["fat"] == expected["fat"]

        # Configurable lower max portion cap enforcement (120g)
        cfg_override = {**app.config, "MAX_RECOMMENDATION_PORTION_G": 120.0}
        res_capped = generate_food_recommendations(user, large_gap, limit=5, app_config=cfg_override)
        for item in res_capped["recommendations"]:
            assert item["suggested_portion_grams"] <= 120.0

        # Minimum portion exclusion: if remaining calorie budget only permits <0.5g of ultra-dense food
        Food.query.delete()
        db.session.add(
            Food(
                name="Pure Lipid",
                category="other_foods",
                calories_per_100g=900.0,
                protein_per_100g=0.0,
                carbs_per_100g=0.0,
                fat_per_100g=100.0,
                source="Reference",
                data_quality="verified_sourced",
                is_custom=False,
            )
        )
        db.session.commit()
        tiny_budget = _make_synthetic_analysis(
            cal_rem=16.0, cal_target=2500.0,
            pro_rem=0.0, pro_target=150.0,
            carb_rem=0.0, carb_target=280.0,
            fat_rem=10.0, fat_target=80.0,
            primary_gaps=["fat"],
        )
        res_min = generate_food_recommendations(user, tiny_budget, app_config=app.config)
        # 16 kcal of 900 kcal/100g is 1.78g -> 1.5g -> 13.5 kcal, 1.5g fat (< 2.0g useful fat threshold -> excluded cleanly)
        assert res_min["status"] == "no_suitable_food"
        assert res_min["recommendations"] == []

        sub_min_cal = _make_synthetic_analysis(
            cal_rem=3.0, cal_target=2500.0,
            pro_rem=0.0, pro_target=150.0,
            carb_rem=0.0, carb_target=280.0,
            fat_rem=10.0, fat_target=80.0,
            primary_gaps=["fat"],
        )
        res_zero = generate_food_recommendations(user, sub_min_cal, app_config=app.config)
        assert res_zero["status"] == "calorie_budget_reached"
        assert res_zero["recommendations"] == []


def test_calorie_budget_nearly_reached_and_exceeded_safety(app):
    with app.app_context():
        user = _create_user("budget@example.com")

        # Calories nearly reached (150 kcal left) + meaningful protein gap remaining (30g)
        nearly_reached = _make_synthetic_analysis(
            cal_rem=150.0, cal_target=2600.0,
            pro_rem=30.0, pro_target=160.0,
            carb_rem=2.0, carb_target=290.0,
            fat_rem=2.0, fat_target=86.0,
            primary_gaps=["protein"],
        )
        res_near = generate_food_recommendations(user, nearly_reached, limit=3, app_config=app.config)
        assert res_near["status"] == "ok"
        assert len(res_near["recommendations"]) >= 1
        # Every suggested portion MUST strictly fit inside the remaining 150 kcal
        for item in res_near["recommendations"]:
            assert item["calories"] <= 150.0
            assert item["protein"] >= 3.0

        # Calories already exceeded -> zero food suggestions encouraging overeating
        exceeded = _make_synthetic_analysis(
            cal_rem=0.0, cal_target=2600.0,
            pro_rem=25.0, pro_target=160.0,
            carb_rem=0.0, carb_target=290.0,
            fat_rem=0.0, fat_target=86.0,
            primary_gaps=["protein"],
            cal_excess=120.0,
        )
        res_exc = generate_food_recommendations(user, exceeded, limit=3, app_config=app.config)
        assert res_exc["status"] == "calorie_budget_reached"
        assert res_exc["recommendations"] == []


def test_profile_gates_empty_catalogue_and_no_foodlog_mutation(app):
    with app.app_context():
        incomplete = _create_user("inc@example.com", age=None, bmr_sex=None, height=None, weight=None)
        under18 = _create_user("youth@example.com", age=16)
        adult = _create_user("adult@example.com")
        target_day = date(2026, 12, 11)

        logs_before = FoodLog.query.count()

        inc_analysis = analyze_daily_nutrition(incomplete, target_date=target_day, app_config=app.config)
        res_inc = generate_food_recommendations(incomplete, inc_analysis, app_config=app.config)
        assert res_inc["status"] == "incomplete_profile"
        assert res_inc["recommendations"] == []

        invalid_analysis = _make_synthetic_analysis(
            500, 2000, 30, 150, 50, 200, 10, 60, ["protein"], target_status="invalid_profile",
            warnings=["Height must be between 50 and 280 cm."]
        )
        res_inv = generate_food_recommendations(adult, invalid_analysis, app_config=app.config)
        assert res_inv["status"] == "invalid_profile"
        assert res_inv["recommendations"] == []

        youth_analysis = analyze_daily_nutrition(under18, target_date=target_day, app_config=app.config)
        res_youth = generate_food_recommendations(under18, youth_analysis, app_config=app.config)
        assert res_youth["status"] == "under_18_guidance_required"
        assert res_youth["recommendations"] == []
        assert any("under 18" in w.lower() for w in res_youth["warnings"])

        # Empty food catalogue check
        Food.query.delete()
        db.session.commit()
        adult_analysis = analyze_daily_nutrition(adult, target_date=target_day, app_config=app.config)
        res_empty = generate_food_recommendations(adult, adult_analysis, app_config=app.config)
        assert res_empty["status"] == "empty_catalogue"
        assert res_empty["recommendations"] == []

        assert FoodLog.query.count() == logs_before


def test_quality_tiebreaker_and_cross_user_custom_food_isolation(app):
    with app.app_context():
        user_a = _create_user("owner_a@example.com", name="Owner A")
        user_b = _create_user("owner_b@example.com", name="Owner B")

        # 1. Verify data_quality tiebreaker when nutritional metrics are identical
        Food.query.delete()
        f_user = Food(
            name="Tie Option User",
            category="other_foods",
            calories_per_100g=150.0,
            protein_per_100g=25.0,
            carbs_per_100g=5.0,
            fat_per_100g=3.0,
            source="User-provided",
            data_quality="user_provided",
            is_custom=True,
            created_by_user_id=user_a.id,
        )
        f_approx = Food(
            name="Tie Option Approx",
            category="other_foods",
            calories_per_100g=150.0,
            protein_per_100g=25.0,
            carbs_per_100g=5.0,
            fat_per_100g=3.0,
            source="Culinary estimate",
            data_quality="approximate_estimate",
            is_custom=False,
        )
        f_verified = Food(
            name="Tie Option Verified",
            category="other_foods",
            calories_per_100g=150.0,
            protein_per_100g=25.0,
            carbs_per_100g=5.0,
            fat_per_100g=3.0,
            source="USDA FoodData Central",
            data_quality="verified_sourced",
            is_custom=False,
        )
        # Unsuitable verified food vs strong custom food check
        f_bad_verified = Food(
            name="Low Protein Verified Fruit",
            category="fruits",
            calories_per_100g=80.0,
            protein_per_100g=0.2,
            carbs_per_100g=20.0,
            fat_per_100g=0.1,
            source="USDA",
            data_quality="verified_sourced",
            is_custom=False,
        )
        # User B's ultra-high-protein custom food MUST NOT leak to User A
        f_secret_b = Food(
            name="User B Secret Whey Isolate",
            category="other_foods",
            calories_per_100g=120.0,
            protein_per_100g=29.0,
            carbs_per_100g=1.0,
            fat_per_100g=0.5,
            source="User-provided",
            data_quality="user_provided",
            is_custom=True,
            created_by_user_id=user_b.id,
        )
        db.session.add_all([f_user, f_approx, f_verified, f_bad_verified, f_secret_b])
        db.session.commit()

        analysis_a = _make_synthetic_analysis(
            cal_rem=600.0, cal_target=2500.0,
            pro_rem=60.0, pro_target=160.0,
            carb_rem=10.0, carb_target=280.0,
            fat_rem=5.0, fat_target=80.0,
            primary_gaps=["protein", "calories"],
        )
        res_a = generate_food_recommendations(user_a, analysis_a, limit=5, app_config=app.config)
        names_a = [r["food_name"] for r in res_a["recommendations"]]

        # Order on equal nutrition: verified > approximate > user_provided
        assert names_a.index("Tie Option Verified") < names_a.index("Tie Option Approx")
        assert names_a.index("Tie Option Approx") < names_a.index("Tie Option User")
        # User A's strong custom food beats nutritionally unsuitable verified fruit
        assert "Low Protein Verified Fruit" not in names_a[:3]
        # User B's custom food never appears for User A, while User A's custom food does
        assert "Tie Option User" in names_a
        assert "User B Secret Whey Isolate" not in names_a

        # Global + User B's own custom food available to User B
        res_b = generate_food_recommendations(user_b, analysis_a, limit=5, app_config=app.config)
        names_b = [r["food_name"] for r in res_b["recommendations"]]
        assert "User B Secret Whey Isolate" in names_b
        assert "Tie Option Verified" in names_b
        assert "Tie Option User" not in names_b


def test_meal_type_filtering_and_fallback(app):
    with app.app_context():
        user = _create_user("meals@example.com")
        analysis = _make_synthetic_analysis(
            cal_rem=600.0, cal_target=2500.0,
            pro_rem=50.0, pro_target=160.0,
            carb_rem=60.0, carb_target=280.0,
            fat_rem=20.0, fat_target=80.0,
            primary_gaps=["protein", "calories"],
        )

        res_lunch = generate_food_recommendations(user, analysis, meal_type="lunch", limit=3, app_config=app.config)
        assert res_lunch["status"] == "ok"
        assert res_lunch["meal_type"] == "lunch"
        assert all(item["meal_match"] is True for item in res_lunch["recommendations"])

        # Force fallback scenario: remove all breakfast-category foods except 1 and request limit=3 for breakfast
        Food.query.filter(Food.category.in_(["indian_breakfast", "dairy", "eggs", "fruits", "rice_and_grains", "nuts_and_seeds", "other_foods"])).delete(
            synchronize_session=False
        )
        # Add back just one breakfast item alongside lunch meat_and_poultry/seafood/vegetables
        db.session.add(
            Food(
                name="Single Breakfast Egg",
                category="eggs",
                calories_per_100g=155.0,
                protein_per_100g=12.6,
                carbs_per_100g=1.1,
                fat_per_100g=10.6,
                source="USDA",
                data_quality="verified_sourced",
                is_custom=False,
            )
        )
        db.session.commit()

        res_bf = generate_food_recommendations(user, analysis, meal_type="breakfast", limit=3, app_config=app.config)
        assert res_bf["status"] == "ok"
        assert len(res_bf["recommendations"]) == 3
        assert res_bf["recommendations"][0]["food_name"] == "Single Breakfast Egg"
        assert res_bf["recommendations"][0]["meal_match"] is True
        # Remaining items fell back to non-breakfast categories with explicit meal_match=False & explanation
        assert any(item["meal_match"] is False for item in res_bf["recommendations"][1:])
        assert any("general catalogue" in item["reason"].lower() for item in res_bf["recommendations"][1:])


def test_legacy_recommender_compatibility_and_no_pickle_dependency(app, tmp_path, monkeypatch):
    # Confirm food_data.pkl and joblib are not used in recommender source module
    src = inspect.getsource(recommender_module)
    assert "food_data.pkl" not in src
    assert "joblib" not in src

    # Works cleanly standalone outside app_context (even with nonexistent MODELS_DIR)
    standalone = NutritionRecommender()
    names = standalone.recommend_food("protein", top_n=3)
    assert len(names) == 3
    assert all(isinstance(n, str) and n for n in names)

    advice = standalone.get_advice(
        {"protein": 10, "carbs": 20, "fat": 5, "calories": 200},
        {"protein": 150, "carbs": 300, "fat": 70, "calories": 2200},
    )
    assert len(advice) >= 2
    assert all(isinstance(line, str) for line in advice)

    # Works inside app_context using database Food records (including user custom foods)
    with app.app_context():
        user = _create_user("legacy_db@example.com")
        custom = Food(
            name="User Custom Super Protein",
            category="other_foods",
            calories_per_100g=110.0,
            protein_per_100g=26.0,
            carbs_per_100g=1.0,
            fat_per_100g=0.2,
            source="User-provided",
            data_quality="user_provided",
            is_custom=True,
            created_by_user_id=user.id,
        )
        db.session.add(custom)
        db.session.commit()

        in_app_names = standalone.recommend_food("protein", top_n=3, user=user)
        assert "User Custom Super Protein" in in_app_names
