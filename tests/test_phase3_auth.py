"""Phase 3 automated authentication, authorization, and security tests (isolated tmp DBs)."""

import sqlite3
import pytest
from werkzeug.security import check_password_hash

from backend.app import create_app
from backend.database.models import FoodLog, User, db


@pytest.fixture
def app(tmp_path):
    db_file = tmp_path / "phase3_test.db"
    app = create_app(
        {
            "TESTING": True,
            "SECRET_KEY": "test-secret-key-phase3-32bytes-min",
            "SQLALCHEMY_DATABASE_URI": f"sqlite:///{db_file.as_posix()}",
        }
    )
    return app


@pytest.fixture
def client(app):
    return app.test_client()


def _get_csrf(client) -> str:
    resp = client.get("/api/auth/csrf-token")
    assert resp.status_code == 200
    return resp.get_json()["csrf_token"]


def _register_user(client, full_name, email, password="StrongPass1", confirm_password=None, **extra):
    csrf = _get_csrf(client)
    payload = {
        "full_name": full_name,
        "email": email,
        "password": password,
        "confirm_password": confirm_password if confirm_password is not None else password,
        **extra,
    }
    return client.post("/api/auth/register", headers={"X-CSRF-Token": csrf}, json=payload)


def _login_user(client, email, password, remember_me=False):
    csrf = _get_csrf(client)
    resp = client.post(
        "/api/auth/login",
        headers={"X-CSRF-Token": csrf},
        json={"email": email, "password": password, "remember_me": remember_me},
    )
    new_csrf = (resp.get_json() or {}).get("csrf_token", csrf)
    return resp, new_csrf


# ---------------- REGISTRATION ----------------


def test_registration_success_and_password_hashing(app, client):
    resp = _register_user(client, "Alice Tester", "  Alice@Example.COM ", "StrongPass1")
    assert resp.status_code == 201
    data = resp.get_json()
    assert data["user"]["email"] == "alice@example.com"
    assert data["user"]["full_name"] == "Alice Tester"
    assert "password" not in data["user"]

    with app.app_context():
        user = User.query.filter_by(email="alice@example.com").first()
        assert user is not None
        assert user.password != "StrongPass1"
        assert check_password_hash(user.password, "StrongPass1")


def test_registration_rejects_duplicate_invalid_email_and_weak_password(client):
    assert _register_user(client, "Alice", "alice@example.com", "StrongPass1").status_code == 201

    # Case-insensitive duplicate rejection
    dup = _register_user(client, "Alice Two", "ALICE@example.com", "StrongPass1")
    assert dup.status_code == 409

    # Invalid email rejection
    bad_email = _register_user(client, "Bob", "not-an-email", "StrongPass1")
    assert bad_email.status_code == 400

    # Weak password rejections
    for weak in ["short1A", "alllowercase1", "ALLUPPERCASE1", "NoDigitsHere", "Password123"]:
        weak_resp = _register_user(client, "Bob", "bob@example.com", weak)
        assert weak_resp.status_code == 400

    # Password confirmation mismatch
    mismatch = _register_user(client, "Bob", "bob@example.com", "StrongPass1", "Different1")
    assert mismatch.status_code == 400


# ---------------- LOGIN & REMEMBER-ME ----------------


def test_login_success_and_generic_failures(client):
    _register_user(client, "Alice", "alice@example.com", "StrongPass1")

    wrong_pw, _ = _login_user(client, "alice@example.com", "WrongPass99")
    unknown_email, _ = _login_user(client, "nobody@example.com", "WrongPass99")

    assert wrong_pw.status_code == 401
    assert unknown_email.status_code == 401
    # Generic error message prevents account enumeration
    assert wrong_pw.get_json()["error"] == unknown_email.get_json()["error"]

    ok_resp, _ = _login_user(client, "ALICE@example.com", "StrongPass1")
    assert ok_resp.status_code == 200
    body = ok_resp.get_json()
    assert body["user"]["email"] == "alice@example.com"
    assert "password" not in body["user"]


def test_login_remember_me_cookie_behavior(app):
    c1 = app.test_client()
    _register_user(c1, "Alice", "alice@example.com", "StrongPass1")

    # Without remember_me: no remember_token cookie
    no_rem, _ = _login_user(c1, "alice@example.com", "StrongPass1", remember_me=False)
    assert no_rem.status_code == 200
    set_cookies_no_rem = "\n".join(no_rem.headers.getlist("Set-Cookie"))
    assert "remember_token=" not in set_cookies_no_rem

    # With remember_me=True: remember_token cookie is issued with HttpOnly + SameSite=Lax
    c2 = app.test_client()
    rem, _ = _login_user(c2, "alice@example.com", "StrongPass1", remember_me=True)
    assert rem.status_code == 200
    set_cookies_rem = rem.headers.getlist("Set-Cookie")
    remember_headers = [h for h in set_cookies_rem if h.startswith("remember_token=")]
    assert len(remember_headers) == 1
    assert "HttpOnly" in remember_headers[0]
    assert "SameSite=Lax" in remember_headers[0]

    # Simulate browser restart (clear session cookie, keep remember_token) -> still authenticated
    c2.delete_cookie("session")
    assert c2.get("/api/auth/profile").status_code == 200


