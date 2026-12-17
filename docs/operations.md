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
git clone /path/to/switchbot-art-frame-immich-v0.3.0.bundle switchbot-art-frame-immich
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

With `FRAME_DELIVERY=studio_ble`, the bridge records each newly observed upload in SQLite under its source album and physical device. Existing photos, including photos uploaded before this upgrade, are untracked. Keep the database when moving the service.

A matching tracked photo with the same framing and orientation can be displayed using the SwitchBot Bluetooth next and previous buttons. Intermediate images may appear briefly. The bridge checks each step against a fresh local inventory. Leave both buttons enabled and avoid concurrent slideshows or app changes while a transfer is in progress.

To enable automatic cleanup, set `FRAME_AUTO_SPACE=true` in the private .env and run `docker compose up -d`. Link the SwitchBot app account in both Studio and each Tools entry. Before deleting, the bridge checks that Tools can fetch the selected cloud picture. A failed check leaves the slot intact. The default is off. At capacity the bridge selects the oldest eligible upload it recorded for this frame. It checks the album ID, local index, Studio image ID, deletion status and current display again, then asks Tools to remove that single index. If the cloud copy remains, it requests removal by exact album ID in Studio. The bridge never deletes Immich originals to make room.

If no safe candidate exists, check the dashboard and free space manually. A lost deletion response leaves a recovery record. Subsequent attempts check both inventories before continuing and never repeat an uncertain local deletion. If the same entry remains, verify the displayed photo and remove that specific stale copy in the app before retrying. Do not clear the database to resolve a storage warning.

Scheduled delivery retries run after approximately 2, 5 and 15 minutes within the active window. The selected image survives a restart. Automatic retries respect pause, vacation and rotation settings. With rotation off, use Next to resume a failed transfer manually.

In studio_ble mode, Studio uploads a frame-specific variant. The coordinator matches its library ID to a new cloud entry and uses the cloud index for switchbot_art_frame.download_image. It verifies both the stored image list and the current image index over Bluetooth. If a different download is pending or the cloud response is ambiguous, the coordinator stops rather than guessing which image to display.

The optional bluetooth mode calls the Tools upload endpoint and requires the account in Tools plus SwitchBot Cloud. That integration may clean up remote entries during a transfer. Omitting FRAME_DELIVERY uses only Studio, without a Bluetooth download request.

## Using the dashboard

- **Frames** shows the last image reported by Studio. Pause pins the current photo against scheduled changes. Away mode also blocks manual coordinator commands. A battery warning appears at 20% or less or an estimated seven days or less. The optional [monitor](monitoring.md) also sends battery percentage alerts to Telegram.
- **Settings** controls framing, orientation, priorities and local time windows. Equal start and end hours allow a full day. The scheduler skips a sleeping frame.
- **System** shows active alerts when monitoring is enabled, sync totals, frame storage, Studio delivery status and battery history. Sync now updates the library. It does not force a display change.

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
