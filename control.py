"""Coordinate both frames without sending images on startup."""

import asyncio
import json
import os
import random
import ssl
import time
from copy import deepcopy
from datetime import datetime, timedelta
from pathlib import Path
from uuid import UUID
from zoneinfo import ZoneInfo

import aiohttp
import aiomqtt

from frame_storage import AccountUnavailable, Storage, StorageFailure
from language import tr
from sync import PartialSync, Store, bootstrap, destination, report, request, setting, sync, ws_call

ROOT = "immich_marcos"
FRAMES = ("20", "82")
ZONE = ZoneInfo(os.getenv("TZ", "Europe/Madrid"))
DEFAULTS = {
    "enabled": "OFF",
    "vacation": "OFF",
    "pause20": "OFF",
    "pause82": "OFF",
    "interval": "4",
    "start": "08",
    "end": "23",
    "stagger": "ON",
    "priority": "ON",
    "fit": tr("Fit"),
    "played": [],
    "known": [],
    "recent": [],
    "slots": {},
    "history": {},
}
SWITCHES = {
    "enabled": tr("Automatic rotation"),
    "vacation": tr("Away mode"),
    "pause20": tr("Pause 20"),
    "pause82": tr("Pause 82"),
    "stagger": tr("Stagger changes"),
    "priority": tr("Prefer new photos"),
}
HOURS = [f"{n:02}" for n in range(24)]
SELECTS = {
    "interval": (tr("Interval in hours"), ["2", "4", "6", "8", "12", "24"]),
    "start": (tr("Start hour"), HOURS),
    "end": (tr("Quiet hours start"), HOURS),
    "fit": (tr("Framing"), [tr("Fit"), tr("Fill")]),
}
SENSORS = {
    "total": tr("Immich photos"),
    "synced": tr("Synced"),
    "pending": tr("Pending"),
    "errors": tr("Errors"),
    "missing": tr("Pending removals"),
    "vertical": tr("Portrait"),
    "horizontal": tr("Landscape"),
    "square": tr("Square"),
    "offline": tr("Offline photos"),
    "result": tr("Sync status"),
    "last": tr("Last successful sync"),
    "due": tr("Next sync"),
    "next20": tr("Next change 20"),
    "next82": tr("Next change 82"),
    "action": tr("Last command"),
}
BUTTONS = {
    "sync": tr("Sync now"),
    "both": tr("Change both"),
    "next20": tr("Next 20"),
    "next82": tr("Next 82"),
    "prev20": tr("Previous 20"),
    "prev82": tr("Previous 82"),
}


def identify(info):
    result = {}
    for n in FRAMES:
        name = setting("FRAME_" + n)
        matches = [f for f in info["frames"] if f["info"]["name"] == name]
        if len(matches) != 1:
            raise RuntimeError(f"Check FRAME_{n}. Expected a unique match")
        result[n] = matches[0]
    if len({f["info"]["device_id"] for f in result.values()}) != 2:
        raise RuntimeError("Select two distinct frames")
    return result


def next_time(config, n, now):
    if any(config[k] == "ON" for k in ("vacation", "pause" + n)) or config["enabled"] != "ON":
        return None
    start, end = int(config["start"]), int(config["end"])
    step = int(config["interval"])
    offset = step // 2 if n == "82" and config["stagger"] == "ON" else 0
    for d in (-1, 0, 1, 2):
        day = (now + timedelta(days=d)).replace(hour=start, minute=0, second=0, microsecond=0)
        for h in range(offset, (end - start) % 24 or 24, step):
            slot = day + timedelta(hours=h)
            if (
                slot >= now.replace(second=0, microsecond=0)
                and config["slots"].get(n) != slot.isoformat()
            ):
                return slot
    return None


def choose(state, ids, n, current, previous):
    other = "82" if n == "20" else "20"
    history = state["history"]
    forbidden = {current.get(other), *history.get(other, [])[-1:]} if len(ids) > 1 else set()
    forbidden.add(state.get("retry", {}).get(other, {}).get("image"))
    pool = [i for i in ids if i not in forbidden]
    if not pool:
        return None
    if previous:
        return next(
            (i for i in reversed(history.get(n, [])[:-1]) if i in pool and i != current[n]), None
        )
    pool = [i for i in pool if i != current[n] and i not in history.get(n, [])[-1:]]
    if not pool:
        return None
    unseen = [i for i in pool if i not in state["played"]]
    if not unseen:
        state["played"] = list(set(ids) - set(pool))
        unseen = pool
    if state["priority"] == "ON":
        unseen = [i for i in unseen if i in state["recent"]] or unseen
    return random.choice(unseen)


