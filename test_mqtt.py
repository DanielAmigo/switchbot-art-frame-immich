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
                                break
                        await client.publish(control.ROOT + "/set/sync", "PRESS")
                        await client.publish(control.ROOT + "/set/pause20", "ON")
                        async for msg in client.messages:
                            if json.loads(msg.payload)["pause20"] == "ON" and count >= 2:
                                break
                finally:
                    task.cancel()
                    await asyncio.gather(task, return_exceptions=True)
