#!/usr/bin/env bash
# Сборка прошивки в докере ESP-IDF. Результат: out/shahed-c6-merged.bin (пишется с адреса 0x0).
set -euo pipefail
cd "$(dirname "$0")"
IMG=${IDF_IMAGE:-espressif/idf:v5.4.2}
docker run --rm -u "$(id -u):$(id -g)" -e HOME=/tmp -v "$PWD":/project -w /project "$IMG" \
  bash -c 'idf.py build && \
    cd build && python -m esptool --chip esp32c6 merge_bin -o ../out/shahed-c6-merged.bin @flash_args && cp shahed_mic.bin ../out/shahed-c6-app.bin'
ls -l out/
