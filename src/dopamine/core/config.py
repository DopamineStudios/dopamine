from __future__ import annotations

import os
from pathlib import Path

from dotenv import load_dotenv

load_dotenv()

# Tokens
TOKEN = os.getenv("DISCORD_TOKEN")
TOPGG_TOKEN = os.getenv("TOPGG_TOKEN")
OVERRIDE_VOTEWALL = os.getenv("OVERRIDE_VOTEWALL", "True").lower() == "true"
LOGGING_DEBUG_MODE = os.getenv("LOGGING_DEBUG_MODE", "false").lower() == "true"
HEART_URL = os.getenv("HEART_URL", os.getenv("HEARTBEAT_URL", None))
HEARTBEAT_URL = HEART_URL
DBL_TOKEN = os.getenv("DBL_TOKEN", None)
TURSO_DATABASE_URL = os.getenv("TURSO_DATABASE_URL", None)
TURSO_AUTH_TOKEN = os.getenv("TURSO_AUTH_TOKEN", None)

# Base directory (project root)
BASE_DIR = Path(__file__).resolve().parent.parent.parent.parent

# Turso database path
TURSO_LOCAL_PATH = str(BASE_DIR / "databases" / os.getenv("TURSO_LOCAL_DB_NAME", "dopamine.db"))
DATABASES_DIR = BASE_DIR / "databases"

# Asset paths
MAX_PATH = BASE_DIR / "assets" / "MAXWITHSTRAPON.jpg"
FONT_PATH = BASE_DIR / "assets" / "max.ttf"
WELCOMECARD_PATH = BASE_DIR / "assets" / "welcomecard.png"
LEAVECARD_PATH = BASE_DIR / "assets" / "welcomecard.png"
BOLDFONT_PATH = BASE_DIR / "assets" / "Bold.ttf"
MEDIUMFONT_PATH = BASE_DIR / "assets" / "Medium.ttf"

# Top.gg settings
TOPGG_API_URL = "https://top.gg/api/bots/{bot_id}/check"

# Bot settings
COMMAND_PREFIX = "!!"
bot_version = "4.6.0"

# Emojis
BACK = os.getenv("BACK", os.getenv("BACK_EMOJI", None))
