"""Phase 7 Stage 1 automated tests for daily nutrition analysis and weekly insights."""

from datetime import date
import pytest
from werkzeug.security import generate_password_hash

from backend.app import create_app
from backend.database.models import Food, FoodLog, User, db
from backend.services.nutrition_analysis_service import analyze_daily_nutrition
from backend.services.weekly_insights_service import compute_weekly_insights


@pytest.fixture
def app(tmp_path):
    db_file = tmp_path / "phase7_stage1_test.db"
    return create_app(
        {
            "TESTING": True,
            "SECRET_KEY": "test-secret-key-phase7-stage1-32b",
            "SQLALCHEMY_DATABASE_URI": f"sqlite:///{db_file.as_posix()}",
        }
    )


def _create_user(
    email: str,
    name: str = "Stage1 User",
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


def test_exact_daily_analysis_remaining_and_excess_calculations(app):
    with app.app_context():
        user = _create_user("stage1_exact@example.com")
        target_day = date(2026, 12, 10)

        # User profile targets: 10*72 + 6.25*175 - 5*28 + 5 = 1678.75 BMR
        # TDEE (1.55) = 2602.06 -> Protein=162.63g, Carbs=292.73g, Fat=86.74g
        rice = Food.query.filter_by(name="Plain Rice (Cooked)").first()
        assert rice is not None

        db.session.add_all(
            [
                FoodLog(
                    user_id=user.id,
                    food_id=rice.id,
                    food_name=rice.name,
                    calories=600.0,
                    protein=15.0,
                    carbs=120.0,
                    fat=5.0,
                    portion_grams=460.0,
                    meal_type="lunch",
                    source_type="catalogue",
                    date=target_day,
                ),
                FoodLog(
                    user_id=user.id,
                    food_id=None,
                    food_name="High Fat Snack",
                    calories=1100.0,
                    protein=35.0,
                    carbs=190.0,
                    fat=95.0,
                    portion_grams=250.0,
                    meal_type="dinner",
                    source_type="manual",
                    date=target_day,
                ),
            ]
        )
        db.session.commit()

        result = analyze_daily_nutrition(user, target_date=target_day, app_config=app.config)

        assert result["date"] == "2026-12-10"
        assert result["timezone"] == "UTC"
        assert result["target_status"] == "ok"
        assert result["logging_status"] == "logged"
        assert result["entry_count"] == 2

        cal = result["nutrients"]["calories"]
        pro = result["nutrients"]["protein"]
        carb = result["nutrients"]["carbs"]
        fat = result["nutrients"]["fat"]

        assert cal["consumed"] == 1700.0
        assert cal["remaining"] == round(cal["target"] - 1700.0, 2)
        assert cal["excess"] == 0.0
        assert cal["status"] == "under_target"

        assert pro["consumed"] == 50.0
        assert pro["remaining"] == round(pro["target"] - 50.0, 2)
        assert pro["excess"] == 0.0
        assert pro["status"] == "under_target"

        assert carb["consumed"] == 310.0
        assert carb["remaining"] == 0.0
        assert carb["excess"] == round(310.0 - carb["target"], 2)
        assert carb["status"] == "on_track"  # ~105.9% within 90%-110% tolerance band

        assert fat["consumed"] == 100.0
        assert fat["remaining"] == 0.0
        assert fat["excess"] == round(100.0 - fat["target"], 2)
        assert fat["status"] == "over_target"  # >110% of target

        assert result["primary_gaps"] == ["protein", "calories"]
        assert set(result["exceeded_nutrients"]) == {"carbs", "fat"}
        assert result["over_tolerance_nutrients"] == ["fat"]
        assert result["log_quality"]["counts"]["verified_catalogue"] == 1
        assert result["log_quality"]["counts"]["manual"] == 1


def test_missing_profile_under_18_and_empty_day_handling(app):
    with app.app_context():
        incomplete = _create_user(
            "stage1_incomplete@example.com",
            age=None,
            bmr_sex=None,
            height=None,
            weight=None,
        )
        under18 = _create_user("stage1_youth@example.com", age=16)
        adult = _create_user("stage1_empty@example.com")
        target_day = date(2026, 12, 11)

        db.session.add(
            FoodLog(
                user_id=incomplete.id,
                food_name="Apple",
                calories=95.0,
                protein=0.5,
                carbs=25.0,
                fat=0.3,
                portion_grams=180.0,
                meal_type="snacks",
                source_type="manual",
                date=target_day,
            )
        )
        db.session.commit()

        inc_res = analyze_daily_nutrition(incomplete, target_date=target_day, app_config=app.config)
        assert inc_res["target_status"] == "incomplete_profile"
        assert set(inc_res["missing_fields"]) == {"age", "height", "weight", "bmr_sex"}
        assert inc_res["nutrients"]["calories"]["target"] is None
        assert inc_res["nutrients"]["calories"]["consumed"] == 95.0
        assert inc_res["primary_gaps"] == []
        assert inc_res["logging_status"] == "partially_logged"

        youth_res = analyze_daily_nutrition(under18, target_date=target_day, app_config=app.config)
        assert youth_res["target_status"] == "under_18_guidance_required"
        assert youth_res["is_adult"] is False
        assert youth_res["requires_professional_review"] is True
        assert youth_res["nutrients"]["calories"]["target"] is None
        assert any("under 18" in w.lower() for w in youth_res["warnings"])

        empty_res = analyze_daily_nutrition(adult, target_date=target_day, app_config=app.config)
        assert empty_res["logging_status"] == "unlogged"
        assert empty_res["entry_count"] == 0
        assert empty_res["nutrients"]["calories"]["consumed"] == 0.0
        assert empty_res["nutrients"]["calories"]["status"] == "empty"
        assert empty_res["nutrients"]["calories"]["remaining"] == empty_res["nutrients"]["calories"]["target"]


def test_data_reliability_classification_ai_custom_approx_and_legacy(app):
    with app.app_context():
        user = _create_user("stage1_quality@example.com")
        target_day = date(2026, 12, 11)

        approx_food = Food.query.filter_by(name="Idli").first()
        verified_food = Food.query.filter_by(name="Apple").first()
        custom_food = Food(
            name="Homemade Protein Bowl",
            category="other_foods",
            calories_per_100g=180.0,
            protein_per_100g=16.0,
            carbs_per_100g=18.0,
            fat_per_100g=4.0,
            source="User-provided",
            data_quality="user_provided",
            is_custom=True,
            created_by_user_id=user.id,
        )
        db.session.add(custom_food)
        db.session.flush()

        db.session.add_all(
            [
                FoodLog(
                    user_id=user.id,
                    food_id=verified_food.id,
                    food_name=verified_food.name,
                    calories=52.0,
                    protein=0.3,
                    carbs=13.8,
                    fat=0.2,
                    portion_grams=100.0,
                    meal_type="snacks",
                    source_type="catalogue",
                    date=target_day,
                ),
                FoodLog(
                    user_id=user.id,
                    food_id=approx_food.id,
                    food_name=approx_food.name,
                    calories=130.0,
                    protein=3.8,
                    carbs=27.0,
                    fat=0.5,
                    portion_grams=100.0,
                    meal_type="breakfast",
                    source_type="catalogue",
                    date=target_day,
                ),
                FoodLog(
                    user_id=user.id,
                    food_id=custom_food.id,
                    food_name=custom_food.name,
                    calories=360.0,
                    protein=32.0,
                    carbs=36.0,
                    fat=8.0,
                    portion_grams=200.0,
                    meal_type="lunch",
                    source_type="custom_food",
                    date=target_day,
                ),
                FoodLog(
                    user_id=user.id,
                    food_id=None,
                    food_name="AI Estimated Thali",
                    calories=420.0,
                    protein=14.0,
                    carbs=60.0,
                    fat=12.0,
                    portion_grams=300.0,
                    meal_type="dinner",
                    source_type="gemini_scan",
                    date=target_day,
                ),
                FoodLog(
                    user_id=user.id,
                    food_id=None,
                    food_name="Legacy Unsized Item",
                    calories=200.0,
                    protein=None,
                    carbs=None,
                    fat=None,
                    portion_grams=None,
                    meal_type=None,
                    source_type=None,
                    date=target_day,
                ),
            ]
        )
        db.session.commit()

        analysis = analyze_daily_nutrition(user, target_date=target_day, app_config=app.config)
        lq = analysis["log_quality"]
        assert lq["counts"] == {
            "verified_catalogue": 1,
            "approximate_catalogue": 1,
            "custom_food": 1,
            "ai_estimate": 1,
            "manual": 0,
            "legacy": 1,
        }
        assert lq["has_verified_entries"] is True
        assert lq["has_approximate_entries"] is True
        assert lq["has_custom_entries"] is True
        assert lq["has_unverified_ai_estimates"] is True
        assert lq["has_legacy_or_incomplete_entries"] is True
        assert analysis["nutrients"]["calories"]["consumed"] == 1162.0
        # Presence of legacy entry missing portion_grams prevents claiming full 'logged' completeness
        assert analysis["logging_status"] == "partially_logged"


def test_weekly_insights_date_boundaries_completeness_and_user_isolation(app):
    with app.app_context():
        user_a = _create_user("stage1_user_a@example.com", name="User A")
        user_b = _create_user("stage1_user_b@example.com", name="User B")

        end_day = date(2026, 12, 11)
        # Window [2026-12-05 .. 2026-12-11] (7 days)
        out_before = date(2026, 12, 4)
        in_start = date(2026, 12, 5)   # logged (2 main meals, on target ~2500 kcal)
        in_mid = date(2026, 12, 8)     # partially_logged (1 snack only)
        in_end = date(2026, 12, 11)    # logged (2 main meals, AI estimate included, ~2000 kcal)
        out_after = date(2026, 12, 12)

        db.session.add_all(
            [
                # Outside window before start_date -> must be excluded
                FoodLog(
                    user_id=user_a.id, food_name="Out Before", calories=9999.0,
                    protein=50.0, carbs=50.0, fat=50.0, portion_grams=100.0,
                    meal_type="lunch", source_type="manual", date=out_before,
                ),
                # Day 1 inside window (logged, within calorie target band 2602 +/-10%)
                FoodLog(
                    user_id=user_a.id, food_name="Oats", calories=1100.0,
                    protein=40.0, carbs=150.0, fat=30.0, portion_grams=250.0,
                    meal_type="breakfast", source_type="manual", date=in_start,
                ),
                FoodLog(
                    user_id=user_a.id, food_name="Dal Rice Bowl", calories=1400.0,
                    protein=60.0, carbs=180.0, fat=40.0, portion_grams=400.0,
                    meal_type="dinner", source_type="manual", date=in_start,
                ),
                # Mid day inside window (partially_logged: 1 meal category)
                FoodLog(
                    user_id=user_a.id, food_name="Oats", calories=300.0,
                    protein=10.0, carbs=50.0, fat=5.0, portion_grams=80.0,
                    meal_type="snacks", source_type="manual", date=in_mid,
                ),
                # End day inside window (logged, under target 2000 kcal)
                FoodLog(
                    user_id=user_a.id, food_name="Breakfast Idli", calories=800.0,
                    protein=30.0, carbs=120.0, fat=15.0, portion_grams=200.0,
                    meal_type="breakfast", source_type="manual", date=in_end,
                ),
                FoodLog(
                    user_id=user_a.id, food_name="Scanned Curry", calories=1200.0,
                    protein=50.0, carbs=140.0, fat=40.0, portion_grams=350.0,
                    meal_type="lunch", source_type="gemini_scan", date=in_end,
                ),
                # Outside window after end_date -> must be excluded
                FoodLog(
                    user_id=user_a.id, food_name="Out After", calories=8888.0,
                    protein=10.0, carbs=10.0, fat=10.0, portion_grams=100.0,
                    meal_type="lunch", source_type="manual", date=out_after,
                ),
                # User B's entry inside window -> must NOT appear for User A
                FoodLog(
                    user_id=user_b.id, food_name="User B Secret Steak", calories=5000.0,
                    protein=200.0, carbs=0.0, fat=200.0, portion_grams=500.0,
                    meal_type="dinner", source_type="manual", date=in_end,
                ),
            ]
        )
        db.session.commit()

        insights_a = compute_weekly_insights(user_a, end_date=end_day, days=7, app_config=app.config)

        assert insights_a["start_date"] == "2026-12-05"
        assert insights_a["end_date"] == "2026-12-11"
        assert len(insights_a["daily_series"]) == 7

        # 3 days with records (Dec 5, Dec 8, Dec 11); 4 unlogged days excluded from averages
        assert insights_a["days_with_records_count"] == 3
        assert insights_a["logged_days_count"] == 2
        assert insights_a["partially_logged_days_count"] == 1
        assert insights_a["unlogged_days_count"] == 4
        assert insights_a["days_within_target_band"] == 1

        # Averages strictly over the 3 days with records: (2500 + 300 + 2000) / 3 = 1600.0
        assert insights_a["averages_over_days_with_records"]["calories"] == 1600.0
        assert insights_a["averages_over_days_with_records"]["protein"] == round((100.0 + 10.0 + 80.0) / 3, 2)
        # Averages strictly over the 2 'logged' days: (2500 + 2000) / 2 = 2250.0
        assert insights_a["averages_over_logged_days"]["calories"] == 2250.0

        # Unlogged day has within_target_band=None
        unlogged_day = next(d for d in insights_a["daily_series"] if d["date"] == "2026-12-06")
        assert unlogged_day["logging_status"] == "unlogged"
        assert unlogged_day["within_target_band"] is None

        # User isolation and window boundaries verified
        top_names = [f["food_name"] for f in insights_a["top_logged_foods"]]
        assert "Oats" in top_names
        assert "Out Before" not in top_names
        assert "Out After" not in top_names
        assert "User B Secret Steak" not in top_names
        assert insights_a["data_quality"]["has_unverified_ai_estimates"] is True

        # Empty week for fresh user yields None averages rather than fabricated 0
        user_c = _create_user("stage1_user_c@example.com", name="User C")
        insights_c = compute_weekly_insights(user_c, end_date=end_day, days=7, app_config=app.config)
        assert insights_c["days_with_records_count"] == 0
        assert insights_c["unlogged_days_count"] == 7
        assert insights_c["averages_over_days_with_records"] is None
        assert insights_c["averages_over_logged_days"] is None
        assert insights_c["days_within_target_band"] == 0

        with pytest.raises(ValueError):
            compute_weekly_insights(user_a, end_date=end_day, days=0, app_config=app.config)
        with pytest.raises(ValueError):
            compute_weekly_insights(user_a, end_date=end_day, days=99, app_config=app.config)