def ble_entity(registry, device, key="local_images"):
    platform = "switchbot_art_frame" if key == "local_images" else "switchbot"
    wanted = device.lower().replace(":", "") + "-" + key
    found = [
        row["entity_id"]
        for row in registry
        if row["platform"] == platform
        and not row.get("disabled_by")
        and row.get("unique_id", "").lower().replace(":", "") == wanted
    ]
    return found[0] if len(found) == 1 else None


async def show_ble(client, ha, device, image, fit):
    registry = await ws_call(client, ha, "config/entity_registry/list")
    sensor = ble_entity(registry, device)
    if not sensor:
        raise RuntimeError("Bluetooth target missing or ambiguous")
    headers = {"Authorization": "Bearer " + setting("HA_TOKEN")}
    local = await request(client, "GET", ha + "/states/" + sensor, headers=headers)
    if local["state"] in ("unknown", "unavailable") or local["attributes"].get("free_slots", 0) < 1:
        raise RuntimeError("Bluetooth unavailable or frame full")
    raw, mime = await request(
        client,
        "GET",
        ha + "/artframe_studio/image/" + image + "/variant",
        headers=headers,
        params={"fit": fit, "frame": device},
        binary=True,
    )
    if mime != "image/jpeg" or not raw.startswith(b"\xff\xd8") or len(raw) > 650000:
        raise RuntimeError("Unexpected Studio image variant")
    form = aiohttp.FormData()
    form.add_field("entity_id", sensor)
    form.add_field("file", raw, filename="marco.jpg", content_type=mime)
    result = await request(
        client,
        "POST",
        ha + "/switchbot_art_frame/show_image",
        headers=headers,
        data=form,
        timeout=aiohttp.ClientTimeout(total=240),
    )
    if not result.get("image_id") or result.get("current_image_id") != result["image_id"]:
        raise RuntimeError("Frame did not confirm the selected image")


async def download_pending(client, ha, sensor, index):
    if not isinstance(index, int) or not 1 <= index <= 255:
        raise RuntimeError("Invalid download index")
    response = await request(
        client,
        "POST",
        ha + "/services/switchbot_art_frame/download_image?return_response",
        headers={"Authorization": "Bearer " + setting("HA_TOKEN")},
        json={"entity_id": sensor, "image_id": index, "show": True},
        timeout=aiohttp.ClientTimeout(total=210),
    )
    result = response["service_response"][sensor]
    if result.get("current_image_id") != index or index not in result.get("image_ids", []):
        raise RuntimeError("Frame did not confirm the requested image")


async def show_studio_ble(client, ha, device, image, fit, db, variant):
    registry = await ws_call(client, ha, "config/entity_registry/list")
    sensor = ble_entity(registry, device)
    if not sensor:
        raise RuntimeError("Bluetooth target missing or ambiguous")
    storage = Storage(client, ha, device, sensor, registry, db)
    before = await storage.prepare(image, variant)
    if before is None:
        await recheck(client, ha, device)
        return
    old = {e["album_id"] for e in before["entries"]}
    pending = [e for e in before["entries"] if not e["on_frame"] and e["created_by_api"]]
    if pending:
        if len(pending) != 1 or pending[0].get("image_id") != image:
            raise RuntimeError("Another download is pending on this frame")
        index = pending[0]["image_index"]
    else:
        if len(before["entries"]) >= before["capacity"]:
            raise StorageFailure("SwitchBot album full")
        sent = await ws_call(
            client, ha, "artframe_studio/send", targets=[device], image_ids=[image], fit=fit
        )
        (job,) = sent["deliveries"]
        if job["device_id"] != device or job["image_id"] != image:
            raise RuntimeError("Unexpected Studio delivery")
        for wait in (2, 3, 4, 5, 7, 10, 15):
            await asyncio.sleep(wait)
            entries = (await storage.album())["entries"]
            added = [e for e in entries if e["album_id"] not in old]
            if len(added) > 1:
                raise RuntimeError("Concurrent uploads. Download cancelled")
            if not added or not added[0].get("image_id"):
                continue
            entry = added[0]
            if not entry["created_by_api"] or entry["image_id"] != image:
                raise RuntimeError("Cloud image does not match the request")
            if entry["image_index"] in {e["image_index"] for e in before["entries"]}:
                raise RuntimeError("Reused index during upload")
            storage.remember(entry, variant)
            index = entry["image_index"]
            break
        else:
            raise RuntimeError("Studio has not identified the upload yet")
    await download_pending(client, ha, sensor, index)
    await recheck(client, ha, device)


