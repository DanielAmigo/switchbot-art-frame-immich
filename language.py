"""English by default. Existing installations can keep Spanish dashboard labels."""

import json
import os
from pathlib import Path

TRANSLATIONS = (
    json.loads(Path(__file__).with_name("es.json").read_text())
    if os.getenv("UI_LANGUAGE") == "es"
    else {}
)


def tr(key, default=None):
    return TRANSLATIONS.get(key, key if default is None else default)
