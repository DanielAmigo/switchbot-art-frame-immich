"""Per-device ownership journal for Studio uploads and verified BLE operations."""

import asyncio
import os

from sync import request, setting, ws_call


class StorageFailure(RuntimeError):
    """The bridge could not free a verified slot."""


class AccountUnavailable(RuntimeError):
    """The Tools account could not read the selected cloud copy."""


def identity(entry):
    return [entry["album_id"], entry["image_index"], entry["image_id"]]


def valid(entry):
    return (
        type(entry.get("album_id")) is int and entry["album_id"] > 0
        and type(entry.get("image_index")) is int and 1 <= entry["image_index"] <= 255
        and bool(entry.get("image_id")) and entry.get("created_by_api") is True
        and entry.get("in_trash") is False and entry.get("pending") is False
    )


def matches(record, listing):
    aid, index, image = record["id"]
    hits = [e for e in listing["entries"] if e["album_id"] == aid or e["image_index"] == index]
    if len(hits) == 1 and valid(hits[0]) and identity(hits[0]) == [aid, index, image]:
        return hits[0]


def victim(records, listing, local):
    ids = local["image_ids"]
    current = local["current_image_id"]
    if current not in ids or len(ids) != len(set(ids)) or listing.get("unknown_stored"):
        raise RuntimeError("Cannot verify current frame storage")
    for record in records:
        entry = matches(record, listing)
        if (entry and entry["on_frame"] is True and entry.get("deletable") == "yes"
                and entry["image_index"] in ids and entry["image_index"] != current):
            return record
    raise RuntimeError("Full frame has no eligible bridge copy")


