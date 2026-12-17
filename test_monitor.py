import json
import unittest
from unittest.mock import patch

import monitor


class MonitorTests(unittest.TestCase):
    def setUp(self):
        self.data = {}
        self.now = 200000
        self.health = {"heartbeat": self.now, "completed": self.now}
        self.cfg = {"enabled": "ON"}
        self.bridge = {"health": self.health, "settings": self.cfg}
        self.env = {"ALERT_PROXY": "esp", "ALERT_BLE_20": "local", "ALERT_BATTERY_20": "bat"}
        self.states = {
            "esp": {"state": "200"},
            "sensor.immich_marcos_result": {"state": "ok"},
            "local": {"state": "10", "attributes": {"current_image_id": 5, "free_slots": 0}},
            "bat": {"state": "75"},
        }

    def check(self, seconds=0, quiet=False):
        self.now += seconds
        self.health.update(heartbeat=self.now, completed=self.now)
        monitor.evaluate(self.data, self.bridge, self.states, self.now, self.env)
        emitted = {}
        for key, level, msg in monitor.notifications(self.data, quiet):
            self.data["issues"][key].update(sent=level, sent_text=msg)
            emitted[key] = level
        return emitted

    def test_battery_escalation_and_night(self):
        self.states["bat"]["state"] = "20"
        self.assertEqual(self.check(quiet=True), {})
        self.assertEqual(self.check(), {"battery20": 1})
        self.data = json.loads(json.dumps(self.data))
        self.assertEqual(self.check(), {})
        self.states["bat"]["state"] = "10"
        self.assertEqual(self.check(quiet=True), {"battery20": 2})
        self.states["bat"]["state"] = "unavailable"
        self.assertEqual(self.check(), {})
        self.states["bat"]["state"] = "60"
        self.assertEqual(self.check(quiet=True), {})
        self.assertEqual(self.check(), {"battery20": 0})
        self.assertEqual(self.check(), {})

    def test_proxy_and_ble(self):
        self.states["esp"]["state"] = "unavailable"
        self.states["local"]["state"] = "unknown"
        self.assertFalse(self.check())
        self.assertEqual(self.check(900), {"proxy": 1})
        self.assertFalse(self.check(1800))
        self.states["esp"]["state"] = "23"
        self.assertEqual(self.check(), {"proxy": 0})
        self.assertFalse(self.check(1799))
        self.assertEqual(self.check(1), {"ble20": 1})

    def test_paused_rotation_and_same_image(self):
        self.assertFalse(self.check())
        self.cfg["pause20"] = "ON"
        self.assertFalse(self.check(86400))
        self.cfg["pause20"] = "OFF"
        self.assertFalse(self.check())
        self.assertEqual(self.check(86400), {"stale20": 1})
        self.states["local"]["attributes"]["current_image_id"] = 6
        self.assertEqual(self.check(), {"stale20": 0})

    def test_sync_and_delivery(self):
        self.health["sync_errors"] = 1
        self.assertFalse(self.check())
        self.health.update(sync_errors=2, delivery={"20": "storage", "82": "account"})
        self.assertEqual(self.check(quiet=True), {"storage20": 2, "account82": 2})
        self.assertEqual(self.check(), {"sync": 1})
        self.assertFalse(self.check())
        self.health.update(sync_errors=0, delivery={})
        self.assertEqual(self.check(), {"sync": 0, "storage20": 0, "account82": 0})

    def test_no_heartbeat(self):
        monitor.evaluate(self.data, self.bridge, None, self.now+600, self.env)
        self.assertEqual([k for k, _, _ in monitor.notifications(self.data, True)], ["bridge"])

    def test_private_telegram(self):
        with patch.dict(monitor.os.environ, TELEGRAM_CHAT_ID="123", TELEGRAM_BOT_TOKEN="test"), patch.object(monitor, "api") as api:
            api.return_value = {"ok": True, "result": {"chat": {"id": 123}}}
            monitor.telegram("test", silent=True)
            self.assertTrue(api.call_args.args[1]["disable_notification"])

    def test_delivery_recovers_only_after_confirmation(self):
        self.health["delivery"] = {"20": "delivery"}
        self.assertEqual(self.check(), {"delivery20": 1})
        self.assertFalse(self.check())
        self.health["delivery"].clear()
        self.assertEqual(self.check(), {"delivery20": 0})

    def test_ha_outage_and_return(self):
        states = self.states
        self.states = None
        self.assertFalse(self.check())
        self.assertFalse(self.check(599))
        self.assertEqual(self.check(1, quiet=True), {"ha": 2})
        self.states = states
        self.assertEqual(self.check(), {"ha": 0})

    def test_failed_telegram_send_is_retried(self):
        import tempfile
        from pathlib import Path
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(monitor, "ROOT", folder))
        self.enterContext(patch.object(monitor, "read_bridge", return_value=self.bridge))
        self.enterContext(patch.object(monitor.time, "time", return_value=self.now))
        self.enterContext(patch.dict(monitor.os.environ, HA_URL="http://example.invalid",
                                     HA_TOKEN="test", ALERT_TELEGRAM="true"))
        self.health["delivery"] = {"82": "storage"}
        api = self.enterContext(patch.object(monitor, "api", return_value=[]))
        send = self.enterContext(patch.object(monitor, "telegram", side_effect=[TimeoutError(), None]))
        monitor.run()
        self.assertIn("Telegram delivery unconfirmed", api.call_args.args[1]["attributes"]["messages"])
        monitor.run()
        monitor.run()
        self.assertEqual(send.call_count, 2)
