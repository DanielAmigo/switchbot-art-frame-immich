"""Import photos from an Immich 3.2 album into Art Frame Studio."""

import argparse
import asyncio
import fcntl
import json
import os
import sqlite3
import time
from contextlib import closing
from pathlib import Path
from uuid import UUID

import aiohttp


def setting(name):
    value = os.getenv(name, "").strip()
    if not value:
        raise SystemExit(f"Missing {name} in .env")
    return value


class MissingPreview(RuntimeError):
    """Immich could not serve a requested preview."""


class PartialSync(RuntimeError):
    def __init__(self, stats):
        super().__init__("Uploads pending. Removals suspended")
        self.stats = stats


async def request(client, method, url, *, binary=False, **kwargs):
    async with client.request(method, url, allow_redirects=False, **kwargs) as r:
        if binary and r.status == 404 and r.url.path.endswith("/thumbnail"):
            raise MissingPreview("Immich preview unavailable")
        if r.status != 200:
            raise RuntimeError(f"{method} {r.url.path} HTTP {r.status}")
        if not binary:
            return await r.json()
        if not r.content_type.startswith("image/"):
            raise RuntimeError("Expected an image from Immich")
        data = bytearray()
        async for part in r.content.iter_chunked(65536):
            data.extend(part)
            if len(data) > 32 * 1024**2:
                raise RuntimeError("Preview exceeds 32 MiB")
        return bytes(data), r.content_type


async def ws_call(client, ha, kind, **fields):
    async with asyncio.timeout(45):
        async with client.ws_connect(ha + "/websocket") as ws:
            if (await ws.receive_json())["type"] != "auth_required":
                raise RuntimeError("Unexpected HA protocol")
            await ws.send_json({"type": "auth", "access_token": setting("HA_TOKEN")})
            if (await ws.receive_json())["type"] != "auth_ok":
                raise RuntimeError("HA rejected the token")
            await ws.send_json({"id": 1, "type": kind, **fields})
            msg = await ws.receive_json()
            if msg.get("success") is False or "result" not in msg:
                raise RuntimeError(f"HA rejected {kind}: {msg.get('error', {}).get('code')}")
            return msg["result"]


async def bootstrap(client, ha):
    info = await ws_call(client, ha, "artframe_studio/bootstrap")
    if not info.get("configured") or not info.get("is_admin"):
        raise RuntimeError("Check Art Frame Studio and administrator access")
    return info


def destination(info):
    albums = [a for a in info["albums"] if a["name"] == setting("DESTINATION")]
    if len(albums) != 1:
        raise RuntimeError("Expected exactly one matching destination album")
    return albums[0]


async def photos(client, api, source, headers):
    version = await request(client, "GET", api + "/server/version")
    if version["major"] != 3 or version["minor"] < 2:
        raise RuntimeError("Requires Immich 3.x, starting at 3.2")
    album = await request(client, "GET", api + "/albums/" + source, headers=headers)
    if album["id"] != source:
        raise RuntimeError("Wrong source album")
    query = {"filter": {"albumIds": {"any": [source]}, "type": {"eq": "IMAGE"}}, "size": 100}
    found, cursors, seen = {}, set(), set()
    while True:
        page = (
            await request(client, "POST", api + "/search/metadata", headers=headers, json=query)
        )["assets"]
        for item in page["items"]:
            if item["type"] != "IMAGE":
                continue
            if item["id"] in seen:
                raise RuntimeError("Unstable pagination")
            seen.add(item["id"])
            if not item["isTrashed"]:
                w, h = item.get("width"), item.get("height")
                shape = (
                    "unknown"
                    if not w or not h
                    else "vertical"
                    if h > w
                    else "horizontal"
                    if w > h
                    else "square"
                )
                edit = item.get("updatedAt") if item.get("isEdited") else None
                found[str(UUID(item["id"]))] = {
                    "version": [item["checksum"], edit],
                    "shape": shape,
                    "offline": item["isOffline"],
                }
        cursor = page.get("nextCursor")
        if not cursor:
            if page.get("nextPage") or len(found) > album["assetCount"]:
                raise RuntimeError("Inconsistent search results. Import cancelled")
            return found
        if cursor in cursors:
            raise RuntimeError("Repeated cursor")
        cursors.add(cursor)
        query["cursor"] = cursor


