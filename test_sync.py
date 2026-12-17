import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from aiohttp import web
from aiohttp.test_utils import TestServer

from sync import PartialSync, sync


class Integration(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.album, self.first, self.second = [str(uuid4()) for _ in range(3)]
        self.live = []
        self.ids = [self.first, self.second]
        self.missing_preview = None
        self.failure = False
        self.excluded = None
        self.downloads = []
        app = web.Application()
        app.router.add_route("*", "/api/{path:.*}", self.handle)
        server = TestServer(app)
        await server.start_server()
        self.addAsyncCleanup(server.close)
        url = str(server.make_url("/"))
        self.enterContext(
            patch.dict(
                os.environ,
                IMMICH_URL=url,
                HA_URL=url,
                IMMICH_KEY="key",
                HA_TOKEN="token",
                IMMICH_ALBUM=self.album,
                DESTINATION="AI frame",
            )
        )
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory()))

    async def handle(self, req):
        path = req.match_info["path"]
        reply = web.json_response
        if path == "server/version":
            return reply({"major": 3, "minor": 2, "patch": 2})
        if path == "websocket":
            ws = web.WebSocketResponse()
            await ws.prepare(req)
            await ws.send_json({"type": "auth_required"})
            self.assertEqual((await ws.receive_json())["access_token"], "token")
            await ws.send_json({"type": "auth_ok"})
            msg = await ws.receive_json()
            if msg["type"] == "artframe_studio/album/update":
                self.assertEqual(msg["album_id"], "dest")
                self.live = msg["image_ids"]
                await ws.send_json({"result": {"image_ids": self.live}})
                await ws.close()
                return ws
            self.assertEqual(msg["type"], "artframe_studio/bootstrap")
            target = {"id": "dest", "name": "AI frame", "image_ids": self.live}
            await ws.send_json(
                {
                    "result": {
                        "configured": True,
                        "is_admin": True,
                        "frames": [{}, {}],
                        "albums": [target],
                    }
                }
            )
            await ws.close()
            return ws
        if path == "artframe_studio/upload":
            self.assertEqual(req.headers["Authorization"], "Bearer token")
            self.assertNotIn("x-api-key", req.headers)
            self.assertEqual(req.query["album"], "dest")
            part = await (await req.multipart()).next()
            self.assertEqual(part.name, "file")
            uid = (await part.read()).decode()
            if self.failure and uid == self.first:
                raise web.HTTPServiceUnavailable()
            self.live.append(uid)
            return reply({"images": [{"id": uid}], "errors": []})
        self.assertEqual(req.headers["x-api-key"], "key")
        self.assertNotIn("Authorization", req.headers)
        if path == "albums/" + self.album:
            return reply({"id": self.album, "assetCount": len(self.ids) + 1})
        if path == "search/metadata":
            body = await req.json()
            self.assertEqual(body["filter"]["albumIds"], {"any": [self.album]})
            index = int(body.get("cursor", "0"))
            items = [
                {
                    "type": "IMAGE",
                    "id": uid,
                    "checksum": uid,
                    "isTrashed": False,
                    "isOffline": False,
                }
                for uid in self.ids[index : index + 1]
            ]
            more = index + 1 < len(self.ids)
            return reply(
                {
                    "assets": {
                        "items": items + [{"type": "VIDEO"}],
                        "nextCursor": str(index + 1) if more else None,
                    }
                }
            )
        if path == "albums":
            return reply([] if req.query["assetId"] == self.excluded else [{"id": self.album}])
        if path.endswith("/thumbnail"):
            self.assertEqual(req.query["size"], "preview")
            uid = path.split("/")[1]
            if uid == self.missing_preview:
                raise web.HTTPNotFound()
            self.downloads.append(uid)
            return web.Response(body=uid.encode(), content_type="image/jpeg")
        raise web.HTTPNotFound()

    async def test_repeat(self):
        await sync(True, self.folder)
        self.assertFalse(self.downloads)
        self.assertFalse(list(self.folder.iterdir()))
        await sync(False, self.folder)
        await sync(False, self.folder)
        self.assertEqual(self.downloads, [self.first, self.second])
        self.assertEqual(self.live, self.downloads)

    async def test_retry(self):
        self.failure = True
        with self.assertRaises(RuntimeError):
            await sync(False, self.folder)
        self.failure = False
        await sync(False, self.folder)
        self.assertEqual(self.live, [self.second, self.first])

    async def test_removed_before_upload(self):
        self.excluded = self.first
        with self.assertRaises(RuntimeError):
            await sync(False, self.folder)
        self.assertEqual(self.downloads, [self.second])

    async def test_prune_member_only(self):
        self.live = ["manual"]
        self.ids.extend([str(uuid4()), str(uuid4())])
        await sync(False, self.folder)
        self.ids.remove(self.first)
        await sync(True, self.folder)
        await sync(False, self.folder)
        self.assertIn(self.first, self.live)
        await sync(False, self.folder)
        self.assertEqual(self.live, ["manual", *self.ids])
        self.ids.clear()
        for _ in range(2):
            stats = await sync(False, self.folder)
            self.assertTrue(stats["blocked"])
        self.assertEqual(len(self.live), 4)

    async def test_missing_preview_preserves_last_success_and_retries(self):
        first = await sync(False, self.folder)
        self.missing_preview = str(uuid4())
        self.ids.append(self.missing_preview)
        with self.assertRaises(PartialSync) as caught:
            await sync(False, self.folder)
        stats = caught.exception.stats
        self.assertEqual(stats["last"], first["last"])
        self.assertEqual((stats["total"], stats["synced"], stats["pending"]), (3, 2, 1))
        self.assertEqual((stats["errors"], stats["missing_previews"]), (1, 1))
        self.missing_preview = None
        final = await sync(False, self.folder)
        self.assertEqual(final["synced"], 3)
        self.assertEqual(final["errors"], 0)
        self.assertEqual(self.downloads, self.ids)