class Storage:
    def __init__(self, client, ha, device, sensor, registry, db):
        self.client, self.ha, self.device = client, ha, device
        self.sensor, self.registry, self.db = sensor, registry, db
        self.key = "storage:" + device
        self.data = db.get(self.key, {"records": []})
        self.headers = {"Authorization": "Bearer " + setting("HA_TOKEN")}

    def save(self):
        self.db.put(self.key, self.data)

    def remember(self, entry, variant):
        if not valid(entry):
            raise RuntimeError("Cannot verify Studio copy")
        self.data["records"].append({"id": identity(entry), "variant": variant})
        self.save()

    async def album(self):
        return await ws_call(self.client, self.ha, "artframe_studio/frame/album",
                             device_id=self.device, fresh=True)

    async def service(self, path, **fields):
        return await request(self.client, "POST", self.ha + "/services/" + path,
                             headers=self.headers, json=fields)

    async def refresh(self):
        await self.service("homeassistant/update_entity", entity_id=self.sensor)
        state = await request(self.client, "GET", self.ha + "/states/" + self.sensor,
                              headers=self.headers)
        attrs = state["attributes"]
        if (state["state"] in ("unknown", "unavailable")
                or type(attrs.get("free_slots")) is not int
                or not isinstance(attrs.get("image_ids"), list)):
            raise RuntimeError("Missing Bluetooth inventory")
        return attrs

    async def select(self, local, index):
        ids = local["image_ids"]
        current = local["current_image_id"]
        if current == index:
            return
        if current not in ids or len(set(ids)) != len(ids):
            raise RuntimeError("Unknown local order")
        start = ids.index(current)
        steps = (ids.index(index) - start) % len(ids)
        direction = 1 if steps <= len(ids) // 2 else -1
        suffix = "_next_image" if direction == 1 else "_previous_image"
        wanted = self.device.lower().replace(":", "") + suffix
        buttons = [r["entity_id"] for r in self.registry if r["platform"] == "switchbot"
                   and not r.get("disabled_by") and r["entity_id"].startswith("button.")
                   and r.get("unique_id", "").lower().replace(":", "") == wanted]
        if len(buttons) != 1:
            raise RuntimeError("Missing frame navigation button")
        for step in range(1, min(steps, len(ids) - steps) + 1):
            await self.service("button/press", entity_id=buttons[0])
            expected = ids[(start + direction * step) % len(ids)]
            for delay in (2, 4, 8):
                await asyncio.sleep(delay)
                seen = await self.refresh()
                if seen["image_ids"] != ids:
                    raise RuntimeError("Frame contents changed during navigation")
                if seen["current_image_id"] == expected:
                    break
            else:
                raise RuntimeError("Frame did not confirm navigation")

    async def finish_removal(self):
        record = self.data["removing"]
        aid, index, _ = record["id"]
        local = await self.refresh()
        listing = await self.album()
        if index in local["image_ids"]:
            # Never repeat a destructive BLE request after an uncertain result.
            raise RuntimeError("Local removal unconfirmed, check frame")
        if any(e["album_id"] == aid for e in listing["entries"]):
            entry = matches(record, listing)
            if (not entry or entry.get("deletable") != "yes"
                    or local.get("current_image_id") in (None, index)
                    or local["current_image_id"] not in local["image_ids"]):
                raise RuntimeError("Cloud copy is protected")
            if not self.data.get("cloud_requested"):
                self.data["cloud_requested"] = True
                self.save()
                await ws_call(self.client, self.ha, "artframe_studio/frame/delete",
                              device_id=self.device, album_id=aid)
            for delay in (0, 3, 8):
                if delay:
                    await asyncio.sleep(delay)
                listing = await self.album()
                if all(e["album_id"] != aid for e in listing["entries"]):
                    break
            else:
                raise RuntimeError("Cloud removal still pending")
        self.data["records"].remove(record)
        self.data.pop("removing")
        self.data.pop("cloud_requested", None)
        self.save()
        return local, listing

    async def check_account(self, index):
        # Tools can delete locally without an account. Verify its cloud access
        # before touching the local slot. No image content is persisted.
        try:
            async with self.client.get(
                self.ha + "/switchbot_art_frame/frame_image",
                params={"entity_id": self.sensor, "image_id": index},
                headers=self.headers, allow_redirects=False,
            ) as response:
                if response.status != 200 or response.content_type != "image/jpeg":
                    raise AccountUnavailable("Check SwitchBot account in Art Frame Tools")
        except TimeoutError as exc:
            raise AccountUnavailable("Tools cloud check timed out") from exc

    async def evict(self, record):
        await self.check_account(record["id"][1])
        listing = await self.album()
        local = await self.refresh()
        if local["free_slots"] > 0 and len(listing["entries"]) < listing["capacity"]:
            raise RuntimeError("Storage changed before removal")
        if victim(self.data["records"], listing, local) != record:
            raise RuntimeError("Storage changed before removal")
        index = record["id"][1]
        self.data["removing"] = record
        self.save()
        reply = await self.service("switchbot_art_frame/delete_image?return_response",
                                   entity_id=self.sensor, image=index)
        result = reply["service_response"][self.sensor]
        if result.get("cloud_deleted") is True:
            # Tools already removed the cloud copy. A stale listing is not
            # permission to send another delete through Studio.
            self.data["cloud_requested"] = True
            self.save()
        if (result["deleted_image_id"] != index or result.get("switched_to_image_id") is not None
                or set(result["remaining_image_ids"]) != set(local["image_ids"]) - {index}):
            raise RuntimeError("Unexpected frame removal result")
        return await self.finish_removal()

    async def prepare(self, image, variant):
        try:
            return await self._prepare(image, variant)
        except AccountUnavailable:
            raise
        except Exception as exc:
            if "removing" in self.data:
                raise StorageFailure("Storage cleanup incomplete") from exc
            raise

    async def _prepare(self, image, variant):
        if "removing" in self.data:
            if os.getenv("FRAME_AUTO_SPACE") != "true":
                raise RuntimeError("Storage recovery paused")
            local, listing = await self.finish_removal()
        else:
            local, listing = await self.refresh(), await self.album()
        if any(e.get("pending") for e in listing["entries"]):
            raise RuntimeError("Studio is processing another removal")
        records = self.data["records"]
        records[:] = [r for r in records if r["id"][1] in local["image_ids"]
                      or any(e["album_id"] == r["id"][0] for e in listing["entries"])]
        self.save()
        for record in records:
            entry = matches(record, listing)
            if (entry and entry["image_id"] == image and record["variant"] == variant
                    and entry["on_frame"] and entry["image_index"] in local["image_ids"]):
                await self.select(local, entry["image_index"])
                return None
        pending = [e for e in listing["entries"] if e["created_by_api"] and not e["on_frame"]]
        if pending and (len(pending) != 1 or pending[0].get("image_id") != image):
            raise RuntimeError("Another download is pending")
        if local["free_slots"] < 1 or (not pending and len(listing["entries"]) >= listing["capacity"]):
            if os.getenv("FRAME_AUTO_SPACE") != "true":
                raise RuntimeError("Automatic storage management disabled")
            try:
                record = victim(records, listing, local)
                local, listing = await self.evict(record)
            except AccountUnavailable:
                raise
            except Exception as exc:
                raise StorageFailure("Storage cleanup failed") from exc
            if local["free_slots"] < 1 or (not pending and len(listing["entries"]) >= listing["capacity"]):
                raise StorageFailure("No verified space after removal")
        return listing
