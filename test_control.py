import os
import unittest
from copy import deepcopy
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import AsyncMock, patch

from control import DEFAULTS, ZONE, change, choose, discovery, identify, next_time
from dashboard import build
from sync import Store, reconcile


class Tests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.enterContext(
            patch.dict(
                os.environ,
                FRAME_20="first",
                FRAME_82="second",
                DESTINATION="AI frame",
                HA_URL="http://invalid",
                IMMICH_ALBUM="album",
                IMMICH_PUBLIC_URL="https://photos.example.org",
            )
        )
        self.state = deepcopy(DEFAULTS)
        self.info = {
            "frames": [
                {"info": {"name": name, "device_id": n}, "status": {"online": True}}
                for n, name in [("20", "first"), ("82", "second"), ("01", "extra")]
            ],
            "sleep": {"frames": []},
            "albums": [{"name": "AI frame", "image_ids": ["a", "b", "c"]}],
        }

    def test_schedule(self):
        now = datetime(2026, 12, 17, 7, 59, tzinfo=ZONE)
        self.assertIsNone(next_time(self.state, "20", now))
        self.state["enabled"] = "ON"
        self.assertEqual(next_time(self.state, "20", now).hour, 8)
        self.assertEqual(next_time(self.state, "82", now).hour, 10)
        self.assertEqual(next_time(self.state, "82", now.replace(hour=23)).day, 18)
        self.state["pause20"] = "ON"
        self.assertIsNone(next_time(self.state, "20", now))

    def test_previous_and_new(self):
        self.state.update(history={"20": ["1", "2"]}, recent=["4"])
        current = {"20": "2", "82": "3"}
        self.assertEqual(choose(self.state, list("1234"), "20", current, True), "1")
        self.assertEqual(choose(self.state, list("1234"), "20", current, False), "4")
        self.assertIsNone(choose(self.state, ["2", "3"], "20", current, False))

    def test_bajas(self):
        state = {"assets": {i: {"image": i} for i in "abcd"}, "owned": list("abcd"), "missing": []}
        self.assertEqual(reconcile(state, "abc", "abcdX"), (set(), False))
        self.assertEqual(reconcile(state, "abc", "abcdX"), ({"d"}, False))
        self.assertEqual(reconcile(state, "ab", "abcdX"), (set(), True))
        self.assertEqual(reconcile(state, "", "abcdX"), (set(), True))
        state["assets"]["e"] = {"image": "d"}
        self.assertEqual(reconcile(state, "abce", "abcdX"), (set(), False))

    def test_panel(self):
        frames = identify(self.info)
        registry = [
            {
                "platform": "artframe_studio",
                "unique_id": n + "_" + k,
                "entity_id": "test." + n + "_" + k,
            }
            for n in frames
            for k in ["current", "battery", "battery_runtime", "delivery_state", "orientation"]
        ]
        panel = build(frames, registry)
        self.assertEqual(len(panel["views"]), 3)
        self.assertIn("https://photos.example.org/albums/album", str(panel))
        registry.append(
            dict(
                platform="switchbot_art_frame",
                unique_id="20-local_images",
                entity_id="sensor.local20",
            )
        )
        self.assertIn("free_slots", str(build(frames, registry)))
        self.assertIn("test.20_current", str(panel))
        self.assertNotIn("test.01_current", str(panel))
        self.assertEqual(len(dict(discovery())), len(list(discovery())))
        self.info["frames"].append(self.info["frames"][0])
        with self.assertRaises(RuntimeError):
            identify(self.info)

    async def test_send(self):
        folder = self.enterContext(TemporaryDirectory())
        db = Store(Path(folder), "test")
        self.addCleanup(db.db.close)
        with (
            patch("control.bootstrap", AsyncMock(return_value=self.info)),
            patch("control.ws_call", AsyncMock(return_value={"deliveries": [1]})) as send,
        ):
            await change(db, self.state, ["20", "82"])
            a, b = send.await_args_list
            self.assertEqual(a.kwargs["targets"], ["20"])
            self.assertEqual(b.kwargs["targets"], ["82"])
            self.assertNotEqual(a.kwargs["image_ids"], b.kwargs["image_ids"])
            self.assertEqual(a.kwargs["fit"], "contain")
            self.info["sleep"]["frames"] = [{"device_id": "20", "asleep": True}]
            self.info["frames"][1]["status"]["online"] = False
            await change(db, self.state, ["20", "82"])
            self.assertEqual(send.await_count, 2)

    async def test_ble_offline_cloud(self):
        folder = self.enterContext(TemporaryDirectory())
        db = Store(Path(folder), "test")
        self.addCleanup(db.db.close)
        self.info["frames"][0]["status"]["online"] = False
        with (
            patch.dict(os.environ, FRAME_DELIVERY="bluetooth"),
            patch("control.bootstrap", AsyncMock(return_value=self.info)),
            patch("control.show_ble", AsyncMock(side_effect=RuntimeError)) as send,
        ):
            with self.assertRaises(RuntimeError):
                await change(db, self.state, ["20"])
            self.assertFalse(self.state["history"])
            self.assertEqual(send.await_count, 1)

    async def test_ble_confirmation(self):
        from control import show_ble

        registry = [
            dict(
                platform="switchbot_art_frame",
                unique_id="aa:bb-local_images",
                entity_id="sensor.test",
            )
        ]
        ready = {"state": "2", "attributes": {"free_slots": 8}}
        image = (b"\xff\xd8abc", "image/jpeg")
        with (
            patch.dict(os.environ, HA_TOKEN="test"),
            patch("control.ws_call", AsyncMock(return_value=registry)),
            patch(
                "control.request",
                AsyncMock(
                    side_effect=[
                        ready,
                        image,
                        {"image_id": 1, "current_image_id": 2},
                        ready,
                        image,
                        {"image_id": 2, "current_image_id": 2},
                    ]
                ),
            ),
        ):
            with self.assertRaises(RuntimeError):
                await show_ble(None, "url", "CCCC", "i", "contain")
            with self.assertRaises(RuntimeError):
                await show_ble(None, "url", "AABB", "i", "contain")
            await show_ble(None, "url", "AABB", "i", "contain")

    async def test_studio_ble(self):
        from control import show_studio_ble

        registry = [
            dict(
                platform="switchbot_art_frame",
                unique_id="aa:bb-local_images",
                entity_id="sensor.test",
            )
        ]
        db = Store(Path("."), "")
        self.addCleanup(db.db.close)
        ready = {"free_slots": 8, "image_ids": [1, 2], "current_image_id": 1}
        self.enterContext(patch("frame_storage.Storage.refresh", AsyncMock(return_value=ready)))
        listing = {"capacity": 10, "entries": []}
        sent = {"deliveries": [dict(device_id="AABB", image_id="photo")]}
        entry = dict(
            pending=False, in_trash=False, album_id=8, image_index=92, created_by_api=True, on_frame=False, image_id="photo"
        )
        response = {
            "service_response": {"sensor.test": {"current_image_id": 92, "image_ids": [92]}}
        }
        with (
            patch.dict(os.environ, HA_TOKEN="test"),
            patch("control.asyncio.sleep", AsyncMock()),
            patch(
                "control.ws_call",
                AsyncMock(side_effect=[registry, sent, None]),
            ) as ws,
            patch("frame_storage.ws_call", AsyncMock(side_effect=[listing, {"entries": [entry]}])),
            patch("control.request", AsyncMock(return_value=response)) as http,
        ):
            await show_studio_ble(None, "url", "AABB", "photo", "contain", db, ["contain"])
            self.assertEqual(http.await_args.kwargs["json"]["image_id"], 92)
            self.assertEqual(ws.await_args_list[1].kwargs["fit"], "contain")
        with (
            patch.dict(os.environ, HA_TOKEN="test"),
            patch("control.ws_call", AsyncMock(return_value=registry)),
            patch("frame_storage.ws_call", AsyncMock(return_value={"entries": [entry]})),
            patch("control.request", AsyncMock(return_value=ready)) as http,
        ):
            with self.assertRaises(RuntimeError):
                await show_studio_ble(None, "url", "AABB", "other", "contain", db, ["contain"])
            http.assert_not_awaited()


class StorageTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        from frame_storage import Storage

        self.enterContext(patch.dict(os.environ, HA_TOKEN="test", FRAME_AUTO_SPACE="true"))
        self.db = Store(Path("."), "")
        self.addCleanup(self.db.db.close)
        self.enterContext(patch("frame_storage.Storage.check_account", AsyncMock()))
        self.store = Storage(None, "url", "AA", "sensor.test", [
            dict(platform="switchbot", unique_id="aa_previous_image", entity_id="button.back")
        ], self.db)
        self.local = dict(current_image_id=3, image_ids=[1, 2, 3], free_slots=0)
        self.album = dict(capacity=3, entries=[
            dict(album_id=i + 10, image_index=i, image_id=str(i), created_by_api=True,
                 pending=False, in_trash=False, on_frame=True, deletable="yes")
            for i in [1, 2, 3]
        ])
        for entry in self.album["entries"][1:]:
            self.store.remember(entry, ["fit"])
        self.store.album = AsyncMock(return_value=self.album)
        self.store.refresh = AsyncMock(return_value=self.local)
        self.store.service = AsyncMock(return_value={"service_response": {"sensor.test": {
            "deleted_image_id": 2, "remaining_image_ids": [1, 3], "switched_to_image_id": None
        }}})
        self.after = dict(current_image_id=3, image_ids=[1, 3], free_slots=1)
        self.cloud = dict(capacity=3, entries=self.album["entries"][::2])

    async def test_protect_manual_current_and_ambiguous(self):
        for changes in (dict(created_by_api=False), dict(pending=True), dict(in_trash=True),
                        dict(deletable="on_display"), dict(image_id="replacement"),
                        dict(album_id=100), dict(image_index=3), dict(on_frame=False)):
            self.store.album.return_value = deepcopy(self.album)
            self.store.album.return_value["entries"][1].update(changes)
            with self.assertRaises(RuntimeError):
                await self.store.prepare("4", ["fit"])
        self.store.service.assert_not_awaited()

    async def test_reuse_full_frame_without_deletion(self):
        self.store.refresh.side_effect = [self.local, dict(self.local, current_image_id=2)]
        with patch("frame_storage.asyncio.sleep", AsyncMock()):
            self.assertIsNone(await self.store.prepare("2", ["fit"]))
        self.store.service.assert_awaited_once_with("button/press", entity_id="button.back")

    async def test_exact_slot_and_cloud_fallback(self):
        self.store.refresh.side_effect = [self.local, self.local, self.after]
        self.store.album.side_effect = [self.album, self.album, self.album, self.cloud]
        with patch("frame_storage.ws_call", AsyncMock()) as ws:
            self.assertEqual(await self.store.prepare("4", ["fit"]), self.cloud)
            ws.assert_awaited_once_with(None, "url", "artframe_studio/frame/delete",
                                        device_id="AA", album_id=12)
        self.store.service.assert_awaited_once_with(
            "switchbot_art_frame/delete_image?return_response", entity_id="sensor.test", image=2
        )

    async def test_no_second_delete_after_disconnect(self):
        self.store.service.side_effect = TimeoutError
        from frame_storage import StorageFailure
        with self.assertRaises(StorageFailure):
            await self.store.prepare("4", ["fit"])
        from frame_storage import Storage
        restarted = Storage(None, "url", "AA", "sensor.test", [], self.db)
        restarted.refresh, restarted.album = self.store.refresh, self.store.album
        restarted.service = self.store.service
        with self.assertRaises(RuntimeError):
            await restarted.prepare("4", ["fit"])
        restarted.refresh.return_value = self.after
        restarted.album.return_value = self.cloud
        self.assertEqual(await restarted.prepare("4", ["fit"]), self.cloud)
        self.assertEqual(self.store.service.await_count, 1)

    async def test_changed_display_and_opt_out(self):
        self.store.refresh.side_effect = [self.local, dict(self.local, current_image_id=2)]
        with self.assertRaises(RuntimeError):
            await self.store.prepare("4", ["fit"])
        self.store.refresh.side_effect = None
        with patch.dict(os.environ, FRAME_AUTO_SPACE="false"):
            with self.assertRaises(RuntimeError):
                await self.store.prepare("2", ["other orientation"])
        self.store.service.assert_not_awaited()

    async def test_pending_download_needs_no_cloud_space(self):
        self.album["entries"][1]["on_frame"] = False
        self.store.refresh.return_value = self.after
        self.assertEqual(await self.store.prepare("2", ["fit"]), self.album)
        self.store.service.assert_not_awaited()

    def test_retry_backoff_is_bounded(self):
        from control import defer_retry
        retry = {"image": "selected"}
        for delay in (120, 300, 900):
            defer_retry(retry, 1000)
            self.assertEqual(retry["due"], 1000 + delay)
        defer_retry(retry, 1000)
        self.assertNotIn("due", retry)
        self.assertEqual(retry["image"], "selected")

    async def test_only_local_capacity_is_full(self):
        self.album["capacity"] = 10
        self.store.refresh.side_effect = [self.local, self.local, self.after]
        self.store.album.side_effect = [self.album, self.album, self.cloud]
        with patch("frame_storage.ws_call", AsyncMock()) as ws:
            await self.store.prepare("4", ["fit"])
            ws.assert_not_awaited()

    async def test_only_cloud_capacity_is_full(self):
        self.local["free_slots"] = 7
        self.store.refresh.side_effect = [self.local, self.local, self.after]
        self.store.album.side_effect = [self.album, self.album, self.cloud]
        await self.store.prepare("4", ["fit"])
        self.store.service.assert_awaited_once()

    async def test_thirty_changes_keep_originals_across_restarts(self):
        from frame_storage import Storage

        local = dict(current_image_id=2, image_ids=[1, 2], free_slots=8)
        cloud = dict(capacity=10, entries=deepcopy(self.album["entries"][:2]))
        deleted = []

        async def delete(path, entity_id, image):
            self.assertEqual(path, "switchbot_art_frame/delete_image?return_response")
            self.assertNotIn(image, [1, 2, local["current_image_id"]])
            self.assertEqual(local["free_slots"], 0)
            deleted.append(image)
            local["image_ids"].remove(image)
            local["free_slots"] += 1
            cloud["entries"] = [e for e in cloud["entries"] if e["image_index"] != image]
            return {"service_response": {entity_id: {"deleted_image_id": image,
                    "remaining_image_ids": list(local["image_ids"])}}}

        for i in range(3, 33):
            store = Storage(None, "url", "BB", "sensor.other", [], self.db)
            store.refresh = AsyncMock(side_effect=lambda: deepcopy(local))
            store.album = AsyncMock(side_effect=lambda: deepcopy(cloud))
            store.service = delete
            await store.prepare(str(i), ["fit"])
            self.assertGreater(local["free_slots"], 0)
            entry = dict(cloud["entries"][0], album_id=i + 10, image_index=i, image_id=str(i))
            store.remember(entry, ["fit"])
            cloud["entries"].append(entry)
            local["image_ids"].append(i)
            local.update(current_image_id=i, free_slots=local["free_slots"] - 1)
        self.assertEqual(deleted, list(range(3, 25)))
        self.assertEqual(local["image_ids"], [1, 2, *range(25, 33)])

    async def test_unlinked_account_never_deletes_locally(self):
        from frame_storage import AccountUnavailable
        self.store.check_account.side_effect = AccountUnavailable()
        with self.assertRaises(AccountUnavailable):
            await self.store.prepare("4", ["fit"])
        self.assertNotIn("removing", self.store.data)
        self.store.service.assert_not_awaited()

    async def test_delayed_cloud_success_never_sends_duplicate_delete(self):
        self.store.service.return_value["service_response"]["sensor.test"]["cloud_deleted"] = True
        self.store.refresh.side_effect = [self.local, self.local, self.after]
        self.store.album.side_effect = [self.album, self.album, self.album, self.album, self.cloud]
        with patch("frame_storage.ws_call", AsyncMock()) as ws, patch("frame_storage.asyncio.sleep", AsyncMock()):
            self.assertEqual(await self.store.prepare("4", ["fit"]), self.cloud)
            ws.assert_not_awaited()
        self.store.service.assert_awaited_once()
