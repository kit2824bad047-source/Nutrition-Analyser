"""Flask application factory and entry point."""

import os
from flask import Flask, jsonify, request, send_from_directory
from flask_cors import CORS
from flask_login import LoginManager

from backend.config import Config, FRONTEND_DIR, INSTANCE_DIR
from backend.utils.security import verify_csrf_token


def create_app(config_overrides: dict | None = None) -> Flask:
    """Create and configure the Flask application instance."""
    app = Flask(
        __name__,
        instance_path=str(INSTANCE_DIR),
        static_folder=str(FRONTEND_DIR),
        static_url_path="",
    )
    app.config.from_object(Config)
    if config_overrides:
        app.config.update(config_overrides)

    if str(app.config.get("APP_ENV", "")).lower() == "production":
        if not config_overrides or "SESSION_COOKIE_SECURE" not in config_overrides:
            app.config["SESSION_COOKIE_SECURE"] = True
        if not config_overrides or "REMEMBER_COOKIE_SECURE" not in config_overrides:
            app.config["REMEMBER_COOKIE_SECURE"] = True

    Config.validate(app.config)

    db_uri = app.config.get("SQLALCHEMY_DATABASE_URI", "")
    if db_uri.startswith("sqlite:///") and db_uri != "sqlite:///:memory:":
        INSTANCE_DIR.mkdir(parents=True, exist_ok=True)

    CORS(
        app,
        resources={r"/api/*": {"origins": app.config.get("CORS_ORIGINS", "*")}},
        supports_credentials=True,
    )

    from backend.database.migrations import run_safe_migrations
    from backend.database.models import User, db

    db.init_app(app)

    login_manager = LoginManager()
    login_manager.init_app(app)

    @login_manager.user_loader
    def load_user(user_id: str):
        try:
            uid = int(user_id)
        except (TypeError, ValueError):
            return None
        user = db.session.get(User, uid)
        if user and not user.is_active:
            return None
        return user

    @login_manager.unauthorized_handler
    def handle_unauthorized():
        return jsonify({"error": "Authentication required."}), 401

    @app.before_request
    def enforce_csrf_protection():
        if not app.config.get("CSRF_ENABLED", True):
            return None
        if request.method in {"POST", "PUT", "PATCH", "DELETE"} and request.path.startswith("/api/"):
            token = request.headers.get("X-CSRF-Token") or request.headers.get("X-CSRFToken")
            if not verify_csrf_token(token):
                return jsonify({"error": "CSRF token missing or invalid."}), 403
        return None

    with app.app_context():
        db.create_all()
        run_safe_migrations()

    from backend.routes.auth import auth_bp
    from backend.routes.food import food_bp
    from backend.routes.foods import foods_bp
    from backend.routes.nutrition import nutrition_bp
    from backend.routes.recommendation import recommendation_bp

    app.register_blueprint(auth_bp, url_prefix="/api/auth")
    app.register_blueprint(nutrition_bp, url_prefix="/api/nutrition")
    app.register_blueprint(recommendation_bp, url_prefix="/api/recommendation")
    app.register_blueprint(food_bp, url_prefix="/api/food")
    app.register_blueprint(foods_bp, url_prefix="/api/foods")

    @app.route("/api/health", methods=["GET"])
    def health_check():
        return jsonify({"status": "healthy", "message": "AI Nutrition Analyser API is running"}), 200

    @app.route("/", methods=["GET"])
    def serve_dashboard():
        return send_from_directory(str(FRONTEND_DIR), "index.html")

    @app.route("/login", methods=["GET"])
    def serve_login():
        return send_from_directory(str(FRONTEND_DIR), "login.html")

    @app.route("/register", methods=["GET"])
    def serve_register():
        return send_from_directory(str(FRONTEND_DIR), "register.html")

    @app.route("/profile", methods=["GET"])
    def serve_profile():
        return send_from_directory(str(FRONTEND_DIR), "profile.html")

    @app.errorhandler(404)
    def handle_not_found(exc):
        if request.path.startswith("/api/"):
            return jsonify({"error": "Endpoint not found."}), 404
        return exc

    @app.errorhandler(413)
    def handle_payload_too_large(exc):
        if request.path.startswith("/api/"):
            max_mb = round(app.config.get("MAX_IMAGE_UPLOAD_BYTES", 8 * 1024 * 1024) / (1024 * 1024), 1)
            return jsonify({"error": f"Uploaded file exceeds the maximum allowed size ({max_mb:g} MB)."}), 413
        return exc

    return app


if __name__ == "__main__":
    app = create_app()
    port = int(os.getenv("PORT", 5000))
    app.run(debug=app.config.get("DEBUG", False), port=port)
