"""WSGI entrypoint for Vercel, gunicorn and other production servers.

Vercel:    configured in pyproject.toml ([tool.vercel] entrypoint = "wsgi:app")
gunicorn:  gunicorn wsgi:app
"""
from app import create_app

app = create_app()
