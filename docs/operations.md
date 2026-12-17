# Operations and recovery

## Where the data lives

| Data | Recovery source |
| --- | --- |
| Code, documentation, dashboard generator and tests | A known working Git tag |
| Album mappings, settings and rotation history | SQLite snapshot from backup.py |
| Generated dashboard | state/marcos.json or the --dashboard command |
| Active dashboard, Studio library, paired devices and integration settings | Home Assistant backup |
| Credentials, addresses and album ID | Private password manager or encrypted configuration backup |
| Proxy firmware, actual ESPHome YAML and keys | Private backup of the ESPHome build project |
| Original photos and album membership | Immich database and media backups |

## Take a snapshot

Run `python3 backup.py` from the checkout. The script uses SQLite's online backup API, verifies the database and copies exported dashboard files into a private timestamped directory under backups/. It omits credentials, photos and edits made only in Home Assistant. The snapshot is local. Keep a separate encrypted copy off the host to cover disk failure.

## Restore on another Linux host

Clone the project or unpack the source archive. A Git bundle also works offline.

```sh
git clone /path/to/switchbot-art-frame-immich-v0.1.2.bundle switchbot-art-frame-immich
cd switchbot-art-frame-immich
```

Recover your private .env separately and copy a trusted backup directory onto the host. Keep the same Home Assistant URL and Studio destination album to preserve the existing mappings. Ensure the configured Docker network exists. Check the snapshot first. The default command leaves the live database untouched.

```sh
python3 restore.py /path/to/snapshot
docker compose down
python3 restore.py /path/to/snapshot --apply
docker compose build
docker compose run --rm sync --dry-run
docker compose up -d
```

The restore command checks the album ID and writer lock, backs up the old database when present and replaces it atomically with rotation disabled. Review the dry run before starting the service. Restore Home Assistant itself separately. Only generate a new dashboard if the restored instance does not have one.

## Album changes

The coordinator reads the source by album ID with paginated searches. It skips videos and preserves references to temporarily offline photos. A checksum or a reported edit timestamp change triggers a new preview download. The coordinator verifies album membership again before exporting an image.

Removing an item from the managed Studio album requires two complete sync passes, including manually triggered passes. If more than 30% of managed images present at the destination are missing, automatic removals stop. Check source permissions and album contents. For an intentional bulk removal, remove those entries from the Studio album manually after removing them from Immich.

Only album membership changes. Library copies and images already on physical frames remain. To withdraw a sensitive photo, change the display and review the frame and cloud copies separately. Avoid simultaneous edits to the destination while a sync is running.

## Frame storage

A Gen 1 frame has a limited local album. The coordinator checks the free slots reported by Tools and the cloud capacity before sending. Repeated uploads may consume additional slots. The dashboard warns at two or fewer free slots. When full, review and free space in the SwitchBot app before retrying. Studio's own gallery and third-party integrations have independent storage policies.

In studio_ble mode, Studio uploads a frame-specific variant. The coordinator matches its library ID to a new cloud entry and uses the cloud index for switchbot_art_frame.download_image. It verifies both the stored image list and the current image index over Bluetooth. If a different download is pending or the cloud response is ambiguous, the coordinator stops rather than guessing which image to display.

The optional bluetooth mode calls the Tools upload endpoint and requires the account in Tools plus SwitchBot Cloud. That integration may clean up remote entries during a transfer. Omitting FRAME_DELIVERY uses only Studio, without a Bluetooth download request.

## Using the dashboard

- **Frames** shows the last image reported by Studio. Pause pins the current photo against scheduled changes. Away mode also blocks manual coordinator commands. A battery warning appears at 20% or less or an estimated seven days or less. These are dashboard warnings only.
- **Settings** controls framing, orientation, priorities and local time windows. Equal start and end hours allow a full day. The scheduler skips a sleeping frame.
- **System** shows sync totals, frame storage, Studio delivery status and battery history. Sync now updates the library. It does not force a display change.

## Troubleshooting

| Symptom | Check |
| --- | --- |
| Studio reports offline | Check the Bluetooth battery and local image count. The cloud may lag behind the frame |
| A photo is in the cloud but absent from the screen | Check Studio's app account, the active proxy, frame Wi-Fi and local storage. Avoid stacking requests |
| Another download is pending | Complete that download in the app before requesting a different one |
| No battery forecast | Studio needs a history of readings. The BLE percentage works independently |
| Controls unavailable | Check Mosquitto, MQTT discovery, the immich_marcos topics and docker compose logs --tail=30 sync |
| --once fails with a lock error | Use Sync now while the service is running |
| Settings changed in .env | Recreate the container with docker compose up -d |

Before upgrading the bridge or integrations, back up SQLite and Home Assistant. Afterward run --inspect and --dry-run, then test one display change on a frame with space available.
