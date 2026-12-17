"""One independent health check. Run once a minute with a user timer."""

import argparse
import json
import os
import sqlite3
import time
import urllib.request
from contextlib import closing
from datetime import datetime
from pathlib import Path
from uuid import UUID
from zoneinfo import ZoneInfo

from language import tr

ROOT = Path(__file__).resolve().parent / "state"
ENTITY = "sensor.immich_marcos_alerts"
UNKNOWN = {None, "unknown", "unavailable", ""}


def read_bridge():
    album = str(UUID(os.environ["IMMICH_ALBUM"]))
    with closing(sqlite3.connect((ROOT / "sync.db").as_uri() + "?mode=ro", uri=True)) as db:
        return {key[len(album):]: json.loads(value) for key, value in db.execute(
            "SELECT key,data FROM records WHERE key IN (?,?,?)",
            [album + k for k in ("health", "settings", "studio")])}


def evaluate(store, bridge, states, now, config):
    """Update timers only for observed conditions. Unknown data never closes an incident."""
    issues = store.setdefault("issues", {})
    clocks = store.setdefault("clocks", {})

    def check(key, failed, message, delay=0, level=1):
        issue = issues.setdefault(key, {})
        if failed:
            since = issue.setdefault("since", now)
            if now - since >= delay:
                issue.update(level=level, text=message)
        else:
            issue.pop("since", None)
            issue["level"] = 0

    def entity(key):
        return states.get(config.get(key), {}) if states is not None else {}

    def missing(key):
        return entity(key).get("state") in UNKNOWN

    health = bridge.get("health", {})
    cfg = bridge.get("settings", {})
    heartbeat = health.get("heartbeat")
    check("bridge", not heartbeat or now - heartbeat >= 600,
          tr("Bridge heartbeat missing for 10 minutes"), 0 if heartbeat else 600, 2)
    check("ha", states is None, tr("Home Assistant unreachable"), 600, 2)
    if heartbeat and now - heartbeat < 600:
        check("sync", health.get("sync_errors", 0) >= 2,
              tr("Two or more sync failures") + " · " + health.get("sync_status", ""))
        completed = health.get("completed", 0)
        check("stalled", now - completed > int(config.get("INTERVAL_SECONDS", 900)) + 600,
              tr("Sync has stopped progressing"), 0 if completed else 600, 2)
        if "studio" in bridge:
            check("studio", bridge["studio"]["account_error"], tr("Check Studio account"), level=2)
        for n in ("20", "82"):
            failure = health.get("delivery", {}).get(n)
            for code, text in (("storage", "Cannot free a slot"),
                               ("account", "Check SwitchBot account in Art Frame Tools"),
                               ("delivery", "Photo delivery failed")):
                check(code + n, failure == code, tr("Frame") + " " + n + " · " + tr(text),
                      level=1 if code == "delivery" else 2)

    if states is None:
        return
    if config.get("ALERT_PROXY"):
        check("proxy", missing("ALERT_PROXY"), tr("ESP32 offline for 15 minutes"), 900)
    if not issues["bridge"].get("level"):
        check("mqtt", states.get("sensor.immich_marcos_result", {}).get("state") in UNKNOWN,
              tr("Bridge unavailable in Home Assistant"), 600, 2)
    for n in ("20", "82"):
        title = tr("Frame") + " " + n + " · "
        sensor, battery = "ALERT_BLE_" + n, "ALERT_BATTERY_" + n
        if config.get(battery) and not missing(battery):
            try:
                percent = float(entity(battery)["state"])
            except (ValueError, TypeError):
                percent = -1
            if 0 <= percent <= 100:
                check("battery" + n, percent <= 20,
                      title + tr("Battery") + f" {percent:g}%", level=2 if percent <= 10 else 1)
        if not config.get(sensor):
            continue
        if not config.get("ALERT_PROXY") or not missing("ALERT_PROXY"):
            check("ble" + n, missing(sensor), title + tr("Bluetooth unavailable for 30 minutes"), 1800)
        active = (cfg.get("enabled") == "ON" and cfg.get("vacation") != "ON"
                  and cfg.get("pause" + n) != "ON")
        if not active:
            clocks.pop(n, None)
            check("stale" + n, False, "")
        elif not missing(sensor):
            index = entity(sensor).get("attributes", {}).get("current_image_id")
            if index is not None:
                if clocks.get(n, {}).get("id") != index:
                    clocks[n] = {"id": index, "since": now}
                check("stale" + n, now - clocks[n]["since"] >= 86400,
                      title + tr("Same photo for 24 hours with rotation enabled"))


