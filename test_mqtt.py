import asyncio
import json
import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import aiomqtt

import control


@unittest.skipUnless(os.getenv("ISOLATED_TEST") == "yes", "Requires an isolated Mosquitto broker")
class Broker(unittest.IsolatedAsyncioTestCase):
    async def test_real_broker(self):
        count = 0

        async def fake():
            nonlocal count
            count += 1
            if count == 1:
                raise control.PartialSync(dict(total=17, synced=14, pending=3, errors=3, missing_previews=3))
            return {"blocked": False, "total": 17}

        with (
            TemporaryDirectory() as folder,
            patch.object(control, "sync", fake),
            patch.object(control, "Path", lambda _: Path(folder)),
            patch.dict(
                os.environ,
                MQTT_HOST="127.0.0.1",
                MQTT_PORT="1883",
                MQTT_USER="test",
                MQTT_PASSWORD="test",
                HA_TOKEN="test",
                IMMICH_KEY="test",
                IMMICH_ALBUM="00000000-0000-4000-8000-000000000001",
                FRAME_20="first",
                FRAME_82="second",
            ),
        ):
            async with aiomqtt.Client("127.0.0.1") as client:
                await client.subscribe(control.ROOT + "/state")
                task = asyncio.create_task(control.run())
                try:
                    async with asyncio.timeout(7):
                        async for msg in client.messages:
                            data = json.loads(msg.payload)
                            self.assertEqual(data["enabled"], "OFF")
                            if data["total"] == 17:
                                self.assertEqual(data["result"], "14/17 · Missing Immich previews (3)")
                                self.assertEqual(data["pending"], 3)
                                break
                        await client.publish(control.ROOT + "/set/sync", "PRESS")
                        await client.publish(control.ROOT + "/set/pause20", "ON")
                        async for msg in client.messages:
                            state = json.loads(msg.payload)
                            if state["pause20"] == "ON" and state["result"] == "Up to date" and count >= 2:
                                break
                finally:
                    task.cancel()
                    await asyncio.gather(task, return_exceptions=True)
