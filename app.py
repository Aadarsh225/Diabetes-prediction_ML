"""Entry point. Development: python app.py   Production: waitress-serve --port=8000 app:app"""
import os

from glucosense import app
# Re-exported for tests and scripts.
from glucosense.assistant import CHAT_LIMIT_PER_HOUR  # noqa: F401
from glucosense.care import glucose_flag  # noqa: F401
from glucosense.core import MAX_FAILS, get_db  # noqa: F401
from glucosense.ml import MODEL_VERSION, explain_prediction, future_risk_forecast, to_frame  # noqa: F401

if __name__ == "__main__":
    app.run(debug=os.getenv("FLASK_DEBUG") == "1")
