// Канал ESP -> хост: кадры поверх UART0 и USB-Serial-JTAG одновременно.
// Формат кадра (см. docs/protocol.md):
//   A5 5A | type u8 | len u16 LE | payload[len] | crc16 LE (CCITT по type,len,payload)
// Хост -> ESP: текстовые команды, строки через '\n'. Кадры дублируются в сеть (net.c).
#pragma once
#include <stddef.h>
#include <stdint.h>

enum {
    FRAME_AUDIO = 0x01,  // u32 seq + int16 LE PCM, 16 кГц моно
    FRAME_STAT  = 0x02,  // JSON, раз в секунду
    FRAME_LOG   = 0x03,  // текст лога
    FRAME_HELLO = 0x04,  // JSON с описанием устройства
};

typedef void (*link_cmd_cb)(char *line);

void link_init(link_cmd_cb on_cmd);
// Кадр из двух кусков payload (второй может быть NULL) — чтобы не копировать аудио.
void link_send(uint8_t type, const void *p1, size_t n1, const void *p2, size_t n2);
void link_printf(uint8_t type, const char *fmt, ...) __attribute__((format(printf, 2, 3)));
// команда, пришедшая не через UART/USB (из сети)
void link_on_cmd(char *line);
// приёмник копии каждого кадра (сеть); вызывается под замком, не должен блокировать
typedef void (*link_tap_cb)(const uint8_t *frame, size_t n);
void link_set_tap(link_tap_cb cb);
