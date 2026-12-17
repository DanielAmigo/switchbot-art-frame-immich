#!/bin/sh
set -eu
cd "$(dirname "$0")"
image="switchbot-art-frame-immich-test:local"
docker build -t "$image" .
broker=$(docker run --rm -d --network none eclipse-mosquitto:2)
trap 'docker stop "$broker" >/dev/null' EXIT
# Probe the isolated broker before launching the tests on slower runners.
attempt=0
until docker exec "$broker" mosquitto_pub -h 127.0.0.1 -t test/ready -m ready -q 1; do
  attempt=$((attempt + 1))
  if [ "$attempt" -ge 20 ]; then
    docker logs "$broker"
    exit 1
  fi
  sleep 1
done
docker run --rm --network "container:$broker" -e ISOLATED_TEST=yes \
  -v "$PWD/monitor.py:/app/monitor.py:ro" -v "$PWD/test_monitor.py:/app/test_monitor.py:ro" \
  -v "$PWD/test_control.py:/app/test_control.py:ro" -v "$PWD/test_sync.py:/app/test_sync.py:ro" \
  -v "$PWD/test_mqtt.py:/app/test_mqtt.py:ro" -v "$PWD/test_backup.py:/app/test_backup.py:ro" \
  -v "$PWD/restore.py:/app/restore.py:ro" -v "$PWD/backup.py:/app/backup.py:ro" --entrypoint python "$image" -B -m unittest -v
