"""WSGI entry point for gunicorn / waitress.

init_db() creates the schema and seeds the catalogue automatically when the
products table is empty, so a fresh Postgres instance fills itself on boot.
"""
from app import app, init_db

init_db()

application = app
