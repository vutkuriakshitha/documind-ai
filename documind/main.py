"""ASGI entry point: uvicorn documind.main:app"""

from .api import create_app

app = create_app()
