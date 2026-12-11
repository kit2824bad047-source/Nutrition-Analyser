"""Phase 7B Stage 6 Full Browser End-to-End Verification Suite.

Exercises the real Flask application, real routes, real SQLAlchemy/SQLite transactions,
authentication, CSRF, rate limiting, recommendation modal retry protection, atomic scanner
workflow, and AI assistant against an isolated temporary SQLite database.

Never modifies or accesses instance/nutrition.db. Uses mocked Gemini provider outputs.
"""

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import http.cookiejar
import io
import json
import sqlite3
import threading
import time
import urllib.error
import urllib.request

from PIL import Image
from playwright.sync_api import sync_playwright
import pytest
from werkzeug.serving import make_server

from backend.app import create_app
from backend.database.models import Food, FoodLog, MealConfirmation, User, db
from backend.routes import food as food_route_module
from backend.utils.gemini_client import GeminiServiceError


def _read_db_counts(db_path: str) -> dict[str, int]:
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        cur = conn.cursor()
        return {
            tbl: cur.execute(f"SELECT COUNT(*) FROM {tbl}").fetchone()[0]
            for tbl in ("user", "food", "food_log", "meal_confirmation")
        }
    finally:
        conn.close()


def _make_png_bytes(color=(120, 190, 140)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (64, 64), color).save(buf, format="PNG")
    return buf.getvalue()


@pytest.fixture(scope="module")
def stage6_server(tmp_path_factory):
    tmp_dir = tmp_path_factory.mktemp("stage6_e2e")
    db_file = tmp_dir / "phase7_stage6_isolated.db"
    flask_app = create_app(
        {
            "TESTING": False,
            "SECRET_KEY": "stage6-e2e-isolated-secret-32-bytes!",
            "SQLALCHEMY_DATABASE_URI": f"sqlite:///{db_file.as_posix()}",
            "ASSISTANT_RATE_LIMIT_PER_MIN": 5,  # Lower window cap to cleanly exercise E2E 429 behavior
            "ASSISTANT_RATE_LIMIT_WINDOW_SECONDS": 60,
        }
    )

    server = make_server("127.0.0.1", 0, flask_app, threaded=True)
    port = server.server_port
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    yield {
        "app": flask_app,
        "base_url": f"http://127.0.0.1:{port}",
        "db_path": str(db_file),
        "tmp_dir": tmp_dir,
    }

    server.shutdown()
    with flask_app.app_context():
        db.session.remove()
        db.engine.dispose()


def _register_and_complete_profile_via_ui(
    page,
    base_url: str,
    full_name: str,
    email: str,
    password: str = "StrongE2ePass!99",
    age: str = "28",
    bmr_sex: str = "male",
    height: str = "175",
    weight: str = "72",
    activity_level: str = "moderately_active",
    fitness_goal: str = "maintain_weight",
):
    page.goto(f"{base_url}/register", wait_until="domcontentloaded")
    page.fill("#fullName", full_name)
    page.fill("#email", email)
    page.fill("#password", password)
    page.fill("#confirmPassword", password)
    with page.expect_response(lambda r: "/api/auth/register" in r.url):
        page.click("#registerBtn")
    page.wait_for_url("**/login**", timeout=10000)

    page.fill("#email", email)
    page.fill("#password", password)
    with page.expect_response(lambda r: "/api/auth/login" in r.url):
        page.click("#loginBtn")
    page.wait_for_url(f"{base_url}/", timeout=10000)

    if age is not None:
        page.goto(f"{base_url}/profile", wait_until="domcontentloaded")
        page.wait_for_selector("#age")
        page.fill("#age", age)
        page.select_option("#bmrSex", bmr_sex)
        page.fill("#height", height)
        page.fill("#weight", weight)
        page.select_option("#activityLevel", activity_level)
        page.select_option("#fitnessGoal", fitness_goal)
        with page.expect_response(lambda r: "/api/auth/profile" in r.url and r.request.method == "PUT"):
            page.click("#saveProfileBtn")
        page.wait_for_timeout(250)
        page.goto(f"{base_url}/", wait_until="domcontentloaded")


def _stub_chart_if_needed(route, allow_chart: bool = True):
    if "chart.js" in route.request.url:
        if allow_chart:
            return route.fulfill(
                status=200,
                content_type="application/javascript",
                body=(
                    "window.__stage6Charts = []; "
                    "window.Chart = function(ctx, cfg){ "
                    "window.__stage6Charts.push(cfg); this.destroy = function(){}; };"
                ),
            )
        return route.abort()
    return route.abort()