async def recheck(client, ha, device):
    try:
        await ws_call(
            client, ha, "artframe_studio/frame/command", device_id=device, command="recheck"
        )
    except (RuntimeError, aiohttp.ClientError, TimeoutError) as exc:
        report(exc)


async def change(db, state, targets, previous=False):
    ha = setting("HA_URL").rstrip("/") + "/api"
    async with aiohttp.ClientSession() as client:
        info = await bootstrap(client, ha)
        frames = identify(info)
        ids = destination(info)["image_ids"]
        current = {n: f.get("current_image_id") for n, f in frames.items()}
        asleep = {f["device_id"] for f in info["sleep"]["frames"] if f["asleep"]}
        state["recent"] = [i for i in ids if i in state["recent"] or i not in state["known"]]
        state["known"] = ids
        sent = []
        studio_ble = os.getenv("FRAME_DELIVERY") == "studio_ble"
        use_ble = studio_ble or os.getenv("FRAME_DELIVERY") == "bluetooth"
        index_by_frame = {}
        if studio_ble:
            if info.get("app_connection") != "ok":
                raise RuntimeError("Check the linked app account in Studio")
            for n, f in frames.items():
                device = f["info"]["device_id"]
                sensor = ble_entity(
                    await ws_call(client, ha, "config/entity_registry/list"), device
                )
                if not sensor:
                    raise RuntimeError("Missing local images sensor")
                local = await request(
                    client,
                    "GET",
                    ha + "/states/" + sensor,
                    headers={"Authorization": "Bearer " + setting("HA_TOKEN")},
                )
                index = local["attributes"].get("current_image_id")
                listing = await ws_call(
                    client, ha, "artframe_studio/frame/album", device_id=device, fresh=False
                )
                for entry in listing["entries"]:
                    if entry["image_index"] == index and entry.get("image_id") in ids:
                        current[n] = index_by_frame[n] = entry["image_id"]
                        history = state["history"].setdefault(n, [])
                        if not history or history[-1] != current[n]:
                            history.append(current[n])
                        break
        for n in targets:
            f = frames[n]
            device = f["info"]["device_id"]
            if device in asleep or (not use_ble and (f.get("status") or {}).get("online") is False):
                continue
            if state["vacation"] == "ON":
                continue
            retry = state.setdefault("retry", {}).get(n)
            image = retry.get("image") if studio_ble and retry and retry.get("image") in ids else None
            if image and image == current.get(n) and index_by_frame.get(n) == image:
                state["retry"].pop(n)
                db.put("settings", state)
                sent.append(n)
                continue
            if image and image == current.get("82" if n == "20" else "20"):
                raise RuntimeError("Retry target is on the other frame")
            if not image:
                image = choose(state, ids, n, current, previous)
            if image is None:
                continue
            fit = "contain" if state["fit"] in (tr("Fit"), "Fit") else "cover"
            if studio_ble:
                variant = [fit] + [f["info"].get(k) for k in (
                    "orientation", "mounting", "mat_percent", "contain_background", "size_class"
                )]
                state["retry"][n] = {**(retry or {}), "image": image, "due": time.time() + 300}
                db.put("settings", state)
                await show_studio_ble(client, ha, device, image, fit, db, variant)
                state["retry"].pop(n, None)
            elif use_ble:
                await show_ble(client, ha, device, image, fit)
            else:
                reply = await ws_call(
                    client, ha, "artframe_studio/send", targets=[device], image_ids=[image], fit=fit
                )
                if not reply["deliveries"]:
                    raise RuntimeError("Frame rejected delivery")
            current[n] = image
            history = state["history"].setdefault(n, [])
            if previous and image in history:
                del history[len(history) - 1 - history[::-1].index(image) + 1 :]
            else:
                history.append(image)
                del history[:-100]
            state["played"] = list(set(state["played"]) | {image})
            state["recent"] = [i for i in state["recent"] if i != image]
            db.put("settings", state)
            sent.append(n)
        return (
            ((tr("Displayed ") if use_ble else tr("Queued ")) + ", ".join(sent))
            if sent
            else tr("No change available")
        )