# ---------------- LOGOUT ----------------


def test_logout_clears_session_and_blocks_subsequent_access(client):
    _register_user(client, "Alice", "alice@example.com", "StrongPass1")
    _, csrf = _login_user(client, "alice@example.com", "StrongPass1")
    assert client.get("/api/auth/profile").status_code == 200

    logout_resp = client.post("/api/auth/logout", headers={"X-CSRF-Token": csrf})
    assert logout_resp.status_code == 200

    assert client.get("/api/auth/profile").status_code == 401
    assert client.get("/api/nutrition/daily-summary").status_code == 401


# ---------------- PROFILE & PASSWORD CHANGE ----------------


def test_profile_retrieval_update_and_change_password(client):
    # Unauthenticated rejected
    assert client.get("/api/auth/profile").status_code == 401
    csrf_anon = _get_csrf(client)
    assert client.put("/api/auth/profile", headers={"X-CSRF-Token": csrf_anon}, json={"age": 30}).status_code == 401

    _register_user(client, "Alice", "alice@example.com", "StrongPass1")
    _, csrf = _login_user(client, "alice@example.com", "StrongPass1")

    prof = client.get("/api/auth/profile")
    assert prof.status_code == 200
    user_data = prof.get_json()["user"]
    assert user_data["email"] == "alice@example.com"
    assert "password" not in user_data

    # Valid profile update
    upd = client.put(
        "/api/auth/profile",
        headers={"X-CSRF-Token": csrf},
        json={
            "full_name": "Alice Updated",
            "age": 28,
            "height": 168.5,
            "weight": 62.0,
            "gender": "female",
            "activity_level": "moderately_active",
            "fitness_goal": "maintain",
        },
    )
    assert upd.status_code == 200
    assert upd.get_json()["user"]["full_name"] == "Alice Updated"
    assert upd.get_json()["user"]["age"] == 28

    # Invalid values rejected
    assert client.put("/api/auth/profile", headers={"X-CSRF-Token": csrf}, json={"age": 5}).status_code == 400
    assert client.put("/api/auth/profile", headers={"X-CSRF-Token": csrf}, json={"height": 500}).status_code == 400
    assert client.put("/api/auth/profile", headers={"X-CSRF-Token": csrf}, json={"weight": -10}).status_code == 400
    assert (
        client.put("/api/auth/profile", headers={"X-CSRF-Token": csrf}, json={"email": "hack@example.com"}).status_code
        == 400
    )

    # Change password requires current password
    bad_cpw = client.post(
        "/api/auth/change-password",
        headers={"X-CSRF-Token": csrf},
        json={
            "current_password": "WrongPassword1",
            "new_password": "NewStrongPass2",
            "confirm_password": "NewStrongPass2",
        },
    )
    assert bad_cpw.status_code == 401

    good_cpw = client.post(
        "/api/auth/change-password",
        headers={"X-CSRF-Token": csrf},
        json={
            "current_password": "StrongPass1",
            "new_password": "NewStrongPass2",
            "confirm_password": "NewStrongPass2",
        },
    )
    assert good_cpw.status_code == 200
    new_csrf = good_cpw.get_json()["csrf_token"]

    client.post("/api/auth/logout", headers={"X-CSRF-Token": new_csrf})
    old_login, _ = _login_user(client, "alice@example.com", "StrongPass1")
    assert old_login.status_code == 401
    new_login, _ = _login_user(client, "alice@example.com", "NewStrongPass2")
    assert new_login.status_code == 200


# ---------------- AUTHORIZATION & IDOR PREVENTION ----------------


