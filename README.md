# switchbot-art-frame-immich

Automatically sync Immich albums to SwitchBot AI Art Frames through Home Assistant, with coordinated slideshows, Bluetooth delivery, MQTT discovery and a dedicated dashboard.

Add a photo to one Immich album and let Home Assistant rotate it across two first-generation SwitchBot AI Art Frames. Each frame has its own orientation, pause control and schedule. A shared history helps keep the same photo off both screens.

This project builds on **[Art Frame Studio by dnlbbrg](https://github.com/dnlbbrg/art-frame-studio)**. Studio provides the image library, editing, frame-specific rendering and SwitchBot cloud uploads. **[SwitchBot Art Frame Tools by se0siris](https://github.com/se0siris/ha-switchbot-art-frame)** provides the Bluetooth actions that let each frame download and display a photo. Both integrations are installed separately. Please credit and support their maintainers.

## What this repository adds

- Incremental sync from one Immich album to a dedicated Studio album. SQLite tracks asset versions, retries and album membership across restarts.
- A two-frame scheduler with staggered changes, quiet hours, pause, away mode and a preference for new photos.
- A delivery check that matches the selected Studio image to its SwitchBot cloud index and verifies that index against the frame's Bluetooth report.
- Optional [Home Assistant and Telegram alerts](docs/monitoring.md) for outages, low batteries, sync failures and recovery.
- MQTT discovery, a separate Home Assistant dashboard, battery and storage warnings, a local backup script and isolated tests.
- An optional [ESPHome proxy configuration](esphome/README.md) for a NodeMCU-32S near the frames.

## Why the Bluetooth step matters

In our Gen 1 setup, a cloud upload could leave a photo waiting for someone to tap Download in the SwitchBot app. The recommended `studio_ble` mode automates that last step. Bluetooth tells the frame which photo to fetch. The frame downloads the image over its own Wi-Fi connection.

```mermaid
flowchart LR
    I[Immich album] -->|Previews| D[Docker coordinator]
    D -->|Import and select| S[Art Frame Studio]
    S -->|Rendered JPEG| C[SwitchBot cloud]
    S -->|Cloud image index| D
    D -->|Download request| T[Art Frame Tools]
    T -->|Bluetooth via ESP32| F[Frame]
    C -->|Wi-Fi download| F
    F -->|Displayed image ID| T
    H[Home Assistant dashboard] <-->|MQTT| D
```

Import and display run on separate schedules. Only selected images go to SwitchBot. A cloud status of *offline* does not block the Bluetooth workflow. In `studio_ble` mode the bridge records new uploads and can reuse matching copies. Set `FRAME_AUTO_SPACE=true` to let it free a slot when needed. It skips untracked photos and checks the current display before removal. See [storage and delivery limits](docs/operations.md#frame-storage).

## Tested setup

| Component | Version or configuration |
| --- | --- |
| Immich | 3.2.2, using the 3.2 metadata search API |
| Home Assistant Core | 2026.12.2 |
| Art Frame Studio | 0.3.0 |
| SwitchBot Art Frame Tools | 0.9.0 |
| Frames | Two 13.3-inch SwitchBot AI Art Frames, first generation |
| Bluetooth | ESP32 with active ESPHome proxy connections |
| Host | Linux, Docker Compose v2, Mosquitto |

The code uses Studio's panel WebSocket commands. Check compatibility after upgrading a dependency. Other frame generations and sizes have not been tested here.

## Set up Home Assistant

1. Configure [MQTT discovery](https://www.home-assistant.io/integrations/mqtt/) with the default discovery prefix. This project assumes one deployment per broker.
2. Install [Art Frame Studio](https://github.com/dnlbbrg/art-frame-studio#install), enter the SwitchBot API token and secret, and link the SwitchBot app account in Studio so the coordinator can read each cloud album. Set the physical orientations in Studio.
3. Pair both devices with [SwitchBot Bluetooth](https://www.home-assistant.io/integrations/switchbot/). Use an adapter in range or the [optional ESPHome proxy](esphome/README.md).
4. Install [SwitchBot Art Frame Tools](https://github.com/se0siris/ha-switchbot-art-frame#install). Configure each device and confirm that both Local images sensors report counts. Downloading with `download_image` works without signing into Tools. For automatic cleanup, select **Reconfigure** on each Tools entry and link the SwitchBot app account there as well. Without it, Tools can delete locally while the cloud album stays full. The tested installation also had SwitchBot Cloud configured.
5. Turn off other scheduled slideshows on these frames while using the coordinator.

## Install the bridge

Run these commands from a new checkout. The container runs as UID and GID 1000 and needs write access to state/. The Compose file uses an existing Docker network with access to Immich, Home Assistant and the broker.

```sh
mkdir -m 700 state
install -m 600 .env.example .env
python3 configure.py
```

The helper prompts for four credentials without echo. Edit the remaining settings in `.env`. Keep your existing file when upgrading.

| Setting | Value |
| --- | --- |
| IMMICH_URL | Immich base URL reachable from Docker, without /api |
| IMMICH_PUBLIC_URL | Browser-facing Immich URL for the dashboard link |
| IMMICH_ALBUM | UUID at the end of the source album URL |
| IMMICH_NETWORK | Existing Docker network, defaults to docker_default |
| IMMICH_KEY | Key with album.read, asset.read and asset.view permissions for an account that can access the album |
| HA_URL | Home Assistant base URL reachable from Docker, without /api |
| HA_TOKEN | Long-lived administrator token required by Studio's upload endpoint |
| MQTT_HOST, MQTT_PORT | Broker hostname and port |
| MQTT_USER, MQTT_PASSWORD | Broker credentials |
| MQTT_TLS | Set to true for TLS with a trusted certificate and TLS port |
| DESTINATION | Unique name for a dedicated Studio album |
| FRAME_20, FRAME_82 | Exact Studio names. The numbers are stable internal labels, not required hardware suffixes |
| LABEL_20, LABEL_82 | Optional dashboard labels |
| FRAME_DELIVERY | Uncomment studio_ble for automatic Gen 1 downloads |
| FRAME_AUTO_SPACE | Defaults to false. Enable only with Studio 0.3.0 and Tools 0.9.0 or compatible versions. See [frame storage](docs/operations.md#frame-storage). |
| INTERVAL_SECONDS, TZ | Album polling interval and local scheduling time zone |
| UI_LANGUAGE | en by default, es for the Spanish dashboard and MQTT labels |

### Check the setup and import

```sh
docker compose build
docker compose run --rm sync --inspect
docker compose run --rm sync --create-album
docker compose run --rm sync --dry-run
```

Check names, orientations and photo counts. Creating the album leaves an existing matching album untouched. The dry run reads metadata without downloading photos or modifying Home Assistant.

```sh
docker compose run --rm sync --once
docker compose up -d
docker compose logs --tail=20 sync
```

After MQTT discovery completes, install the separate dashboard.

```sh
docker compose run --rm sync --install-dashboard
```

Open `/dashboard-marcos/marcos`. The dashboard starts hidden from the sidebar and restricted to administrators. The installer refuses to overwrite an existing dashboard. For updates, export the active configuration first, run `--dashboard` and compare the generated `state/marcos.json` before applying it in Home Assistant.

### First display test

Press **Next** on one frame with a free slot. Wait for the Last command sensor to report a displayed image. A physical refresh can take a minute. Direct sends from Studio's gallery bypass this coordinator and may still need a manual download.

Automatic rotation starts off and remembers its setting after restarts. The defaults alternate the two frames every two hours between 08:00 and 23:00. Each frame changes every four hours. Use **Fit** to keep the whole picture or **Fill** to allow cropping.

## Maintenance and privacy

Read the [operations guide](docs/operations.md) for backups, album removals, troubleshooting and recovery. Keep credentials, generated dashboards, SQLite data, ESPHome secrets and firmware outside Git. Docker administrators can read container environment variables. Use trusted networks or HTTPS and MQTT over TLS. Restrict command topics to authorized clients.

## Tests

Run `./test.sh` with Docker. It builds a separate test image, runs a temporary Mosquitto broker without LAN access and uses simulated Immich and Home Assistant servers. No personal photos or `.env` file are required. The initial build downloads Docker images and Python dependencies. GitHub Actions runs the same suite on pushes and pull requests.

## Credits

- [dnlbbrg / Art Frame Studio](https://github.com/dnlbbrg/art-frame-studio) and the author's [setup guide](https://alles-automatisch.de/lernen/art-frame-studio) for the library and rendering pipeline.
- [se0siris / SwitchBot Art Frame Tools](https://github.com/se0siris/ha-switchbot-art-frame) for Gen 1 image management and Bluetooth download support.
- [Immich](https://github.com/immich-app/immich), [Home Assistant](https://github.com/home-assistant/core), [ESPHome](https://github.com/esphome/esphome) and [Eclipse Mosquitto](https://github.com/eclipse-mosquitto/mosquitto) for the underlying services.

This is an independent integration project. The upstream projects retain their own licenses.

## License

[Apache License 2.0](LICENSE).
