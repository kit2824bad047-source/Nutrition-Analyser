"""Phase 7 Stage 5 frontend DOM, state, CSRF, and mocked-API integration tests.

Uses Playwright headless Chrome against mocked /api/* responses (zero live Gemini calls,
zero database writes, keeping instance/nutrition.db completely untouched).
"""

import functools
import http.server
import json
import socketserver
import threading
from pathlib import Path

import pytest
from playwright.sync_api import sync_playwright

FRONTEND_DIR = Path(__file__).resolve().parent.parent / "frontend"


@pytest.fixture(scope="module")
def static_frontend_url():
    handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(FRONTEND_DIR))

    class QuietHandler(http.server.SimpleHTTPRequestHandler):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, directory=str(FRONTEND_DIR), **kwargs)

        def log_message(self, format, *args):
            pass

    with socketserver.TCPServer(("127.0.0.1", 0), QuietHandler) as httpd:
        port = httpd.server_address[1]
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        yield f"http://127.0.0.1:{port}"
        httpd.shutdown()


def _base_mock_payloads():
    return {
        "user": {"id": 1, "full_name": "Frontend Tester", "email": "fe@example.com"},
        "summary": {
            "date": "2026-12-11",
            "consumed": {"calories": 800, "protein": 40, "carbs": 90, "fat": 25},
            "meal_totals": {
                "breakfast": {"calories": 800, "protein": 40, "carbs": 90, "fat": 25, "count": 1},
                "lunch": {"calories": 0, "protein": 0, "carbs": 0, "fat": 0, "count": 0},
                "dinner": {"calories": 0, "protein": 0, "carbs": 0, "fat": 0, "count": 0},
                "snacks": {"calories": 0, "protein": 0, "carbs": 0, "fat": 0, "count": 0},
            },
            "meals": {"breakfast": [], "lunch": [], "dinner": [], "snacks": []},
            "target": {"calories": 2400, "macros": {"protein": 150, "carbs": 270, "fat": 80}},
            "remaining": {"calories": 1600, "protein": 110, "carbs": 180, "fat": 55},
            "nutrition_profile": {"calculation_status": "ok", "missing_fields": [], "warnings": []},
        },
        "advice": {"recommendations": ["Protein below target."], "dynamic_target": 2400, "status": "personalized", "missing_fields": []},
        "analysis": {
            "date": "2026-12-11",
            "timezone": "UTC",
            "target_status": "ok",
            "missing_fields": [],
            "requires_professional_review": False,
            "is_adult": True,
            "logging_status": "partially_logged",
            "entry_count": 1,
            "nutrients": {
                "calories": {"consumed": 800.0, "target": 2400.0, "remaining": 1600.0, "excess": 0.0, "percent": 33.3, "status": "under_target"},
                "protein": {"consumed": 40.0, "target": 150.0, "remaining": 110.0, "excess": 0.0, "percent": 26.7, "status": "under_target"},
                "carbs": {"consumed": 90.0, "target": 270.0, "remaining": 180.0, "excess": 0.0, "percent": 33.3, "status": "under_target"},
                "fat": {"consumed": 25.0, "target": 80.0, "remaining": 55.0, "excess": 0.0, "percent": 31.3, "status": "under_target"},
            },
            "primary_gaps": ["protein", "fat", "calories", "carbs"],
            "exceeded_nutrients": [],
            "log_quality": {"notes": ["1 entry uses unverified AI estimates."]},
            "warnings": [],
            "disclaimer": "Nutrition analysis reflects logged food entries only.",
        },
        "foods": {
            "date": "2026-12-11",
            "meal_type": None,
            "status": "ok",
            "recommendations": [
                {
                    "food_id": 18,
                    "food_name": "Grilled Chicken Breast",
                    "category": "meat_and_poultry",
                    "category_label": "Meat and poultry",
                    "suggested_portion_grams": 180.0,
                    "calories": 297.0,
                    "protein": 55.8,
                    "carbs": 0.0,
                    "fat": 6.48,
                    "data_quality": "verified_sourced",
                    "source": "USDA FoodData Central",
                    "is_custom": False,
                    "meal_match": True,
                    "matched_gaps": ["protein", "calories"],
                    "reason": "High protein fit within remaining calorie budget.",
                },
                {
                    "food_id": 17,
                    "food_name": "Paneer",
                    "category": "dairy",
                    "category_label": "Dairy",
                    "suggested_portion_grams": 120.0,
                    "calories": 318.0,
                    "protein": 21.96,
                    "carbs": 1.44,
                    "fat": 24.96,
                    "data_quality": "approximate_estimate",
                    "source": "ICMR-NIN IFCT reference",
                    "is_custom": False,
                    "meal_match": False,
                    "matched_gaps": ["protein", "fat"],
                    "reason": "Provides protein and fat toward remaining goals.",
                },
            ],
            "warnings": [],
            "message": "Found 2 catalogue suggestions.",
            "auto_logged": False,
            "disclaimer": "Catalogue estimate disclaimer.",
        },
        "weekly": {
            "start_date": "2026-12-05",
            "end_date": "2026-12-11",
            "days_requested": 7,
            "daily_calorie_target": 2400.0,
            "daily_protein_target_g": 150.0,
            "days_with_records_count": 3,
            "logged_days_count": 2,
            "partially_logged_days_count": 1,
            "unlogged_days_count": 4,
            "averages_over_days_with_records": {"calories": 1850.0, "protein": 95.5, "carbs": 210.0, "fat": 60.0},
            "top_logged_foods": [{"food_name": "Grilled Chicken Breast", "entry_count": 3, "total_calories": 990.0}],
            "daily_series": [
                {"date": f"2026-12-0{d}", "logging_status": "logged" if d >= 9 else "unlogged", "calories": 1900 if d >= 9 else 0}
                for d in range(5, 10)
            ] + [
                {"date": "2026-12-10", "logging_status": "partially_logged", "calories": 1650},
                {"date": "2026-12-11", "logging_status": "partially_logged", "calories": 800},
            ],
            "data_quality_notes": ["4 unlogged days excluded from averages."],
            "disclaimer": "Educational insight only.",
        },
        "food_detail_18": {
            "food": {
                "id": 18,
                "name": "Grilled Chicken Breast",
                "category": "meat_and_poultry",
                "calories_per_100g": 165.0,
                "protein_per_100g": 31.0,
                "carbs_per_100g": 0.0,
                "fat_per_100g": 3.6,
                "source": "USDA FoodData Central",
                "data_quality": "verified_sourced",
                "serving_conversions": {},
            }
        },
    }