async def upload(client, api, ha, headers, source, target, uid):
    # Verify album membership again before exporting a photo.
    albums = await request(client, "GET", api + "/albums", headers=headers, params={"assetId": uid})
    if not any(a["id"] == source for a in albums):
        raise RuntimeError("Photo missing from album or unavailable")
    data, mime = await request(
        client,
        "GET",
        api + f"/assets/{uid}/thumbnail",
        headers=headers,
        params={"size": "preview", "edited": "true"},
        binary=True,
    )
    form = aiohttp.FormData()
    form.add_field("file", data, filename=uid + "." + mime.split("/")[-1], content_type=mime)
    result = await request(
        client,
        "POST",
        ha + "/artframe_studio/upload",
        params={"album": target},
        data=form,
        headers={"Authorization": "Bearer " + setting("HA_TOKEN")},
    )
    if result["errors"] or len(result["images"]) != 1:
        raise RuntimeError("Studio did not confirm the import")
    return result["images"][0]["id"]


def report(exc):
    print(str(exc) if type(exc) is RuntimeError else type(exc).__name__)


class Store:
    def __init__(self, directory, source, dry=False):
        path = directory / "sync.db"
        self.db = sqlite3.connect(":memory:" if dry or not source else path)
        if dry and path.exists():
            with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as original:
                original.backup(self.db)
        self.db.execute("CREATE TABLE IF NOT EXISTS records (key TEXT PRIMARY KEY, data TEXT)")
        self.source = source

    def get(self, key, default=None):
        row = self.db.execute(
            "SELECT data FROM records WHERE key=?", (self.source + key,)
        ).fetchone()
        return json.loads(row[0]) if row else default

    def put(self, key, data):
        with self.db:
            self.db.execute(
                "INSERT OR REPLACE INTO records VALUES (?,?)", (self.source + key, json.dumps(data))
            )


def reconcile(state, items, live):
    # Several Immich assets may refer to a single deduplicated Studio image.
    active = {row["image"] for uid, row in state["assets"].items() if uid in items}
    missing = (set(state["owned"]) & set(live)) - active
    blocked = bool(missing) and len(missing) > 0.30 * len(set(state["owned"]) & set(live))
    confirmed = missing.intersection(state["missing"]) if not blocked else set()
    state["missing"] = sorted(missing)
    return confirmed, blocked