def discovery():
    for kind, group in [
        ("sensor", SENSORS),
        ("switch", SWITCHES),
        ("select", SELECTS),
        ("button", BUTTONS),
    ]:
        for key, label in group.items():
            uid = ROOT + "_" + key
            config = {
                "name": label if kind != "select" else label[0],
                "unique_id": uid,
                "default_entity_id": kind + "." + uid,
                "device": {"identifiers": [ROOT], "name": tr("Immich Frames")},
                "availability_topic": ROOT + "/availability",
            }
            if kind != "button":
                config.update(
                    state_topic=ROOT + "/state", value_template="{{ value_json." + key + " }}"
                )
            if kind != "sensor":
                config.update(command_topic=ROOT + "/set/" + key)
            if kind == "select":
                config.update(options=label[1])
            yield f"homeassistant/{kind}/{uid}/config", json.dumps(config)


def stamp(timestamp):
    return (
        datetime.fromtimestamp(timestamp, ZONE).strftime("%d/%m %H:%M")
        if timestamp
        else tr("No data")
    )


def defer_retry(retry, now):
    attempt = retry.get("attempt", 0)
    delays = (120, 300, 900)
    retry["attempt"] = attempt + 1
    if attempt < len(delays):
        retry["due"] = now + delays[attempt]
    else:
        retry.pop("due", None)


