#!/bin/sh
# BlueMap exits 0 even when it could not load the map, so check that it wrote to it.
set -eu

map=/web/maps/overworld/settings.json
touch /tmp/started

java -jar cli.jar -b -g -c /config -v "$MINECRAFT_VERSION" -r &
pid=$!
trap 'kill -TERM "$pid"; wait "$pid"; exit 143' TERM INT
wait "$pid"

if [ ! "$map" -nt /tmp/started ]; then
  echo "BlueMap did not load the map" >&2
  exit 1
fi
