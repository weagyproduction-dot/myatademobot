import json
import os
from pathlib import Path

from google.oauth2.service_account import Credentials

ENV_NAME = "GOOGLE_SERVICE_ACCOUNT_JSON"

SCOPES = ["https://www.googleapis.com/auth/spreadsheets"]


class CredsError(RuntimeError):
    pass


def get_credentials():
    raw = os.getenv(ENV_NAME, "").strip()
    if raw:
        source = f"переменная {ENV_NAME}"
    else:
        path = Path(__file__).resolve().parent / os.getenv("GOOGLE_CREDS_FILE", "service_account.json")
        if not path.is_file():
            raise CredsError(f"нет ключа, задайте переменную {ENV_NAME}")
        raw, source = path.read_text("utf-8"), f"файл {path.name}"
    try:
        return Credentials.from_service_account_info(json.loads(raw), scopes=SCOPES)
    except Exception:
        raise CredsError(f"{source}: ключ повреждён, нужен весь текст JSON-файла от {{ до }}") from None