async def run():
    db = Store(Path("/state"), str(UUID(setting("IMMICH_ALBUM"))))
    state = {**deepcopy(DEFAULTS), **db.get("settings", {})}
    stats = db.get("stats", {})
    due = 0
    action = tr("No commands yet")
    result = tr("Starting")
    event = asyncio.Event()
    updates = asyncio.Event()
    commands = asyncio.Queue(maxsize=32)
    health = db.get("health", {})
    failures = health.setdefault("delivery", {})

    async def heartbeat():
        while True:
            health["heartbeat"] = int(time.time())
            db.put("health", health)
            await asyncio.sleep(60)

    async def synchronize():
        nonlocal due, stats, result
        while True:
            event.clear()
            result = tr("Syncing")
            health["started"] = int(time.time())
            db.put("health", health)
            updates.set()
            try:
                stats = await sync()
                result = tr("Removals blocked") if stats["blocked"] else tr("Up to date")
            except PartialSync as exc:
                report(exc)
                stats = exc.stats
                reason = (
                    tr("Missing Immich previews")
                    if stats["missing_previews"] == stats["errors"]
                    else tr("Import errors")
                )
                result = f"{stats['synced']}/{stats['total']} · {reason} ({stats['errors']})"
            except Exception as exc:
                report(exc)
                result = tr("Sync failed")
                stats["errors"] = max(stats.get("errors", 0), 1)
            health["completed"] = int(time.time())
            health["sync_errors"] = health.get("sync_errors", 0) + 1 if stats.get("errors") else 0
            health["sync_status"] = result
            db.put("health", health)
            delay = max(60, int(os.getenv("INTERVAL_SECONDS", "900")))
            due = time.time() + delay
            updates.set()
            try:
                await asyncio.wait_for(event.wait(), delay)
            except TimeoutError:
                pass

    async def coordinator():
        nonlocal action
        while True:
            targets = []
            previous = False
            try:
                key, value = await asyncio.wait_for(commands.get(), 15)
                if key == "sync":
                    event.set()
                elif key in SWITCHES or key in SELECTS:
                    state[key] = value
                    db.put("settings", state)
                elif key in BUTTONS:
                    previous = key.startswith("prev")
                    targets = FRAMES if key == "both" else [key[-2:]]
            except TimeoutError:
                now = datetime.now(ZONE)
                for n in FRAMES:
                    slot = next_time(state, n, now)
                    retry = state.get("retry", {}).get(n, {})
                    if slot and slot <= now:
                        targets.append(n)
                        state["slots"][n] = slot.isoformat()
                        retry.pop("attempt", None)
                    elif slot and retry.get("due", float("inf")) <= time.time():
                        hour = (now.hour - int(state["start"])) % 24
                        if hour < ((int(state["end"]) - int(state["start"])) % 24 or 24):
                            targets.append(n)
                if targets:
                    db.put("settings", state)
            outcomes = []
            for n in targets:
                try:
                    action = tr("Sending to ") + n
                    updates.set()
                    outcome = await change(db, state, [n], previous)
                    outcomes.append(outcome)
                    if outcome != tr("No change available"):
                        failures.pop(n, None)
                except Exception as exc:
                    report(exc)
                    if isinstance(exc, AccountUnavailable):
                        failures[n] = "account"
                    elif isinstance(exc, StorageFailure):
                        failures[n] = "storage"
                    elif (state.get("retry", {}).get(n, {}).get("attempt", 0) >= 3
                          or state["enabled"] != "ON" or state["pause" + n] == "ON"
                          or os.getenv("FRAME_DELIVERY") != "studio_ble"):
                        failures.setdefault(n, "delivery")
                    if isinstance(exc, AccountUnavailable):
                        outcomes.append(tr("Check SwitchBot account in Art Frame Tools") + " " + n)
                    else:
                        outcomes.append(tr("Delivery failed"))
                    if os.getenv("FRAME_DELIVERY") == "studio_ble":
                        state.setdefault("retry", {}).setdefault(n, {})
                db.put("health", health)
                if n in state.get("retry", {}):
                    defer_retry(state["retry"][n], time.time())
                    db.put("settings", state)
            if outcomes:
                action = " / ".join(outcomes)
            updates.set()

    async def mqtt():
        async def receive(client):
            async for msg in client.messages:
                if msg.retain:
                    continue
                key = str(msg.topic).split("/")[-1]
                val = msg.payload.decode(errors="replace")
                if (
                    key in BUTTONS
                    and val == "PRESS"
                    or key in SWITCHES
                    and val in ("ON", "OFF")
                    or key in SELECTS
                    and val in SELECTS[key][1]
                ):
                    await commands.put((key, val))

        while True:
            try:
                tls = ssl.create_default_context() if os.getenv("MQTT_TLS") == "true" else None
                async with aiomqtt.Client(
                    setting("MQTT_HOST"),
                    port=int(os.getenv("MQTT_PORT", "1883")),
                    username=setting("MQTT_USER"),
                    password=setting("MQTT_PASSWORD"),
                    tls_context=tls,
                    will=aiomqtt.Will(ROOT + "/availability", "offline", retain=True),
                ) as client:
                    await client.subscribe(ROOT + "/set/+")
                    for topic, data in discovery():
                        await client.publish(topic, data, retain=True, qos=1)
                    await client.publish(ROOT + "/availability", "online", retain=True)
                    async with asyncio.TaskGroup() as group:
                        group.create_task(receive(client))
                        while True:
                            updates.clear()
                            now = datetime.now(ZONE)
                            values = {k: stats.get(k, 0) for k in SENSORS}
                            values.update({k: state[k] for k in SWITCHES.keys() | SELECTS.keys()})
                            values.update(
                                result=result,
                                last=stamp(stats.get("last")),
                                due=stamp(due),
                                action=action,
                            )
                            for n in FRAMES:
                                slot = next_time(state, n, now)
                                values["next" + n] = (
                                    slot.strftime("%d/%m %H:%M") if slot else tr("Paused")
                                )
                            await client.publish(ROOT + "/state", json.dumps(values), retain=True)
                            await updates.wait()
            except Exception as exc:
                print("MQTT disconnected", type(exc).__name__)
                await asyncio.sleep(30)

    for k in (
        "MQTT_HOST",
        "MQTT_USER",
        "MQTT_PASSWORD",
        "IMMICH_KEY",
        "HA_TOKEN",
        "FRAME_20",
        "FRAME_82",
    ):
        setting(k)
    try:
        await asyncio.gather(synchronize(), coordinator(), mqtt(), heartbeat())
    finally:
        db.db.close()
