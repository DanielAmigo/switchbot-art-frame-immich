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
        ready = {"state": "2", "attributes": {"free_slots": 8}}
        listing = {"capacity": 10, "entries": []}
        sent = {"deliveries": [dict(device_id="AABB", image_id="photo")]}
        entry = dict(
            album_id=8, image_index=92, created_by_api=True, on_frame=False, image_id="photo"
        )
        response = {
            "service_response": {"sensor.test": {"current_image_id": 92, "image_ids": [92]}}
        }
        with (
            patch.dict(os.environ, HA_TOKEN="test"),
            patch("control.asyncio.sleep", AsyncMock()),
            patch(
                "control.ws_call",
                AsyncMock(side_effect=[registry, listing, sent, {"entries": [entry]}, None]),
            ) as ws,
            patch("control.request", AsyncMock(side_effect=[ready, response])) as http,
        ):
            await show_studio_ble(None, "url", "AABB", "photo", "contain")
            self.assertEqual(http.await_args.kwargs["json"]["image_id"], 92)
            self.assertEqual(ws.await_args_list[2].kwargs["fit"], "contain")
        with (
            patch.dict(os.environ, HA_TOKEN="test"),
            patch("control.ws_call", AsyncMock(side_effect=[registry, {"entries": [entry]}])),
            patch("control.request", AsyncMock(return_value=ready)) as http,
        ):
            with self.assertRaises(RuntimeError):
                await show_studio_ble(None, "url", "AABB", "other", "contain")
            self.assertEqual(http.await_count, 1)