def test_stage6_full_browser_e2e_suite(monkeypatch, stage6_server):
    base_url = stage6_server["base_url"]
    app = stage6_server["app"]
    db_path = stage6_server["db_path"]

    assert "instance\\nutrition.db" not in db_path and "instance/nutrition.db" not in db_path

    # Deterministic mocked Gemini handlers (zero real Gemini network requests)
    ai_behavior = {"assistant_mode": "ok", "fail_recognition": False}

    def fake_analyze_image(image_data, content_type):
        if ai_behavior["fail_recognition"]:
            raise GeminiServiceError("Mock upstream service unavailable")
        return {
            "is_food": True,
            "multiple_foods_detected": True,
            "overall_confidence": 0.91,
            "uncertainty_reason": "",
            "limitations": ["Visual portion estimate only."],
            "items": [
                {
                    "food_name": "Banana",
                    "alternative_names": [],
                    "category": "fruits",
                    "estimated_portion_grams": 110,
                    "calories": 98,
                    "protein": 1.2,
                    "carbs": 25.0,
                    "fat": 0.3,
                    "confidence": 0.94,
                    "uncertainty_note": "",
                },
                {
                    "food_name": "Special Spiced Lentil Bowl",
                    "alternative_names": [],
                    "category": "other_foods",
                    "estimated_portion_grams": 180,
                    "calories": 240,
                    "protein": 12.0,
                    "carbs": 34.0,
                    "fat": 5.5,
                    "confidence": 0.84,
                    "uncertainty_note": "Estimated restaurant portion",
                },
            ],
        }

    def fake_gemini_explanation(self, structured_context, user_question):
        if ai_behavior["assistant_mode"] == "error":
            raise GeminiServiceError("Mock Gemini service unavailable")
        if ai_behavior["assistant_mode"] == "slow":
            time.sleep(0.45)
        items = structured_context.get("recommended_catalogue_items") or []
        ref_ids = [items[0]["food_id"]] if items else []
        return {
            "answer": (
                f"Mock Gemini Summary: Recorded {structured_context['nutrients']['calories']['consumed']} "
                f"of {structured_context['nutrients']['calories']['target']} kcal on {structured_context['date']}."
            ),
            "referenced_food_ids": ref_ids,
            "key_points": ["Grounded exclusively in backend facts."],
            "limitations": ["Mocked Gemini response for Stage 6 verification."],
        }

    monkeypatch.setattr(food_route_module.recognizer, "recognize_image_data", fake_analyze_image)
    monkeypatch.setattr(
        "backend.services.assistant_service.GeminiClient.generate_nutrition_explanation",
        fake_gemini_explanation,
    )

    page_errors = []
    unexpected_5xx = []

    with sync_playwright() as p:
        browser = p.chromium.launch(channel="chrome", headless=True)

        # ======================================================================
        # SCENARIO A (partial): Unauthenticated guards + incomplete profile first
        # ======================================================================
        ctx_a = browser.new_context(viewport={"width": 1280, "height": 900})
        page_a = ctx_a.new_page()
        page_a.route("https://**/*", lambda r: _stub_chart_if_needed(r, allow_chart=True))

        def track_page_error(err):
            page_errors.append(str(err))

        allow_simulated_500 = {"flag": False}

        def track_response(resp):
            if resp.status >= 500 and not allow_simulated_500["flag"]:
                unexpected_5xx.append({"url": resp.url, "status": resp.status})

        page_a.on("pageerror", track_page_error)
        page_a.on("response", track_response)

        # Visiting / unauthenticated redirects to /login; API returns 401
        page_a.goto(f"{base_url}/", wait_until="domcontentloaded")
        page_a.wait_for_url("**/login**", timeout=8000)
        anon_api = page_a.evaluate("async () => (await fetch('/api/recommendation/analysis')).status")
        assert anon_api == 401

        # Register User A without profile biometrics first to test incomplete profile state
        _register_and_complete_profile_via_ui(
            page_a, base_url, "Stage6 User A", "stage6_a@example.com", age=None
        )
        page_a.wait_for_selector("#analysisTargetBadge", timeout=8000)
        assert page_a.inner_text("#targetCals") == "--"
        assert "Profile Needed" in page_a.inner_text("#analysisTargetBadge")
        assert "--" in page_a.inner_text("#weeklyStatsGrid")
        assert page_a.locator("#recAlert.visible").count() == 1

        # Complete adult profile via /profile UI
        page_a.goto(f"{base_url}/profile", wait_until="domcontentloaded")
        page_a.wait_for_selector("#age")
        page_a.fill("#age", "28")
        page_a.select_option("#bmrSex", "male")
        page_a.fill("#height", "175")
        page_a.fill("#weight", "72")
        page_a.select_option("#activityLevel", "moderately_active")
        page_a.select_option("#fitnessGoal", "maintain_weight")
        with page_a.expect_response(lambda r: "/api/auth/profile" in r.url and r.request.method == "PUT"):
            page_a.click("#saveProfileBtn")
        page_a.wait_for_timeout(200)
        page_a.goto(f"{base_url}/", wait_until="domcontentloaded")
        page_a.wait_for_selector("#analysisNutrientGrid .analysis-nutrient-card", timeout=8000)

        # ======================================================================
        # SCENARIO A & B: Authenticated Dashboard & Daily Nutrition Analysis
        # ======================================================================
        assert page_a.inner_text("#userName") == "Stage6 User A"
        assert page_a.inner_text("#analysisLoggingBadge") == "Unlogged"
        assert page_a.inner_text("#targetCals") == "2602"
        assert page_a.inner_text("#remainingCals") == "2602"

        today_iso = datetime.now(timezone.utc).date().isoformat()
        yesterday_iso = (datetime.now(timezone.utc).date() - timedelta(days=1)).isoformat()

        # Date change refreshes analysis & recommendations
        with page_a.expect_response(lambda r: f"/api/recommendation/analysis?date={yesterday_iso}" in r.url):
            page_a.click("#prevDateBtn")
        page_a.wait_for_timeout(200)
        assert page_a.inner_text("#analysisDateText") == yesterday_iso

        # Log a historical entry on yesterday so Scenario G sees partially_logged + unlogged mix cleanly
        page_a.locator("#recList .rec-card button:has-text('Log Food')").first.click()
        page_a.wait_for_selector("#mealModal.open", timeout=5000)
        with page_a.expect_response(lambda r: "/api/nutrition/log" in r.url and r.request.method == "POST"):
            page_a.click("#modalConfirmBtn")
        page_a.wait_for_selector("#mealModal", state="hidden", timeout=5000)

        # Return to UTC today
        with page_a.expect_response(lambda r: f"/api/recommendation/analysis?date={today_iso}" in r.url):
            page_a.click("#todayBtn")
        page_a.wait_for_timeout(250)
        assert page_a.inner_text("#analysisDateText") == today_iso

        # ======================================================================
        # SCENARIO C & D: Recommendations, Meal Filter, Add Meal Modal & Server Recalc
        # ======================================================================
        with page_a.expect_response(lambda r: "/api/recommendation/foods" in r.url and "meal_type=lunch" in r.url):
            page_a.select_option("#recMealFilter", "lunch")
        page_a.wait_for_selector("#recList .rec-card", timeout=5000)

        first_rec_card = page_a.locator("#recList .rec-card").first
        first_rec_name = first_rec_card.locator("strong").first.inner_text()
        rec_meta = first_rec_card.inner_text()
        assert "Suggested serving:" in rec_meta
        assert ("Verified Catalogue" in rec_meta) or ("Approx Estimate" in rec_meta)

        counts_before_d = _read_db_counts(db_path)

        # Open Add Meal Modal via recommendation Log Food button
        with page_a.expect_response(lambda r: "/api/foods/" in r.url):
            first_rec_card.locator("button:has-text('Log Food')").click()
        page_a.wait_for_selector("#mealModal.open", timeout=5000)
        prefilled_qty = page_a.input_value("#modalQuantity")
        assert float(prefilled_qty) >= 0.5
        assert page_a.inner_text("#modalFoodTitle") == first_rec_name

        # Edit portion to 150g and meal_type to dinner
        page_a.fill("#modalQuantity", "150")
        page_a.select_option("#modalMealType", "dinner")
        with page_a.expect_response(lambda r: "/api/nutrition/log" in r.url and r.request.method == "POST") as log_r:
            page_a.click("#modalConfirmBtn")
        assert log_r.value.status == 201
        saved_log_json = log_r.value.json()["log"]
        page_a.wait_for_selector("#mealModal", state="hidden", timeout=5000)
        page_a.wait_for_timeout(300)

        counts_after_d = _read_db_counts(db_path)
        assert counts_after_d["food_log"] == counts_before_d["food_log"] + 1
        assert counts_after_d["meal_confirmation"] == counts_before_d["meal_confirmation"] + 1
        assert first_rec_name in page_a.inner_text("#mealsContainer")
        assert float(page_a.inner_text("#consumedCals")) > 0

        # Confirm server calculated nutrients from Food catalogue, ignoring tampered client macros
        with app.app_context():
            food_obj = db.session.get(Food, saved_log_json["food_id"])
            expected_cal = round((food_obj.calories_per_100g * 150.0) / 100.0, 2)
            assert saved_log_json["calories"] == expected_cal
            db_row = db.session.get(FoodLog, saved_log_json["id"])
            assert db_row.calories == expected_cal

        # Check tampered macro payload, invalid portion, invalid food_id, missing CSRF via browser context
        security_checks = page_a.evaluate(
            """async (fid) => {
                const csrf = (await (await fetch('/api/auth/csrf-token')).json()).csrf_token;
                const noCsrf = await fetch('/api/nutrition/log', {
                    method: 'POST', headers: {'Content-Type': 'application/json'},
                    body: JSON.stringify({food_id: fid, quantity: 100})
                });
                const badQty = await fetch('/api/nutrition/log', {
                    method: 'POST', headers: {'Content-Type': 'application/json', 'X-CSRF-Token': csrf},
                    body: JSON.stringify({food_id: fid, quantity: -10})
                });
                const badFid = await fetch('/api/nutrition/log', {
                    method: 'POST', headers: {'Content-Type': 'application/json', 'X-CSRF-Token': csrf},
                    body: JSON.stringify({food_id: 999999, quantity: 100})
                });
                const tampered = await fetch('/api/nutrition/log', {
                    method: 'POST', headers: {'Content-Type': 'application/json', 'X-CSRF-Token': csrf},
                    body: JSON.stringify({food_id: fid, quantity: 100, unit: 'g', calories: 1, protein: 999, confirmation_id: 'tamper-check-01'})
                });
                return {
                    noCsrf: noCsrf.status, badQty: badQty.status, badFid: badFid.status,
                    tamperedStatus: tampered.status, tamperedCal: (await tampered.json()).log.calories
                };
            }""",
            food_obj.id,
        )
        assert security_checks["noCsrf"] == 403
        assert security_checks["badQty"] == 400
        assert security_checks["badFid"] == 404
        assert security_checks["tamperedStatus"] == 201
        assert security_checks["tamperedCal"] == round(food_obj.calories_per_100g, 2)

        # ======================================================================
        # SCENARIO E: Duplicate Submit, Uncertain Retry & Concurrent Race Safety
        # ======================================================================
        counts_before_e = _read_db_counts(db_path)

        # 1. Rapid clicks & Enter-key submit lock
        page_a.locator("#recList .rec-card button:has-text('Log Food')").first.click()
        page_a.wait_for_selector("#mealModal.open", timeout=5000)

        def slow_log_route(route):
            if "/api/nutrition/log" in route.request.url and route.request.method == "POST":
                time.sleep(0.35)
            route.continue_()

        page_a.route("**/api/nutrition/log", slow_log_route)
        race_res = page_a.evaluate(
            """() => {
                const btn = document.getElementById('modalConfirmBtn');
                const form = document.getElementById('mealModalForm');
                btn.click();
                const disabledMid = btn.disabled;
                btn.click();
                form.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }));
                return disabledMid;
            }"""
        )
        assert race_res is True
        page_a.wait_for_selector("#mealModal", state="hidden", timeout=6000)
        page_a.unroute("**/api/nutrition/log", slow_log_route)
        assert _read_db_counts(db_path)["food_log"] == counts_before_e["food_log"] + 1

        # 2. Failed backend save BEFORE commit keeps modal open & retries cleanly with SAME confirmation_id
        page_a.locator("#recList .rec-card button:has-text('Log Food')").first.click()
        page_a.wait_for_selector("#mealModal.open", timeout=5000)
        seen_cids = []

        allow_simulated_500["flag"] = True

        def fail_before_commit(route):
            if "/api/nutrition/log" in route.request.url and route.request.method == "POST":
                seen_cids.append(route.request.post_data_json["confirmation_id"])
                return route.fulfill(status=500, content_type="application/json", body=json.dumps({"error": "Simulated failure"}))
            return route.continue_()

        page_a.route("**/api/nutrition/log", fail_before_commit)
        page_a.click("#modalConfirmBtn")
        page_a.wait_for_timeout(250)
        assert page_a.locator("#mealModal.open").count() == 1
        assert "duplicate protection will prevent saving twice" in page_a.inner_text("#modalAlert")
        assert page_a.locator("#dashboardAlert.alert-success").count() == 0
        page_a.unroute("**/api/nutrition/log", fail_before_commit)
        allow_simulated_500["flag"] = False

        # Retry after transient failure -> commits once with exact same confirmation_id
        with page_a.expect_response(lambda r: "/api/nutrition/log" in r.url and r.request.method == "POST") as retry_ok:
            page_a.click("#modalConfirmBtn")
        assert retry_ok.value.status == 201
        assert retry_ok.value.request.post_data_json["confirmation_id"] == seen_cids[0]
        page_a.wait_for_selector("#mealModal", state="hidden", timeout=5000)

        # 3. Uncertain network drop AFTER server committed -> retry returns duplicate:true & 0 extra DB rows
        counts_before_uncertain = _read_db_counts(db_path)
        page_a.locator("#recList .rec-card button:has-text('Log Food')").first.click()
        page_a.wait_for_selector("#mealModal.open", timeout=5000)
        uncertain_cids = []

        allow_simulated_500["flag"] = True

        def commit_then_drop(route):
            if "/api/nutrition/log" in route.request.url and route.request.method == "POST":
                uncertain_cids.append(route.request.post_data_json["confirmation_id"])
                # Let real server process & commit, then pretend response failed over the wire
                real_resp = route.fetch()
                assert real_resp.status == 201
                return route.fulfill(status=500, content_type="application/json", body=json.dumps({"error": "Connection dropped"}))
            return route.continue_()

        page_a.route("**/api/nutrition/log", commit_then_drop)
        page_a.click("#modalConfirmBtn")
        page_a.wait_for_timeout(250)
        assert page_a.locator("#mealModal.open").count() == 1
        page_a.unroute("**/api/nutrition/log", commit_then_drop)
        allow_simulated_500["flag"] = False
        assert _read_db_counts(db_path)["food_log"] == counts_before_uncertain["food_log"] + 1

        # Now user retries the uncertain save -> server returns 200 duplicate:true & 0 additional rows!
        with page_a.expect_response(lambda r: "/api/nutrition/log" in r.url and r.request.method == "POST") as dup_r:
            page_a.click("#modalConfirmBtn")
        assert dup_r.value.status == 200
        dup_json = dup_r.value.json()
        assert dup_json["duplicate"] is True
        assert dup_r.value.request.post_data_json["confirmation_id"] == uncertain_cids[0]
        page_a.wait_for_selector("#mealModal", state="hidden", timeout=5000)
        assert "no duplicate created" in page_a.inner_text("#dashboardAlert").lower()
        assert _read_db_counts(db_path)["food_log"] == counts_before_uncertain["food_log"] + 1

        # 4. Concurrent multi-thread duplicate race check on real threaded server
        cookies = ctx_a.cookies()
        jar = http.cookiejar.CookieJar()
        for c in cookies:
            jar.set_cookie(
                http.cookiejar.Cookie(
                    version=0, name=c["name"], value=c["value"], port=None, port_specified=False,
                    domain=c["domain"], domain_specified=True, domain_initial_dot=False,
                    path=c["path"], path_specified=True, secure=False, expires=None,
                    discard=True, comment=None, comment_url=None, rest={},
                )
            )
        opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))
        csrf_tok = json.loads(opener.open(f"{base_url}/api/auth/csrf-token").read().decode())["csrf_token"]

        def _post_concurrent(path: str, body_dict: dict) -> int:
            req = urllib.request.Request(
                f"{base_url}{path}",
                data=json.dumps(body_dict).encode("utf-8"),
                headers={"Content-Type": "application/json", "X-CSRF-Token": csrf_tok},
                method="POST",
            )
            try:
                with opener.open(req, timeout=10) as r:
                    return r.status
            except urllib.error.HTTPError as exc:
                return exc.code

        counts_before_race = _read_db_counts(db_path)
        with ThreadPoolExecutor(max_workers=4) as pool:
            statuses_single = list(
                pool.map(
                    lambda _: _post_concurrent(
                        "/api/nutrition/log",
                        {"food_id": food_obj.id, "quantity": 100, "unit": "g", "confirmation_id": "concurrent-single-01"},
                    ),
                    range(4),
                )
            )
        assert all(s in (200, 201) for s in statuses_single), f"Unexpected statuses: {statuses_single}"
        assert statuses_single.count(201) == 1
        assert _read_db_counts(db_path)["food_log"] == counts_before_race["food_log"] + 1

        with ThreadPoolExecutor(max_workers=4) as pool:
            statuses_batch = list(
                pool.map(
                    lambda _: _post_concurrent(
                        "/api/nutrition/log-meal",
                        {
                            "meal_type": "lunch",
                            "confirmation_id": "concurrent-batch-01",
                            "items": [
                                {"food_id": food_obj.id, "portion_grams": 100},
                                {"food_name": "Concurrent Item 2", "calories": 100, "portion_grams": 80, "source_type": "gemini_scan"},
                            ],
                        },
                    ),
                    range(4),
                )
            )
        assert all(s in (200, 201) for s in statuses_batch), f"Unexpected batch statuses: {statuses_batch}"
        assert statuses_batch.count(201) == 1
        assert _read_db_counts(db_path)["food_log"] == counts_before_race["food_log"] + 3

        # ======================================================================
        # SCENARIO F: Scanner Multi-Food Atomic Workflow
        # ======================================================================
        img_path = stage6_server["tmp_dir"] / "stage6_meal.png"
        img_path.write_bytes(_make_png_bytes())
        bad_img_path = stage6_server["tmp_dir"] / "stage6_corrupt.jpg"
        bad_img_path.write_bytes(b"corrupted-not-an-image")

        # Invalid image rejected
        page_a.set_input_files("#foodImage", str(bad_img_path))
        with page_a.expect_response(lambda r: "/api/food/recognize" in r.url) as bad_scan:
            page_a.click("#scanBtn")
        assert bad_scan.value.status == 400
        assert page_a.locator("#scanAlert.visible").count() == 1

        # Valid image -> Review panel -> Edit portion -> Cancel creates 0 logs
        counts_before_scan = _read_db_counts(db_path)
        page_a.set_input_files("#foodImage", str(img_path))
        with page_a.expect_response(lambda r: "/api/food/recognize" in r.url) as ok_scan:
            page_a.click("#scanBtn")
        assert ok_scan.value.status == 200
        page_a.wait_for_selector("#scanReviewPanel:not(.hidden)", timeout=5000)
        assert page_a.locator("#scanReviewItems .scan-item-card").count() == 2

        page_a.click("#cancelScanBtn")
        page_a.wait_for_selector("#scanReviewPanel", state="hidden", timeout=5000)
        assert _read_db_counts(db_path)["food_log"] == counts_before_scan["food_log"]

        # Valid scan -> edit portion -> remove/add item -> rapid confirm sends 1 request with confirmation_id
        page_a.set_input_files("#foodImage", str(img_path))
        page_a.click("#scanBtn")
        page_a.wait_for_selector("#scanReviewPanel:not(.hidden)", timeout=5000)
        first_portion = page_a.locator("#scanReviewItems .scan-item-card").first.locator("input[type='number']").first
        first_portion.fill("140")
        first_portion.dispatch_event("input")

        # Add extra item then remove it to test dynamic list actions
        page_a.click("#addScanItemBtn")
        assert page_a.locator("#scanReviewItems .scan-item-card").count() == 3
        page_a.locator("#scanReviewItems .scan-item-card").nth(2).locator("button:has-text('Remove')").click()
        assert page_a.locator("#scanReviewItems .scan-item-card").count() == 2

        scan_req_counter = []
        page_a.route(
            "**/api/nutrition/log-meal",
            lambda route: (scan_req_counter.append(route.request.post_data_json), time.sleep(0.3), route.continue_())
            if route.request.method == "POST"
            else route.continue_(),
        )
        scan_disabled = page_a.evaluate(
            """() => {
                const btn = document.getElementById('confirmScanBtn');
                btn.click();
                const d = btn.disabled;
                btn.click();
                return d;
            }"""
        )
        assert scan_disabled is True
        page_a.wait_for_selector("#scanReviewPanel", state="hidden", timeout=6000)
        page_a.unroute("**/api/nutrition/log-meal")
        assert len(scan_req_counter) == 1
        assert len(scan_req_counter[0]["confirmation_id"]) >= 8
        assert _read_db_counts(db_path)["food_log"] == counts_before_scan["food_log"] + 2

        # Atomic batch failure creates zero partial records
        assert _post_concurrent(
            "/api/nutrition/log-meal",
            {
                "confirmation_id": "stage6-atomic-fail-01",
                "items": [
                    {"food_id": food_obj.id, "portion_grams": 100},
                    {"food_name": "Negative Item", "calories": -10, "portion_grams": 100},
                ],
            },
        ) == 400
        assert _read_db_counts(db_path)["food_log"] == counts_before_scan["food_log"] + 2

        # ======================================================================
        # SCENARIO G: Weekly Nutrition Insights & Chart.js Fallback
        # ======================================================================
        with page_a.expect_response(lambda r: "/api/recommendation/weekly-insights" in r.url and "days=14" in r.url):
            page_a.select_option("#weeklyDaysSelect", "14")
        page_a.wait_for_timeout(200)
        wk_stats = page_a.inner_text("#weeklyStatsGrid")
        assert "2 / 14" in wk_stats  # Yesterday + Today recorded
        assert "1" in wk_stats
        assert page_a.evaluate("Array.isArray(window.__stage6Charts) && window.__stage6Charts.length > 0") is True
        assert len(page_a.inner_text("#weeklyNotesList").strip()) > 0

        # ======================================================================
        # SCENARIO H: AI Nutrition Assistant (Gemini, Fallback, Validation, 429, Errors)
        # ======================================================================
        counts_before_asst = _read_db_counts(db_path)

        # Empty & >300 chars rejected locally
        page_a.fill("#assistantQuestionInput", "   ")
        page_a.click("#assistantSubmitBtn")
        assert "Please enter a nutrition question" in page_a.inner_text("#assistantAlert")

        page_a.evaluate("const q = document.getElementById('assistantQuestionInput'); q.removeAttribute('maxlength'); q.value = 'z'.repeat(301);")
        page_a.click("#assistantSubmitBtn")
        assert "must not exceed 300" in page_a.inner_text("#assistantAlert")

        # Slow Gemini response verifies button disabled & duplicate submit prevention
        ai_behavior["assistant_mode"] = "slow"
        page_a.fill("#assistantQuestionInput", "Why is my protein intake low?")
        assert page_a.inner_text("#assistantCharCount") == "29 / 300"
        asst_btn_disabled = page_a.evaluate(
            """() => {
                const btn = document.getElementById('assistantSubmitBtn');
                btn.click();
                const d = btn.disabled;
                btn.click();
                return d;
            }"""
        )
        assert asst_btn_disabled is True
        page_a.wait_for_selector("#assistantResponseBox:not(.hidden)", timeout=5000)
        assert page_a.inner_text("#assistantModeBadge") == "Gemini AI"
        assert "Mock Gemini Summary" in page_a.inner_text("#assistantAnswer")
        assert _read_db_counts(db_path)["food_log"] == counts_before_asst["food_log"]

        # Deterministic fallback when Gemini errors
        ai_behavior["assistant_mode"] = "error"
        page_a.fill("#assistantQuestionInput", "Explain today.")
        with page_a.expect_response(lambda r: "/api/recommendation/assistant" in r.url) as fb_r:
            page_a.click("#assistantSubmitBtn")
        assert fb_r.value.status == 200
        page_a.wait_for_timeout(200)
        assert page_a.inner_text("#assistantModeBadge") == "Calculator Fallback"

        # Rate limit reached after 5 requests (ASSISTANT_RATE_LIMIT_PER_MIN=5)
        for idx in range(3):
            page_a.fill("#assistantQuestionInput", f"Quota check {idx}")
            with page_a.expect_response(lambda r: "/api/recommendation/assistant" in r.url) as q_r:
                page_a.click("#assistantSubmitBtn")
            assert q_r.value.status == 200

        # 6th request -> 429 with Retry-After displayed cleanly
        page_a.fill("#assistantQuestionInput", "Trigger 429")
        with page_a.expect_response(lambda r: "/api/recommendation/assistant" in r.url) as lim_r:
            page_a.click("#assistantSubmitBtn")
        assert lim_r.value.status == 429
        assert "wait" in page_a.inner_text("#assistantAlert").lower()
        assert "second(s)" in page_a.inner_text("#assistantAlert").lower()

        # ======================================================================
        # SCENARIO I: Cross-User Isolation
        # ======================================================================
        ctx_b = browser.new_context(viewport={"width": 1280, "height": 900})
        page_b = ctx_b.new_page()
        page_b.route("https://**/*", lambda r: _stub_chart_if_needed(r, allow_chart=False))
        page_b.on("pageerror", track_page_error)
        page_b.on("response", track_response)

        _register_and_complete_profile_via_ui(
            page_b, base_url, "Stage6 User B", "stage6_b@example.com", weight="95"
        )
        # Verify page did NOT crash even with Chart.js aborted above (Scenario G offline check!)
        page_b.wait_for_selector("#analysisNutrientGrid .analysis-nutrient-card", timeout=8000)

        # User B creates a custom protein-dense food and logs a secret entry
        secret_custom_b = page_b.evaluate(
            """async () => {
                const csrf = (await (await fetch('/api/auth/csrf-token')).json()).csrf_token;
                const cf = await (await fetch('/api/foods/custom', {
                    method: 'POST',
                    headers: {'Content-Type': 'application/json', 'X-CSRF-Token': csrf},
                    body: JSON.stringify({
                        name: 'User B Top Secret Shake', category: 'beverages',
                        calories_per_100g: 120, protein_per_100g: 29, carbs_per_100g: 2, fat_per_100g: 0.5
                    })
                })).json();
                await fetch('/api/nutrition/log', {
                    method: 'POST',
                    headers: {'Content-Type': 'application/json', 'X-CSRF-Token': csrf},
                    body: JSON.stringify({
                        food_name: 'User B Secret Ribeye', calories: 950, protein: 60, carbs: 0, fat: 70, meal_type: 'dinner'
                    })
                });
                return cf.food;
            }"""
        )

        # User B has independent rate limit bucket even though User A hit 429
        page_b.fill("#assistantQuestionInput", "My status check?")
        with page_b.expect_response(lambda r: "/api/recommendation/assistant" in r.url) as b_asst:
            page_b.click("#assistantSubmitBtn")
        assert b_asst.value.status == 200

        # Switch back to User A: User B's custom food and logs MUST NEVER appear or be accessible
        isolation_check = page_a.evaluate(
            """async (secretFoodId) => {
                const csrf = (await (await fetch('/api/auth/csrf-token')).json()).csrf_token;
                const recText = await (await fetch('/api/recommendation/foods?limit=10')).text();
                const anaText = await (await fetch('/api/recommendation/analysis')).text();
                const wkText = await (await fetch('/api/recommendation/weekly-insights')).text();
                const logsText = await (await fetch('/api/nutrition/logs')).text();
                const customAccess = await fetch(`/api/foods/${secretFoodId}`);
                const crossLog = await fetch('/api/nutrition/log', {
                    method: 'POST',
                    headers: {'Content-Type': 'application/json', 'X-CSRF-Token': csrf},
                    body: JSON.stringify({food_id: secretFoodId, quantity: 100, unit: 'g'})
                });
                const asstSpoof = await fetch('/api/recommendation/assistant', {
                    method: 'POST',
                    headers: {'Content-Type': 'application/json', 'X-CSRF-Token': csrf},
                    body: JSON.stringify({question: 'Spoof', user_id: 2})
                });
                return {
                    hasSecretFoodInRec: recText.includes('User B Top Secret Shake'),
                    hasSecretLogInLogs: logsText.includes('User B Secret Ribeye'),
                    hasSecretInWeekly: wkText.includes('User B Secret Ribeye'),
                    customGetStatus: customAccess.status,
                    crossLogStatus: crossLog.status,
                    asstSpoofStatus: asstSpoof.status,
                };
            }""",
            secret_custom_b["id"],
        )
        assert isolation_check["hasSecretFoodInRec"] is False
        assert isolation_check["hasSecretLogInLogs"] is False
        assert isolation_check["hasSecretInWeekly"] is False
        assert isolation_check["customGetStatus"] == 403
        assert isolation_check["crossLogStatus"] == 403
        assert isolation_check["asstSpoofStatus"] == 400

        # Final 401 expiry redirect check on User B via logging out & firing UI action
        with page_b.expect_response(lambda r: "/api/auth/logout" in r.url):
            page_b.click("#logoutBtn")
        page_b.wait_for_url("**/login**", timeout=5000)

        final_counts = _read_db_counts(db_path)
        assert final_counts["user"] == 2
        assert final_counts["food"] == 27  # 26 seeded + 1 User B custom food
        assert final_counts["food_log"] >= 9
        assert page_errors == [], f"Uncaught page errors observed: {page_errors}"
        assert unexpected_5xx == [], f"Unexpected 5xx responses observed: {unexpected_5xx}"

        browser.close()
