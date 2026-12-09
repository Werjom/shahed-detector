#include "cfg.h"

#include <stdlib.h>
#include <string.h>

#include "nvs.h"
#include "nvs_flash.h"
#include "sdkconfig.h"

cfg_t g_cfg = {
    .gain_x10 = CONFIG_MIC_GAIN_DB * 10,
    .hpf_hz = CONFIG_MIC_HPF_HZ,
    .limit = 1,
    .host = CONFIG_NET_DEFAULT_HOST,
    .port = CONFIG_NET_DEFAULT_PORT,
    .name = "balcony",
    .ap_pass = CONFIG_NET_AP_PASS,
};

#define STR_FIELDS(X) X(ssid) X(pass) X(host) X(token) X(name) X(ap_pass)
#define I32_FIELDS(X) X(gain_x10) X(hpf_hz) X(limit) X(port)

void cfg_load(void)
{
    esp_err_t err = nvs_flash_init();
    if (err == ESP_ERR_NVS_NO_FREE_PAGES || err == ESP_ERR_NVS_NEW_VERSION_FOUND) {
        nvs_flash_erase();
        nvs_flash_init();
    }
    nvs_handle_t h;
    if (nvs_open("mic", NVS_READONLY, &h) != ESP_OK) return;
    size_t n;
#define LOAD_S(f) n = sizeof g_cfg.f; nvs_get_str(h, #f, g_cfg.f, &n);
#define LOAD_I(f) nvs_get_i32(h, #f, &g_cfg.f);
    STR_FIELDS(LOAD_S)
    I32_FIELDS(LOAD_I)
    nvs_close(h);
}

void cfg_save(void)
{
    nvs_handle_t h;
    if (nvs_open("mic", NVS_READWRITE, &h) != ESP_OK) return;
#define SAVE_S(f) nvs_set_str(h, #f, g_cfg.f);
#define SAVE_I(f) nvs_set_i32(h, #f, g_cfg.f);
    STR_FIELDS(SAVE_S)
    I32_FIELDS(SAVE_I)
    nvs_commit(h);
    nvs_close(h);
}

int cfg_set(const char *key, const char *val)
{
#define SET_S(f) if (!strcmp(key, #f)) { strlcpy(g_cfg.f, val, sizeof g_cfg.f); return 0; }
    STR_FIELDS(SET_S)
    if (!strcmp(key, "port")) {
        int p = atoi(val);
        if (p <= 0 || p > 65535) return -1;
        g_cfg.port = p;
        return 0;
    }
    return -1;
}
