# Optional Bluetooth proxy

A nearby ESP32 lets Home Assistant reach the frames when the server is too far away for Bluetooth. One proxy can serve both frames. A working adapter or another active proxy in range is enough.

[frame-proxy.yaml](frame-proxy.yaml) is a reference for a dedicated NodeMCU-32S, based on the [ESPHome Bluetooth proxy documentation](https://esphome.io/components/bluetooth_proxy/). It enables three active connection slots, Wi-Fi signal and uptime diagnostics, an encrypted native API and [encrypted OTA updates](https://esphome.io/components/ota/esphome/). The OTA service inherits the API encryption key. The template was validated with ESPHome 2026.12.1. It is not a copy of the firmware or secrets on the original device.

## New device

1. Install ESPHome and enter this directory.
2. Copy the example to a private file and set the Wi-Fi network and password. Generate a unique base64-encoded 32-byte API key and save it securely.
3. Validate the configuration. Check the board type before compiling.

```sh
install -m 600 example-secrets.yaml secrets.yaml
openssl rand -base64 32
# Edit secrets.yaml locally before running the next commands.
esphome config frame-proxy.yaml
esphome compile frame-proxy.yaml
```

For a new board, flash the build over USB with ESPHome Device Builder. In Home Assistant add the ESPHome device using its IP address, port 6053 and API encryption key. Verify it appears in Bluetooth as a connectable remote adapter. Pair both frames through SwitchBot Bluetooth.

## Existing device

Keep the original YAML, secrets and a firmware backup. Do not flash this template onto a working proxy to follow the project. Changing the device name, API key, board settings or OTA method can interrupt access. For an existing ESPHome node, merge only the missing proxy settings into its original configuration.

Keep secrets.yaml, .esphome/ and compiled firmware out of Git. The proxy uses standard ESPHome components and contains no custom firmware code from this project.