def test_stage5_dashboard_recommendations_weekly_modal_and_assistant(static_frontend_url):
    state = _base_mock_payloads()
    captured = {
        "analysis_dates": [],
        "food_queries": [],
        "weekly_queries": [],
        "assistant_requests": [],
        "log_requests": [],
    }
    assistant_mode = {"next": "ok"}

    with sync_playwright() as p:
        browser = p.chromium.launch(channel="chrome", headless=True)
        context = browser.new_context(viewport={"width": 1280, "height": 900})
        page = context.new_page()

        # Stub external Chart.js CDN so offline tests remain deterministic and verify chart invocation
        def handle_external(route):
            if "chart.js" in route.request.url:
                return route.fulfill(
                    status=200,
                    content_type="application/javascript",
                    body="window.chartConfigs = []; window.Chart = function(ctx, cfg){ window.chartConfigs.push(cfg); this.destroy = function(){}; };",
                )
            return route.abort()

        page.route("https://**/*", handle_external)

        def handle_api(route):
            req = route.request
            url = req.url
            if "/api/auth/csrf-token" in url:
                return route.fulfill(status=200, content_type="application/json", body=json.dumps({"csrf_token": "mock-csrf-token-123"}))
            if "/api/auth/profile" in url:
                return route.fulfill(status=200, content_type="application/json", body=json.dumps({"user": state["user"]}))
            if "/api/foods/search" in url:
                return route.fulfill(status=200, content_type="application/json", body=json.dumps({"foods": [], "total": 0, "categories": {}}))
            if "/api/foods/18" in url:
                return route.fulfill(status=200, content_type="application/json", body=json.dumps(state["food_detail_18"]))
            if "/api/nutrition/daily-summary" in url:
                return route.fulfill(status=200, content_type="application/json", body=json.dumps(state["summary"]))
            if "/api/recommendation/get-advice" in url:
                return route.fulfill(status=200, content_type="application/json", body=json.dumps(state["advice"]))
            if "/api/recommendation/analysis" in url:
                captured["analysis_dates"].append(url)
                return route.fulfill(status=200, content_type="application/json", body=json.dumps(state["analysis"]))
            if "/api/recommendation/foods" in url:
                captured["food_queries"].append(url)
                return route.fulfill(status=200, content_type="application/json", body=json.dumps(state["foods"]))
            if "/api/recommendation/weekly-insights" in url:
                captured["weekly_queries"].append(url)
                return route.fulfill(status=200, content_type="application/json", body=json.dumps(state["weekly"]))
            if "/api/nutrition/log" in url and req.method == "POST":
                captured["log_requests"].append({"headers": dict(req.headers), "body": req.post_data_json})
                return route.fulfill(status=201, content_type="application/json", body=json.dumps({"message": "Food logged successfully"}))
            if "/api/recommendation/assistant" in url and req.method == "POST":
                captured["assistant_requests"].append({"headers": dict(req.headers), "body": req.post_data_json})
                mode = assistant_mode["next"]
                if mode == "429":
                    return route.fulfill(
                        status=429,
                        headers={"Retry-After": "42"},
                        content_type="application/json",
                        body=json.dumps({"error": "Rate limit exceeded", "retry_after_seconds": 42}),
                    )
                if mode == "fallback":
                    return route.fulfill(
                        status=200,
                        content_type="application/json",
                        body=json.dumps(
                            {
                                "mode": "deterministic_fallback",
                                "answer": "Deterministic summary: 800 / 2400 kcal logged.",
                                "key_points": ["Protein gap: 110g"],
                                "limitations": ["Fallback mode active."],
                                "referenced_foods": [],
                                "warnings": ["Live AI unavailable."],
                                "disclaimer": "Educational only.",
                            }
                        ),
                    )
                return route.fulfill(
                    status=200,
                    content_type="application/json",
                    body=json.dumps(
                        {
                            "mode": "gemini_ai",
                            "answer": "You have 1600 kcal and 110g protein remaining. Grilled Chicken Breast fits well.",
                            "key_points": ["Remaining protein: 110g"],
                            "limitations": ["1 entry uses unverified AI estimates."],
                            "referenced_foods": [state["foods"]["recommendations"][0]],
                            "warnings": [],
                            "disclaimer": "Educational only.",
                        }
                    ),
                )
            return route.fulfill(status=404, content_type="application/json", body=json.dumps({"error": "Unhandled mock route"}))

        page.route("**/api/**", handle_api)
        page.goto(f"{static_frontend_url}/index.html", wait_until="domcontentloaded")
        page.wait_for_selector("#analysisNutrientGrid .analysis-nutrient-card", timeout=5000)

        # 1. Daily Analysis rendering
        assert page.inner_text("#analysisLoggingBadge") == "Partially Logged"
        assert "1600 kcal" in page.inner_text("#analysisNutrientGrid")
        assert "Protein, Fat, Calories, Carbs" in page.inner_text("#analysisPrimaryGaps")

        # 2. Recommendations rendering & provenance badges
        rec_cards = page.locator("#recList .rec-card")
        assert rec_cards.count() == 2
        assert "Verified Catalogue" in rec_cards.nth(0).inner_text()
        assert "Approx Estimate" in rec_cards.nth(1).inner_text()

        # 3. Weekly insights rendering (completeness distinction & recorded averages)
        wk_text = page.inner_text("#weeklyStatsGrid")
        assert "3 / 7" in wk_text
        assert "1850 kcal" in wk_text
        assert "Grilled Chicken Breast" in page.inner_text("#weeklyTopFoods")

        # 4. Meal-type filtering refreshes /recommendation/foods
        prev_food_q = len(captured["food_queries"])
        page.select_option("#recMealFilter", "dinner")
        page.wait_for_timeout(200)
        assert len(captured["food_queries"]) > prev_food_q
        assert "meal_type=dinner" in captured["food_queries"][-1]

        # 5. Date change refreshes analysis, recommendations, and weekly insights
        prev_ana = len(captured["analysis_dates"])
        page.click("#prevDateBtn")
        page.wait_for_timeout(250)
        assert len(captured["analysis_dates"]) > prev_ana

        # 6. Weekly period selector triggers /weekly-insights?days=14
        prev_wk = len(captured["weekly_queries"])
        page.select_option("#weeklyDaysSelect", "14")
        page.wait_for_timeout(200)
        assert len(captured["weekly_queries"]) > prev_wk
        assert "days=14" in captured["weekly_queries"][-1]

        # 7. Add Meal modal prefill, cancel logs 0, confirm submits authoritative food_id + CSRF
        rec_cards.nth(0).locator("button:has-text('Log Food')").click()
        page.wait_for_selector("#mealModal.open", timeout=3000)
        assert page.input_value("#modalQuantity") == "180"
        assert page.inner_text("#modalFoodTitle") == "Grilled Chicken Breast"
        page.click("#modalCancelBtn")
        assert len(captured["log_requests"]) == 0

        rec_cards.nth(0).locator("button:has-text('Log Food')").click()
        page.wait_for_selector("#mealModal.open", timeout=3000)
        page.fill("#modalQuantity", "200")
        page.click("#modalConfirmBtn")
        page.wait_for_timeout(250)
        assert len(captured["log_requests"]) == 1
        assert captured["log_requests"][0]["body"]["food_id"] == 18
        assert captured["log_requests"][0]["body"]["quantity"] == 200
        assert isinstance(captured["log_requests"][0]["body"].get("confirmation_id"), str)
        assert len(captured["log_requests"][0]["body"]["confirmation_id"]) >= 8
        assert captured["log_requests"][0]["headers"].get("x-csrf-token") == "mock-csrf-token-123"

        # 7b. Modal concurrent-submit lock & failed save error display
        rec_cards.nth(0).locator("button:has-text('Log Food')").click()
        page.wait_for_selector("#mealModal.open", timeout=3000)

        def fail_once_log(route):
            if "/api/nutrition/log" in route.request.url and route.request.method == "POST":
                captured["log_requests"].append({"headers": dict(route.request.headers), "body": route.request.post_data_json})
                return route.fulfill(status=500, content_type="application/json", body=json.dumps({"error": "Simulated transient error"}))
            return handle_api(route)

        page.unroute("**/api/**", handle_api)
        page.route("**/api/**", fail_once_log)
        page.click("#modalConfirmBtn")
        page.wait_for_timeout(200)
        assert "duplicate protection will prevent saving twice" in page.inner_text("#modalAlert")
        assert page.locator("#mealModal.open").count() == 1
        first_cid = captured["log_requests"][-1]["body"]["confirmation_id"]

        # Retry inside same open modal sends exact same confirmation_id and succeeds cleanly
        page.unroute("**/api/**", fail_once_log)
        page.route("**/api/**", handle_api)
        page.click("#modalConfirmBtn")
        page.wait_for_timeout(250)
        assert captured["log_requests"][-1]["body"]["confirmation_id"] == first_cid
        assert page.locator("#mealModal.open").count() == 0

        # 8. Assistant question validation, CSRF, Gemini AI mode, fallback mode, and 429
        page.fill("#assistantQuestionInput", "   ")
        page.click("#assistantSubmitBtn")
        assert "Please enter a nutrition question" in page.inner_text("#assistantAlert")
        assert len(captured["assistant_requests"]) == 0

        page.fill("#assistantQuestionInput", "Why is my protein low?")
        assert page.inner_text("#assistantCharCount") == "22 / 300"
        page.click("#assistantSubmitBtn")
        page.wait_for_selector("#assistantResponseBox:not(.hidden)", timeout=3000)
        assert page.inner_text("#assistantModeBadge") == "Gemini AI"
        assert captured["assistant_requests"][0]["headers"].get("x-csrf-token") == "mock-csrf-token-123"
        assert "user_id" not in captured["assistant_requests"][0]["body"]

        # Deterministic fallback badge
        assistant_mode["next"] = "fallback"
        page.fill("#assistantQuestionInput", "Check fallback")
        page.click("#assistantSubmitBtn")
        page.wait_for_timeout(200)
        assert page.inner_text("#assistantModeBadge") == "Calculator Fallback"

        # HTTP 429 Retry-After message
        assistant_mode["next"] = "429"
        page.fill("#assistantQuestionInput", "Rate limit test")
        page.click("#assistantSubmitBtn")
        page.wait_for_timeout(200)
        assert "42 second(s)" in page.inner_text("#assistantAlert")

        # Missing averages render "--" instead of "0", incomplete profile shows guidance
        state["weekly"]["days_with_records_count"] = 0
        state["weekly"]["averages_over_days_with_records"] = None
        state["analysis"]["target_status"] = "incomplete_profile"
        state["analysis"]["warnings"] = ["Complete profile fields."]
        state["analysis"]["nutrients"]["calories"]["target"] = None
        page.select_option("#weeklyDaysSelect", "30")
        page.click("#nextDateBtn")
        page.wait_for_timeout(250)
        assert "--" in page.inner_text("#weeklyStatsGrid")
        assert "Complete profile fields." in page.inner_text("#analysisAlert")

        # Overlong >300 char validation in JS (bypass HTML maxlength via DOM evaluate)
        page.evaluate("const el = document.getElementById('assistantQuestionInput'); el.removeAttribute('maxlength'); el.value = 'a'.repeat(301);")
        prev_asst = len(captured["assistant_requests"])
        page.click("#assistantSubmitBtn")
        assert "must not exceed 300" in page.inner_text("#assistantAlert")
        assert len(captured["assistant_requests"]) == prev_asst

        # Assistant loading state & double-submit prevention
        def slow_assistant(route):
            if "/api/recommendation/assistant" in route.request.url:
                import time as _time
                _time.sleep(0.35)
                captured["assistant_requests"].append({"body": route.request.post_data_json})
                return route.fulfill(
                    status=200,
                    content_type="application/json",
                    body=json.dumps({"mode": "gemini_ai", "answer": "Loaded ok", "key_points": [], "limitations": [], "referenced_foods": [], "warnings": []}),
                )
            return handle_api(route)

        page.unroute("**/api/**", handle_api)
        page.route("**/api/**", slow_assistant)
        page.fill("#assistantQuestionInput", "Concurrent check")
        before_slow = len(captured["assistant_requests"])
        diag = page.evaluate("""() => {
            const b = document.getElementById('assistantSubmitBtn');
            b.click();
            const d1 = b.disabled;
            b.click();
            return d1;
        }""")
        assert diag is True
        page.wait_for_timeout(500)
        assert len(captured["assistant_requests"]) == before_slow + 1

        # HTTP 400 and network failure handling
        def error_assistant(route):
            if "/api/recommendation/assistant" in route.request.url:
                return route.fulfill(status=400, content_type="application/json", body=json.dumps({"error": "Invalid date filter."}))
            return handle_api(route)

        page.unroute("**/api/**", slow_assistant)
        page.route("**/api/**", error_assistant)
        page.fill("#assistantQuestionInput", "Test 400 error")
        page.click("#assistantSubmitBtn")
        page.wait_for_timeout(200)
        assert "Invalid date filter." in page.inner_text("#assistantAlert")

        def abort_assistant(route):
            if "/api/recommendation/assistant" in route.request.url:
                return route.abort("failed")
            return handle_api(route)

        page.unroute("**/api/**", error_assistant)
        page.route("**/api/**", abort_assistant)
        page.fill("#assistantQuestionInput", "Test network failure")
        page.click("#assistantSubmitBtn")
        page.wait_for_timeout(200)
        assert page.locator("#assistantAlert.visible").count() == 1

        # Check HTTP 401 redirect on session expiration
        def expire_on_assistant(route):
            if "/api/recommendation/assistant" in route.request.url:
                return route.fulfill(status=401, content_type="application/json", body=json.dumps({"error": "Authentication required."}))
            return handle_api(route)

        page.unroute("**/api/**", abort_assistant)
        page.route("**/api/**", expire_on_assistant)
        page.fill("#assistantQuestionInput", "Test expired session")
        page.click("#assistantSubmitBtn")
        page.wait_for_url("**/login?expired=1", timeout=4000)

        browser.close()
