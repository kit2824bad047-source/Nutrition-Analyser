"""Database seed script for creating the initial demo user if missing."""

import secrets
from werkzeug.security import generate_password_hash

from backend.app import create_app
from backend.database.models import User, db

app = create_app()
with app.app_context():
    user = db.session.get(User, 1)
    if not user:
        demo_user = User(
            id=1,
            name="Demo User",
            email="demo@example.com",
            password=generate_password_hash(secrets.token_urlsafe(32)),
            password_reset_required=True,
            age=25,
            weight=70,
            height=175,
            gender="male",
            activity_level="moderate",
            fitness_goal="maintain_weight",
        )
        db.session.add(demo_user)
        db.session.commit()
        print("Demo user created (password reset required before login).")
    else:
        print("Demo user already exists.")