async def sync(dry=False, directory=Path("/state")):
    api = setting("IMMICH_URL").rstrip("/") + "/api"
    ha = setting("HA_URL").rstrip("/") + "/api"
    source = str(UUID(setting("IMMICH_ALBUM")))
    headers = {"x-api-key": setting("IMMICH_KEY")}
    async with aiohttp.ClientSession(
        timeout=aiohttp.ClientTimeout(total=90), cookie_jar=aiohttp.DummyCookieJar()
    ) as client:
        items = await photos(client, api, source, headers)
        info = await bootstrap(client, ha)
        target = destination(info)
        print(f"Frames detected in HA: {len(info['frames'])}")
        db = Store(directory, source, dry)
        try:
            if not dry and os.getenv("FRAME_DELIVERY") == "studio_ble":
                db.put("studio", {"account_error": bool(info.get("app_auth_failed"))
                        or info.get("app_connection") != "ok"})
            key = ha + "/" + target["id"]
            state = db.get(key, {"assets": {}, "owned": [], "missing": []})
            assets = state["assets"]
            live = set(target["image_ids"])
            pending = [
                uid
                for uid, item in items.items()
                if not item["offline"]
                and (
                    assets.get(uid, {}).get("image") not in live
                    or assets[uid]["version"] != item["version"]
                )
            ]
            print(f"Photos: {len(items)}. Pending: {len(pending)}.")
            stats = {
                shape: sum(i["shape"] == shape for i in items.values())
                for shape in ("vertical", "horizontal", "square")
            }
            stats.update(
                total=len(items),
                errors=0,
                missing_previews=0,
                pending=len(pending),
                offline=sum(i["offline"] for i in items.values()),
            )
            if not dry:
                for uid in pending:
                    try:
                        image = await upload(client, api, ha, headers, source, target["id"], uid)
                    except Exception as exc:
                        report(exc)
                        stats["errors"] += 1
                        if isinstance(exc, MissingPreview):
                            stats["missing_previews"] += 1
                        continue
                    assets[uid] = {"image": image, "version": items[uid]["version"]}
                    if image not in live and image not in state["owned"]:
                        state["owned"].append(image)
                    live.add(image)
                    stats["pending"] -= 1
                    db.put(key, state)
            remove, blocked = reconcile(state, items, live)
            stats.update(
                blocked=blocked,
                missing=len(state["missing"]),
                synced=len(items) - stats["pending"] - stats["offline"],
            )
            print(json.dumps(stats))
            if dry:
                return stats
            if stats["errors"]:
                stats["last"] = db.get("stats", {}).get("last")
                db.put("stats", stats)
                raise PartialSync(stats)
            if remove:
                # Recheck source and destination immediately before changing membership.
                if await photos(client, api, source, headers) != items:
                    raise RuntimeError("Source changed during sync")
                fresh = destination(await bootstrap(client, ha))
                if fresh["id"] != target["id"] or set(fresh["image_ids"]) != live:
                    raise RuntimeError("Destination changed during sync")
                keep = [i for i in fresh["image_ids"] if i not in remove]
                result = await ws_call(
                    client,
                    ha,
                    "artframe_studio/album/update",
                    album_id=target["id"],
                    image_ids=keep,
                )
                if set(result["image_ids"]) != set(keep):
                    raise RuntimeError("Studio did not confirm removals")
                state["owned"] = sorted(set(state["owned"]) - remove)
                state["missing"] = sorted(set(state["missing"]) - remove)
                stats["missing"] = len(state["missing"])
                state["assets"] = {k: v for k, v in assets.items() if v["image"] not in remove}
            db.put(key, state)
            stats["last"] = int(time.time())
            db.put("stats", stats)
            return stats
        finally:
            db.db.close()


async def main():
    parser = argparse.ArgumentParser()
    group = parser.add_mutually_exclusive_group()
    for flag in ("dry-run", "once", "dashboard", "install-dashboard", "inspect", "create-album"):
        group.add_argument("--" + flag, action="store_true")
    args = parser.parse_args()
    from control import identify, run
    from dashboard import generate

    ha = setting("HA_URL").rstrip("/") + "/api"
    if args.dashboard or args.install_dashboard or args.inspect or args.create_album:
        async with aiohttp.ClientSession() as client:
            info = await bootstrap(client, ha)
            for frame in info["frames"]:
                print(frame["info"]["name"], frame["info"]["orientation"])
            if args.create_album:
                name = setting("DESTINATION")
                if any(a["name"] == name for a in info["albums"]):
                    destination(info)
                    print("Existing album left unchanged")
                else:
                    await ws_call(client, ha, "artframe_studio/album/create", name=name)
                    print("Album created in Studio")
            if args.dashboard or args.install_dashboard:
                await generate(client, ha, identify(info), args.install_dashboard)
        return
    if args.dry_run:
        await sync(True)
        return
    with open("/state/sync.lock", "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if args.once:
            await sync()
        else:
            await run()


if __name__ == "__main__":
    import sys

    sys.modules["sync"] = sys.modules[__name__]
    try:
        asyncio.run(main())
    except Exception as exc:
        report(exc)
        raise SystemExit(1) from None
