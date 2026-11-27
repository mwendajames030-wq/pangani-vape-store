"""WSGI entry point for gunicorn / waitress."""
import os

from app import app, init_db, seed_demo

init_db()

if os.environ.get("PANGA_SEED") == "1":
    seed_demo()

application = app
