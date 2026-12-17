# Frame alerts

The optional Linux monitor runs independently of the bridge container. It reads a heartbeat and delivery results from the bridge database, checks Home Assistant sensors and publishes the open incident count and messages to `sensor.immich_marcos_alerts`. The **System** view displays the count and details. It flags a monitor that has stopped checking in for five minutes.

The dashboard is administrator-only by default. Home Assistant entity permissions still apply to the underlying sensor. Anyone who can read that sensor can see incident details. The monitor does not create household-wide persistent notifications. Telegram messages contain short status summaries without photo data, album IDs or credentials.

## Installation

Use a Linux user with systemd, Python 3.11 or newer, time zone data, access to the project state directory and network access to Home Assistant. The host must be able to reach HA_URL. Use plain environment assignments compatible with Docker Compose and systemd. The unit runs from a checkout path without spaces.

1. Copy `systemd/monitor.example` to `.env.monitor` and replace the example entities with your uptime, Local images and battery sensors. Remove any optional sensor setting you do not use. Leave the MQTT sync status entity at its default ID.
2. Set `FRAME_MONITOR=true` in `.env`. Rebuild the bridge and regenerate the dashboard as described in the README. Preserve custom cards when updating an existing dashboard.
3. For Telegram, start a private chat with your bot and store `TELEGRAM_BOT_TOKEN` and `TELEGRAM_CHAT_ID` in `.env.telegram` with mode 600. Only a positive private chat ID is accepted. Set `ALERT_TELEGRAM=true` in `.env.monitor`. An existing private environment file can be referenced in the installed unit instead. Keep these values outside the bridge container.
4. Install the user units from the project root.

```sh
chmod 600 .env .env.monitor
docker compose up -d --build
mkdir -p ~/.config/systemd/user
sed "s|__ROOT__|$PWD|g" systemd/art-frame-monitor.service > ~/.config/systemd/user/art-frame-monitor.service
cp systemd/art-frame-monitor.timer ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable --now art-frame-monitor.timer
systemctl --user list-timers art-frame-monitor.timer
journalctl --user -u art-frame-monitor.service -n 10
```

Check user lingering with `loginctl show-user "$USER" -p Linger`. Without it the timer may stop after logout. To disable the monitor, stop and disable the timer with `systemctl --user disable --now art-frame-monitor.timer`.

With the same environment variables loaded, `python3 monitor.py --dry-run` evaluates checks without writing state or sending messages. `python3 monitor.py --test` explicitly sends one silent test to the configured Telegram chat. The timer never calls the test command.

## What triggers a message

| Check | Trigger |
| --- | --- |
| Bridge | No heartbeat for 10 minutes, or unavailable through MQTT for 10 minutes |
| Home Assistant | Unreachable for 10 minutes |
| Import | Two consecutive failed cycles, or more than 10 minutes past the expected completion |
| Proxy | The configured uptime or connectivity sensor is unavailable for 15 minutes |
| Bluetooth | The local image sensor is unavailable for 30 minutes while the proxy is reachable |
| Battery | At most 20%, escalated at 10% |
| Display | Same observed local index for 24 hours with rotation active and no pause or vacation |
| Delivery | Scheduled retries exhausted, or failure of a command with automatic retries off |
| Storage and account | Failed cleanup, failed Tools account check during cleanup or an unhealthy Studio account detected during sync |

The timer checks once a minute. Critical alerts include service outages, stalled synchronization, battery at 10% or below, storage failures and account errors. Routine messages and recoveries wait between 23:00 and 08:00 in TZ. An incident that clears during quiet hours before any alert was sent produces no message. The monitor persists notification history in `state/incidents.json` and retries unconfirmed sends. A photo delivery incident clears after a successful delivery. Capacity alone never triggers an alert.

These checks observe reported sensor states. A stale but available Bluetooth sensor can delay detection. Studio cloud online status is ignored. If the entire host or its internet connection fails, Telegram requires an independent external monitor to report that outage in real time.
