# Протокол ESP ↔ хост

Транспорт: USB/UART (через `bridge.py` → WebSocket `/ws/device`) или Wi-Fi — TCP на порт 7700,
первая строка `AUTH <token|-> <name>\n`, дальше байты ровно как по USB. Команды с сервера — строки обратно.
STAT по Wi-Fi дополнительно содержит `wifi, rssi, ip, ap, ap_clients, srv, net_drop, net_rc`;
HELLO — `name, mac, part`.

Одинаковый для USB (через мост) и, на этапе 2, для Wi-Fi: мост передаёт байты с порта
в WebSocket `/ws/device` без изменений, сервер сам режет их на кадры.

## ESP → хост: кадры

```
A5 5A | type u8 | len u16 LE | payload[len] | crc16 u16 LE
```

CRC-16/CCITT-FALSE (poly 0x1021, init 0xFFFF) по `type, len, payload`
(в Python — `binascii.crc_hqx(data, 0xFFFF)`). Всё, что между кадрами (ROM-загрузчик,
паника), сервер показывает в логе как `[raw]`.

| type | имя | payload |
|------|-----|---------|
| 0x01 | AUDIO | `u32 seq` + 512 × int16 LE, 16 кГц моно (32 мс). Пропуски `seq` = потери |
| 0x02 | STAT  | JSON раз в секунду: `up, seq, rms_db, peak_db, clipped, limited, raw_peak, raw_min, raw_max, samples, i2s_err, short, gain_db, hpf, limit, stream, heap, heap_min` |
| 0x03 | LOG   | текст (ESP_LOG и ответы на команды) |
| 0x04 | HELLO | JSON: `fw, built, idf, chip, sr, block, gain_db, hpf, limit, pins, reset` |

`raw_*` — 24-битные отсчёты микрофона до сдвига. `raw_peak`≈0 или `raw_min == raw_max` —
микрофон не отвечает (проводка / L/R / пины).

## Хост → ESP

Текстовые строки, `\n` в конце: `ping`, `hello`, `stream 0|1`, `gain <дБ 0..60>`, `hpf <Гц 0..500>`,
`limit 0|1`, `cfg`, `set <ssid|pass|host|port|token|name|ap_pass> <значение>`, `save`, `reboot` (`shift N` оставлен для совместимости = `gain (16−N)·6`).

Обработка на ESP (целые числа, C6 без FPU): 24 бит → ФВЧ 1-го порядка → усиление
(`gain 0` = старшие 16 бит из 24) → мягкий лимитер от −6 дБFS. `clipped` — сколько
отсчётов за секунду превысили шкалу до лимитера, `limited` — сколько попало в лимитер.
Настройки пишутся в NVS через 3 с после последнего изменения.
По WebSocket сервер шлёт их мосту текстовыми сообщениями, мост пишет в порт.
