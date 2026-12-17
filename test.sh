#!/bin/sh
set -eu
cd "$(dirname "$0")"
image="switchbot-art-frame-immich-test:local"
docker build -t "$image" .
broker=$(docker run --rm -d --network none eclipse-mosquitto:2)
trap 'docker stop "$broker" >/dev/null' EXIT
docker run --rm --network "container:$broker" -e ISOLATED_TEST=yes \
  -v "$PWD/test_control.py:/app/test_control.py:ro" -v "$PWD/test_sync.py:/app/test_sync.py:ro" \
  -v "$PWD/test_mqtt.py:/app/test_mqtt.py:ro" -v "$PWD/test_backup.py:/app/test_backup.py:ro" \
  -v "$PWD/restore.py:/app/restore.py:ro" -v "$PWD/backup.py:/app/backup.py:ro" --entrypoint python "$image" -B -m unittest -v
