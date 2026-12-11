"""Phase 6 automated tests for image validation, Gemini food recognition, catalogue matching, and review workflow."""

import io
from PIL import Image
import pytest

from backend.app import create_app
from backend.database.models import Food, FoodLog
from backend.routes import food as food_route_module
from backend.utils.gemini_client import (
    GeminiConfigError,
    GeminiRateLimitError,
    GeminiServiceError,
    GeminiTimeoutError,
)


def _make_image_bytes(fmt: str = "PNG", size=(64, 64), color=(120, 200, 140)) -> bytes:
    buf = io.BytesIO()
    img = Image.new("RGB", size, color)
    img.save(buf, format=fmt)
    return buf.getvalue()


@pytest.fixture
def app(tmp_path):
    db_file = tmp_path / "phase6_test.db"
    return create_app(
        {
            "TESTING": True,
            "SECRET_KEY": "test-secret-key-phase6-32bytes-min",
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


def test_unauthenticated_and_csrf_guards_on_recognize(client):
    # Without CSRF or auth
    csrf_anon = _get_csrf(client)
    # 1. Unauthenticated recognition request returns 401
    resp = client.post(
        "/api/food/recognize",
        headers={"X-CSRF-Token": csrf_anon},
        data={"image": (io.BytesIO(_make_image_bytes("PNG")), "meal.png")},
        content_type="multipart/form-data",
    )
    assert resp.status_code == 401

    # 17. CSRF protection works on authenticated request
    _register_and_login(client, "CSRF Scanner", "csrf6@example.com")
    no_csrf = client.post(
        "/api/food/recognize",
        data={"image": (io.BytesIO(_make_image_bytes("PNG")), "meal.png")},
        content_type="multipart/form-data",
    )
    assert no_csrf.status_code == 403


def test_image_validation_rejects_missing_empty_unsupported_corrupted_and_oversized(app, client):
    csrf, _ = _register_and_login(client, "Img Validator", "imgval@example.com")

    # 2. Missing image rejected
    assert client.post("/api/food/recognize", headers={"X-CSRF-Token": csrf}, data={}).status_code == 400
    assert (
        client.post(
            "/api/food/recognize",
            headers={"X-CSRF-Token": csrf},
            data={"image": (io.BytesIO(b""), "empty.jpg")},
            content_type="multipart/form-data",
        ).status_code
        == 400
    )

    # 3. Unsupported format (GIF disguised as .jpg) rejected
    gif_bytes = _make_image_bytes("GIF")
    gif_resp = client.post(
        "/api/food/recognize",
        headers={"X-CSRF-Token": csrf},
        data={"image": (io.BytesIO(gif_bytes), "fake.jpg")},
        content_type="multipart/form-data",
    )
    assert gif_resp.status_code == 400
    assert "unsupported" in gif_resp.get_json()["error"].lower()

    # 5. Invalid/corrupted content disguised as .png rejected
    corrupt_resp = client.post(
        "/api/food/recognize",
        headers={"X-CSRF-Token": csrf},
        data={"image": (io.BytesIO(b"not actually an image <script>alert(1)</script>"), "evil.png")},
        content_type="multipart/form-data",
    )
    assert corrupt_resp.status_code == 400

    # 4. Oversized image (> limit) rejected with 413
    app.config["MAX_IMAGE_UPLOAD_BYTES"] = 512
    big_png = _make_image_bytes("PNG", size=(256, 256))
    assert len(big_png) > 512
    big_resp = client.post(
        "/api/food/recognize",
        headers={"X-CSRF-Token": csrf},
        data={"image": (io.BytesIO(big_png), "huge.png")},
        content_type="multipart/form-data",
    )
    assert big_resp.status_code == 413


@pytest.mark.parametrize("img_fmt,ext,expected_mime", [
    ("JPEG", "jpg", "image/jpeg"),
    ("PNG", "png", "image/png"),
    ("WEBP", "webp", "image/webp"),
])
def test_valid_images_reach_recognizer_with_canonical_mime(monkeypatch, client, img_fmt, ext, expected_mime):
    csrf, _ = _register_and_login(client, "Format Tester", f"fmt_{ext}@example.com")
    seen = {}

    def fake_recognize(image_data, content_type):
        seen["size"] = len(image_data)
        seen["mime"] = content_type
        return {
            "is_food": True,
            "multiple_foods_detected": False,
            "overall_confidence": 0.9,
            "uncertainty_reason": "",
            "limitations": [],
            "items": [
                {
                    "food_name": "Banana",
                    "alternative_names": [],
                    "category": "fruits",
                    "estimated_portion_grams": 100,
                    "calories": 95,
                    "protein": 1.0,
                    "carbs": 23.0,
                    "fat": 0.3,
                    "confidence": 0.9,
                }
            ],
        }

    monkeypatch.setattr(food_route_module.recognizer, "recognize_image_data", fake_recognize)

    resp = client.post(
        "/api/food/recognize",
        headers={"X-CSRF-Token": csrf},
        data={"image": (io.BytesIO(_make_image_bytes(img_fmt)), f"meal.{ext}")},
        content_type="multipart/form-data",
    )
    assert resp.status_code == 200
    assert seen["mime"] == expected_mime
    assert seen["size"] > 0


@pytest.mark.parametrize("exc_cls,expected_status", [
    (GeminiConfigError, 503),
    (GeminiRateLimitError, 429),
    (GeminiTimeoutError, 504),
    (GeminiServiceError, 502),
])
def test_gemini_failures_handled_safely(monkeypatch, client, exc_cls, expected_status):
    csrf, _ = _register_and_login(client, "Err Tester", f"err_{expected_status}@example.com")

    def raise_err(image_data, content_type):
        raise exc_cls("Safe provider message without secret key")

    monkeypatch.setattr(food_route_module.recognizer, "recognize_image_data", raise_err)

    resp = client.post(
        "/api/food/recognize",
        headers={"X-CSRF-Token": csrf},
        data={"image": (io.BytesIO(_make_image_bytes("PNG")), "meal.png")},
        content_type="multipart/form-data",
    )
    assert resp.status_code == expected_status
    assert "error" in resp.get_json()


@pytest.mark.parametrize("bad_payload", [
    "not a dict",
    {"unexpected": "schema"},
    {"is_food": True, "items": "not-a-list"},
    {"is_food": True, "overall_confidence": 0.8, "items": [{"food_name": "Rice", "estimated_portion_grams": 100, "calories": -50, "protein": 2, "carbs": 20, "fat": 1}]},
    {"is_food": True, "overall_confidence": 0.8, "items": [{"food_name": "Rice", "estimated_portion_grams": -10, "calories": 100, "protein": 2, "carbs": 20, "fat": 1}]},
    {"is_food": True, "overall_confidence": 0.8, "items": [{"food_name": "Rice", "estimated_portion_grams": 100, "calories": "hundred", "protein": 2, "carbs": 20, "fat": 1}]},
])
def test_malformed_or_invalid_nutrient_gemini_outputs_rejected(monkeypatch, client, bad_payload):
    csrf, _ = _register_and_login(client, "Bad AI", "badai@example.com")
    monkeypatch.setattr(food_route_module.recognizer, "recognize_image_data", lambda d, c: bad_payload)

    resp = client.post(
        "/api/food/recognize",
        headers={"X-CSRF-Token": csrf},
        data={"image": (io.BytesIO(_make_image_bytes("JPEG")), "meal.jpg")},
        content_type="multipart/form-data",
    )
    assert resp.status_code == 502


def test_uncertain_recognition_represented_honestly_without_inventing_nutrition(monkeypatch, client):
    csrf, _ = _register_and_login(client, "Uncertain User", "uncertain@example.com")

    monkeypatch.setattr(
        food_route_module.recognizer,
        "recognize_image_data",
        lambda d, c: {
            "is_food": False,
            "multiple_foods_detected": False,
            "overall_confidence": 0.1,
            "uncertainty_reason": "Image appears to show an empty desk rather than food.",
            "limitations": ["No meal visible."],
            "items": [],
        },
    )

    resp = client.post(
        "/api/food/recognize",
        headers={"X-CSRF-Token": csrf},
        data={"image": (io.BytesIO(_make_image_bytes("PNG")), "desk.png")},
        content_type="multipart/form-data",
    )
    assert resp.status_code == 200
    body = resp.get_json()
    assert body["recognized"] is False
    assert body["uncertain"] is True
    assert body["items"] == []
    assert body["saved"] is False
    assert "empty desk" in body["uncertainty_reason"].lower()


def test_recognition_never_auto_logs_cancel_creates_none_confirm_creates_one(monkeypatch, app, client):
    csrf, _ = _register_and_login(client, "Confirm User", "confirm6@example.com")

    # Gemini returns Dosa at 200g; catalogue Dosa (Plain) has 168 kcal/100g -> 336 kcal via food_service
    monkeypatch.setattr(
        food_route_module.recognizer,
        "recognize_image_data",
        lambda d, c: {
            "is_food": True,
            "multiple_foods_detected": False,
            "overall_confidence": 0.85,
            "uncertainty_reason": "",
            "limitations": ["Oil/ghee amounts cannot be determined from photo."],
            "items": [
                {
                    "food_name": "Dosa",
                    "alternative_names": ["Plain Dosa"],
                    "category": "indian_breakfast",
                    "estimated_portion_grams": 200,
                    "calories": 999,  # Should be superseded by catalogue per-100g * 200g = 336 kcal
                    "protein": 1,
                    "carbs": 1,
                    "fat": 1,
                    "confidence": 0.85,
                }
            ],
        },
    )

    rec_resp = client.post(
        "/api/food/recognize",
        headers={"X-CSRF-Token": csrf},
        data={"image": (io.BytesIO(_make_image_bytes("JPEG")), "dosa.jpg")},
        content_type="multipart/form-data",
    )
    assert rec_resp.status_code == 200
    data = rec_resp.get_json()
    assert data["saved"] is False
    assert len(data["items"]) == 1

    item = data["items"][0]
    assert item["matched_food"] is not None
    assert item["matched_food"]["name"] == "Dosa (Plain)"
    assert item["data_quality"] == "approximate_estimate"
    assert item["calories"] == pytest.approx(336.0)

    # 11 & 12. Recognition alone / cancelling review creates zero FoodLogs
    with app.app_context():
        assert FoodLog.query.count() == 0

    # 13. Explicit confirmation creates exactly one FoodLog
    save_resp = client.post(
        "/api/nutrition/log",
        headers={"X-CSRF-Token": csrf},
        json={
            "food_id": item["matched_food"]["id"],
            "portion_grams": item["portion_grams"],
            "meal_type": "breakfast",
            "date": "2026-03-12",
        },
    )
    assert save_resp.status_code == 201
    with app.app_context():
        logs = FoodLog.query.all()
        assert len(logs) == 1
        assert logs[0].calories == pytest.approx(336.0)
        assert logs[0].meal_type == "breakfast"


def test_multiple_foods_detected_and_custom_food_isolation_and_no_global_ai_mutation(monkeypatch, app):
    client_a = app.test_client()
    client_b = app.test_client()

    csrf_a, _ = _register_and_login(client_a, "User A", "multi_a@example.com")
    csrf_b, _ = _register_and_login(client_b, "User B", "multi_b@example.com")

    # User A creates a custom food "Special Millet Khichdi"
    client_a.post(
        "/api/foods/custom",
        headers={"X-CSRF-Token": csrf_a},
        json={
            "name": "Special Millet Khichdi",
            "category": "rice_and_grains",
            "calories_per_100g": 120,
            "protein_per_100g": 5,
            "carbs_per_100g": 20,
            "fat_per_100g": 2,
        },
    )

    with app.app_context():
        initial_food_count = Food.query.count()

    monkeypatch.setattr(
        food_route_module.recognizer,
        "recognize_image_data",
        lambda d, c: {
            "is_food": True,
            "multiple_foods_detected": True,
            "overall_confidence": 0.82,
            "uncertainty_reason": "",
            "limitations": [],
            "items": [
                {
                    "food_name": "Idli",
                    "alternative_names": [],
                    "category": "indian_breakfast",
                    "estimated_portion_grams": 150,
                    "calories": 200,
                    "protein": 5,
                    "carbs": 40,
                    "fat": 1,
                    "confidence": 0.9,
                },
                {
                    "food_name": "Special Millet Khichdi",
                    "alternative_names": [],
                    "category": "rice_and_grains",
                    "estimated_portion_grams": 200,
                    "calories": 300,
                    "protein": 8,
                    "carbs": 50,
                    "fat": 5,
                    "confidence": 0.78,
                },
                {
                    "food_name": "Mystery Spicy Chutney",
                    "alternative_names": [],
                    "category": "other_foods",
                    "estimated_portion_grams": 40,
                    "calories": 80,
                    "protein": 1,
                    "carbs": 6,
                    "fat": 5,
                    "confidence": 0.55,
                },
            ],
        },
    )

    # User A sees Idli (catalogue), Special Millet Khichdi (A's custom food), and Mystery Spicy Chutney (AI estimate)
    resp_a = client_a.post(
        "/api/food/recognize",
        headers={"X-CSRF-Token": csrf_a},
        data={"image": (io.BytesIO(_make_image_bytes("PNG")), "thali.png")},
        content_type="multipart/form-data",
    ).get_json()
    assert resp_a["multiple_foods_detected"] is True
    assert len(resp_a["items"]) == 3
    assert resp_a["items"][0]["nutrition_source"] == "catalogue"
    assert resp_a["items"][1]["nutrition_source"] == "custom_food"
    assert resp_a["items"][2]["nutrition_source"] == "ai_estimate"
    assert resp_a["items"][2]["data_quality"] == "ai_estimate"

    # 16. Cross-user isolation: User B must NOT match User A's custom food!
    resp_b = client_b.post(
        "/api/food/recognize",
        headers={"X-CSRF-Token": csrf_b},
        data={"image": (io.BytesIO(_make_image_bytes("PNG")), "thali.png")},
        content_type="multipart/form-data",
    ).get_json()
    assert resp_b["items"][1]["nutrition_source"] == "ai_estimate"
    assert resp_b["items"][1]["matched_food"] is None

    # AI-estimated items are NEVER silently added to the Food catalogue
    with app.app_context():
        assert Food.query.count() == initial_food_count
