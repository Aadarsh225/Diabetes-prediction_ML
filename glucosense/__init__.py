"""GlucoSense: diabetes risk screening and care.

Importing the package builds the Flask app and registers every route module.
"""
from .core import app  # noqa: F401
from . import admin, assistant, auth, care, doctor, lifestyle, screening, twofactor  # noqa: F401,E402  (registers routes)
