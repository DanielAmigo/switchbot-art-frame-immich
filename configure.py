"""Read credentials locally without echo or command-line arguments."""

import getpass
import os
import tempfile
from pathlib import Path

path = Path(__file__).resolve().with_name(".env")
values = dict(
    line.split("=", 1)
    for line in path.read_text().splitlines()
    if "=" in line and not line.startswith("#")
)
for key, label in [
    ("HA_TOKEN", "HA long-lived access token (administrator)"),
    ("IMMICH_KEY", "Immich API key"),
    ("MQTT_USER", "Mosquitto username"),
    ("MQTT_PASSWORD", "Mosquitto password"),
]:
    value = getpass.getpass(label + " (Enter keeps the current value): ")
    if value:
        if "'" in value or "\\" in value:
            raise SystemExit(
                "For values containing single quotes or backslashes edit .env directly"
            )
        values[key] = "'" + value + "'"
with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as f:
    for key, value in values.items():
        f.write(key + "=" + value + "\n")
os.replace(f.name, path)
print("Configuration saved. Service not started.")
