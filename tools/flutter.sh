#!/usr/bin/env bash
# Flutter в докере (SDK + Android SDK). Кеши pub/gradle — в томах, чтобы не качать каждый раз.
# ./tools/flutter.sh build apk --release
set -e
# Тома gradle/android-sdk хранятся архивом на HDD (2026-11-19) — восстановить, если их нет
for v in shahed-gradle shahed-android-sdk; do
  a=/srv/hdd/backups/docker-volumes/$v.tar
  if ! docker volume inspect "$v" >/dev/null 2>&1 && [ -f "$a" ]; then
    echo "Восстанавливаю том $v из $a ..."
    docker volume create "$v" >/dev/null
    docker run --rm -v "$v":/v -v /srv/hdd/backups/docker-volumes:/b:ro caddy:2-alpine tar xf "/b/$v.tar" -C /v
  fi
done
cd "$(dirname "$0")/../app"
docker run --rm -v "$PWD":/w -w /w -v shahed-pub-cache:/root/.pub-cache -v shahed-gradle:/root/.gradle -v shahed-android-sdk:/opt/android-sdk-linux \
  ghcr.io/cirruslabs/flutter:stable bash -c "git config --global --add safe.directory '*'; flutter $*; chown -R $(id -u):$(id -g) /w"
