#!/usr/bin/env bash
# Собрать приложение «Слухач» (arm64) и выложить на сайт: https://<server>:8450/dl/slukhach.apk
# Адрес сервера по умолчанию: SHAHED_SERVER (можно положить в tools/local.env, он не в git).
# Номер версии: +1 к build-номеру в app/pubspec.yaml (иначе Android не поставит обновление поверх).
set -euo pipefail
cd "$(dirname "$0")/.."
[ -f tools/local.env ] && . tools/local.env
: "${SHAHED_SERVER:=https://localhost:8450}"
v=$(grep -E '^version:' app/pubspec.yaml | sed -E 's/.*\+([0-9]+)/\1/')
n=$((v + 1)); sed -i -E "s/^(version: [0-9.]+)\+[0-9]+/\1+$n/" app/pubspec.yaml
./tools/flutter.sh build apk --release --target-platform android-arm64 --dart-define=SHAHED_SERVER="$SHAHED_SERVER"
cp app/build/app/outputs/flutter-apk/app-release.apk bridge/slukhach.apk
echo "готово: build $n -> bridge/slukhach.apk"
