import os
from dotenv import load_dotenv

load_dotenv()

BOT_TOKEN = os.environ["BOT_TOKEN"]
GIGACHAT_CREDENTIALS = os.environ["GIGACHAT_CREDENTIALS"]
TIMEZONE = os.getenv("TIMEZONE", "Europe/Moscow")
DB_PATH = "deadlines.sqlite3"
MODEL_NAME = "GigaChat-2"
CONFIDENCE_THRESHOLD = 0.7