def notifications(store, quiet):
    for key, issue in store["issues"].items():
        level, sent = issue.get("level", 0), issue.get("sent", 0)
        if level and level > sent and (not quiet or level == 2):
            yield key, level, ("🔴 " if level == 2 else "🟠 ") + issue["text"]
        elif sent and not level and not quiet:
            yield key, 0, "🟢 " + tr("Resolved") + " · " + issue["sent_text"]


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def api(url, data=None, token=None):
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = "Bearer " + token
    body = json.dumps(data).encode() if data is not None else None
    request = urllib.request.Request(url, data=body, headers=headers)
    with urllib.request.build_opener(NoRedirect).open(request, timeout=12) as response:
        return json.load(response)


def telegram(message, silent=False):
    target = os.environ["TELEGRAM_CHAT_ID"]
    if not target.isdigit():
        raise ValueError("A private chat is required")
    result = api("https://api.telegram.org/bot" + os.environ["TELEGRAM_BOT_TOKEN"] + "/sendMessage",
                 {"chat_id": target, "text": tr("Immich frames") + "\n" + message,
                  "disable_notification": silent})
    if not result.get("ok") or str(result["result"]["chat"]["id"]) != target:
        raise RuntimeError("Telegram did not confirm delivery")


def save(store):
    path = ROOT / "incidents.json"
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(store))
    temp.replace(path)


def run(dry=False):
    now = int(time.time())
    path = ROOT / "incidents.json"
    store = json.loads(path.read_text()) if path.exists() else {}
    endpoint = os.environ["HA_URL"].rstrip("/") + "/api/states"
    token = os.environ["HA_TOKEN"]
    try:
        states = {s["entity_id"]: s for s in api(endpoint, token=token)}
    except Exception:
        states = None
    try:
        bridge = read_bridge()
    except (sqlite3.Error, OSError):
        bridge = {}
    evaluate(store, bridge, states, now, os.environ)
    hour = datetime.fromtimestamp(now, ZoneInfo(os.getenv("TZ", "Europe/Madrid"))).hour
    quiet = hour >= 23 or hour < 8
    active = [i["text"] for i in store["issues"].values() if i.get("level")]
    if dry:
        print("HA reachable", states is not None, "heartbeat", bool(bridge.get("health")),
              "active", active, "notifications due", len(list(notifications(store, quiet))))
        return
    save(store)
    failed = False
    if os.getenv("ALERT_TELEGRAM") == "true":
        for key, level, message in notifications(store, quiet):
            try:
                telegram(message)
            except Exception:
                failed = True
                print("Telegram delivery unconfirmed")
                break
            issue = store["issues"][key]
            issue.update(sent=level, sent_text=issue["text"])
            save(store)
    if failed:
        active.append(tr("Telegram delivery unconfirmed"))
    if states is not None:
        attrs = {"friendly_name": tr("Active alerts"), "icon": "mdi:bell-alert-outline",
                 "messages": active, "checked": now}
        api(endpoint + "/" + ENTITY, {"state": str(len(active)), "attributes": attrs}, token)


if __name__ == "__main__":
    os.umask(0o077)
    parser = argparse.ArgumentParser()
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--dry-run", action="store_true")
    group.add_argument("--test", action="store_true")
    args = parser.parse_args()
    try:
        if args.test:
            telegram(tr("Test message. Frame monitoring is connected."), silent=True)
            print("Telegram confirmed the test message")
        else:
            run(args.dry_run)
    except Exception as exc:
        # HTTP exceptions can include a bot token in the URL.
        print("Monitor failed", type(exc).__name__)
        raise SystemExit(1) from None
