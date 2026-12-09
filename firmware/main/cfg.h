// Настройки устройства в NVS (namespace "mic"): звук + сеть.
#pragma once
#include <stdint.h>

typedef struct {
    // звук
    int32_t gain_x10;  // дБ * 10
    int32_t hpf_hz;    // 0 = выкл
    int32_t limit;     // мягкий лимитер
    // сеть
    char ssid[33];
    char pass[65];
    char host[64];     // сервер (IP или имя)
    int32_t port;
    char token[33];    // общий ключ с сервером (пусто = без ключа)
    char name[24];     // имя устройства
    char ap_pass[65];  // пароль точки доступа настройки (< 8 символов = открытая)
} cfg_t;

extern cfg_t g_cfg;

void cfg_load(void);
void cfg_save(void);
// "ssid", "pass", ... -> 0 если ключ известен
int cfg_set(const char *key, const char *val);