def test_cross_user_idor_prevention(app):
    client_a = app.test_client()
    client_b = app.test_client()

    reg_a = _register_user(client_a, "User A", "usera@example.com", "StrongPass1")
    reg_b = _register_user(client_b, "User B", "userb@example.com", "StrongPass1")
    id_a = reg_a.get_json()["user"]["id"]
    id_b = reg_b.get_json()["user"]["id"]
    assert id_a != id_b

    # User B logs a meal
    _, csrf_b = _login_user(client_b, "userb@example.com", "StrongPass1")
    log_resp = client_b.post(
        "/api/nutrition/log",
        headers={"X-CSRF-Token": csrf_b},
        json={"food_name": "B Secret Meal", "calories": 450, "protein": 30, "carbs": 40, "fat": 15},
    )
    assert log_resp.status_code == 201
    log_b_id = log_resp.get_json()["log"]["id"]

    # User A logs in
    _, csrf_a = _login_user(client_a, "usera@example.com", "StrongPass1")

    # User A cannot access User B's logs, summary, goal recommendation, or advice via URL ID
    assert client_a.get(f"/api/nutrition/logs/{id_b}").status_code == 403
    assert client_a.get(f"/api/nutrition/daily-summary/{id_b}").status_code == 403
    assert client_a.get(f"/api/nutrition/ai-goal-recommendation/{id_b}").status_code == 403
    assert client_a.get(f"/api/recommendation/get-advice/{id_b}").status_code == 403

    # User A cannot log food on User B's behalf
    spoof_log = client_a.post(
        "/api/nutrition/log",
        headers={"X-CSRF-Token": csrf_a},
        json={"user_id": id_b, "food_name": "Injected Meal", "calories": 999},
    )
    assert spoof_log.status_code == 403

    # User A cannot modify User B's profile
    spoof_prof = client_a.put(
        "/api/auth/profile",
        headers={"X-CSRF-Token": csrf_a},
        json={"id": id_b, "full_name": "Hacked B"},
    )
    assert spoof_prof.status_code == 403

    # User A cannot delete User B's food log
    del_resp = client_a.delete(f"/api/nutrition/log/{log_b_id}", headers={"X-CSRF-Token": csrf_a})
    assert del_resp.status_code == 403

    with app.app_context():
        assert db.session.get(FoodLog, log_b_id) is not None
        assert db.session.get(User, id_b).name == "User B"


# ---------------- SECURITY: COOKIES, CSRF, MIGRATION ----------------


def test_csrf_protection_enforced_on_state_changing_requests(client):
    # Missing CSRF token on register & login
    assert client.post("/api/auth/register", json={"full_name": "X", "email": "x@x.com"}).status_code == 403
    assert client.post("/api/auth/login", json={"email": "x@x.com", "password": "123"}).status_code == 403

    # Invalid CSRF token rejected
    _get_csrf(client)
    assert (
        client.post(
            "/api/auth/login",
            headers={"X-CSRF-Token": "forged-token"},
            json={"email": "x@x.com", "password": "123"},
        ).status_code
        == 403
    )

    # Authenticated POST/PUT/DELETE without CSRF token rejected
    _register_user(client, "Alice", "alice@example.com", "StrongPass1")
    _login_user(client, "alice@example.com", "StrongPass1")
    assert client.post("/api/nutrition/log", json={"food_name": "Apple", "calories": 80}).status_code == 403
    assert client.put("/api/auth/profile", json={"age": 25}).status_code == 403
    assert client.delete("/api/nutrition/log/1").status_code == 403
    assert client.post("/api/auth/logout").status_code == 403


def test_session_cookie_security_attributes_in_dev_and_prod(tmp_path):
    prod_db = tmp_path / "prod_cookie.db"
    prod_app = create_app(
        {
            "APP_ENV": "production",
            "SECRET_KEY": "prod-strong-random-key-at-least-32-chars",
            "SQLALCHEMY_DATABASE_URI": f"sqlite:///{prod_db.as_posix()}",
        }
    )
    assert prod_app.config["SESSION_COOKIE_HTTPONLY"] is True
    assert prod_app.config["SESSION_COOKIE_SAMESITE"] == "Lax"
    assert prod_app.config["SESSION_COOKIE_SECURE"] is True
    assert prod_app.config["REMEMBER_COOKIE_HTTPONLY"] is True
    assert prod_app.config["REMEMBER_COOKIE_SAMESITE"] == "Lax"
    assert prod_app.config["REMEMBER_COOKIE_SECURE"] is True


def test_legacy_plaintext_and_invalid_placeholder_migration(tmp_path):
    """Verify startup migration hashes legacy plaintext passwords and locks invalid placeholders safely."""
    legacy_db = tmp_path / "legacy.db"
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
        INSERT INTO user (id, name, email, password) VALUES
            (1, 'Demo Placeholder', 'demo@example.com', 'pbkdf2:sha256:260000$somehash'),
            (2, 'Legacy Plaintext', 'Legacy@Example.com', 'LegacySecret1');
        INSERT INTO food_log (id, user_id, food_name, calories) VALUES (1, 1, 'Dosa', 168);
        """
    )
    conn.close()

    migrated_app = create_app(
        {
            "TESTING": True,
            "SQLALCHEMY_DATABASE_URI": f"sqlite:///{legacy_db.as_posix()}",
        }
    )
    with migrated_app.app_context():
        u1 = db.session.get(User, 1)
        u2 = db.session.get(User, 2)
        assert u1.password_reset_required is True
        assert u1.is_active is False
        assert u2.password_reset_required is False
        assert u2.email == "legacy@example.com"
        assert u2.password != "LegacySecret1"
        assert check_password_hash(u2.password, "LegacySecret1")
        assert db.session.get(FoodLog, 1).user_id == 1

    c = migrated_app.test_client()
    # Locked placeholder account cannot authenticate
    r1, _ = _login_user(c, "demo@example.com", "pbkdf2:sha256:260000$somehash")
    assert r1.status_code == 401
    # Migrated plaintext user can authenticate with original password
    r2, _ = _login_user(c, "legacy@example.com", "LegacySecret1")
    assert r2.status_code == 200
