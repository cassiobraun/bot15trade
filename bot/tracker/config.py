import os
from dotenv import load_dotenv

load_dotenv()

GAMMA_EVENTS_URL = os.getenv("GAMMA_API_URL", "https://gamma-api.polymarket.com") + "/events"
CLOB_BOOK_URL = os.getenv("CLOB_API_URL", "https://clob.polymarket.com") + "/book"
DEFAULT_TIMEOUT_SECONDS = 10.0
DEFAULT_MAX_RETRIES = 4
DEFAULT_BACKOFF_SECONDS = 1.25
POLLING_INTERVAL = int(os.getenv("POLLING_INTERVAL", "3"))
DEBUG = os.getenv("DEBUG", "false").lower() == "true"
