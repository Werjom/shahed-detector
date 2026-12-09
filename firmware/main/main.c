// INMP441 -> I2S -> [ФВЧ -> усиление -> мягкий лимитер] -> кадры PCM 16 кГц / 16 бит на хост.
// Раз в секунду — STAT (уровни, ошибки, память), по команде `hello` — HELLO.
// Обработка на целых числах: у ESP32-C6 нет FPU. Настройки хранятся в NVS (cfg.c).
// Кадры идут в USB/UART и, если есть Wi-Fi, на сервер по TCP (net.c).
#include <math.h>
#include <stdlib.h>
#include <string.h>

#include "driver/i2s_std.h"
#include "esp_app_desc.h"
#include "esp_log.h"
#include "esp_system.h"
#include "esp_timer.h"
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "cfg.h"
#include "esp_mac.h"
#include "esp_ota_ops.h"
#include "link.h"
#include "net.h"
#include "sdkconfig.h"

#define SAMPLE_RATE 16000
#define BLOCK       512  // 32 мс
#define LIM_T       16384  // порог мягкого лимитера (−6 дБFS)

static const char *TAG = "mic";

static i2s_chan_handle_t s_rx;

static volatile bool s_stream = true;
static int64_t s_cfg_dirty_at;  // когда изменили (для отложенной записи во флеш)

// коэффициенты, пересчитываются при смене настроек
static volatile int32_t s_gain_q12;  // 10^(dB/20) * 4096
static volatile int32_t s_hpf_a_q30; // exp(-2π fc / fs) в Q30, 0 = выкл

static void cfg_apply(void)
{
    s_gain_q12 = (int32_t)lroundf(powf(10.0f, g_cfg.gain_x10 / 200.0f) * 4096.0f);
    s_hpf_a_q30 = g_cfg.hpf_hz > 0
                      ? (int32_t)lroundf(expf(-2.0f * (float)M_PI * g_cfg.hpf_hz / SAMPLE_RATE) * (1 << 30))
                      : 0;
}

static void cfg_changed(void)
{
    cfg_apply();
    s_cfg_dirty_at = esp_timer_get_time();
}

// статистика за текущую секунду, пишет audio_task, читает stat_task
static struct {
    uint64_t sum_sq;
    uint32_t n, peak, clipped, limited, raw_peak;
    int32_t raw_min, raw_max;
} s_acc;
static uint32_t s_seq, s_i2s_err, s_short_reads;

static void send_hello(void)
{
    const esp_app_desc_t *app = esp_app_get_description();
    uint8_t mac[6];
    esp_read_mac(mac, ESP_MAC_WIFI_STA);
    link_printf(FRAME_HELLO,
                "{\"name\":\"%s\",\"mac\":\"%02x%02x%02x%02x%02x%02x\",\"part\":\"%s\","
                "\"fw\":\"%s\",\"built\":\"%s %s\",\"idf\":\"%s\",\"chip\":\"esp32c6\","
                "\"sr\":%d,\"block\":%d,\"gain_db\":%.1f,\"hpf\":%ld,\"limit\":%ld,"
                "\"pins\":{\"sck\":%d,\"ws\":%d,\"sd\":%d},\"reset\":%d}",
                g_cfg.name, mac[0], mac[1], mac[2], mac[3], mac[4], mac[5],
                esp_ota_get_running_partition()->label,
                app->version, app->date, app->time, app->idf_ver, SAMPLE_RATE, BLOCK,
                g_cfg.gain_x10 / 10.0, (long)g_cfg.hpf_hz, (long)g_cfg.limit, CONFIG_MIC_SCK_GPIO,
                CONFIG_MIC_WS_GPIO, CONFIG_MIC_SD_GPIO, esp_reset_reason());
}

static void on_cmd(char *line)
{
    char *arg = strchr(line, ' ');
    if (arg) *arg++ = 0;

    if (!strcmp(line, "ping")) {
        link_printf(FRAME_LOG, "pong");
    } else if (!strcmp(line, "hello")) {
        send_hello();
    } else if (!strcmp(line, "stream") && arg) {
        s_stream = atoi(arg) != 0;
        link_printf(FRAME_LOG, "stream=%d", s_stream);
    } else if (!strcmp(line, "gain") && arg) {
        int v = (int)lroundf(strtof(arg, NULL) * 10);
        if (v >= 0 && v <= 600) g_cfg.gain_x10 = v, cfg_changed();
        link_printf(FRAME_LOG, "gain=%.1f dB", g_cfg.gain_x10 / 10.0);
    } else if (!strcmp(line, "shift") && arg) {  // старая команда: 16 - N ступеней по 6 дБ
        int v = atoi(arg);
        if (v >= 6 && v <= 16) g_cfg.gain_x10 = (16 - v) * 60, cfg_changed();
        link_printf(FRAME_LOG, "gain=%.1f dB", g_cfg.gain_x10 / 10.0);
    } else if (!strcmp(line, "hpf") && arg) {
        int v = atoi(arg);
        if (v >= 0 && v <= 500) g_cfg.hpf_hz = v, cfg_changed();
        link_printf(FRAME_LOG, "hpf=%ld Hz", (long)g_cfg.hpf_hz);
    } else if (!strcmp(line, "limit") && arg) {
        g_cfg.limit = atoi(arg) != 0;
        cfg_changed();
        link_printf(FRAME_LOG, "limit=%ld", (long)g_cfg.limit);
    } else if (!strcmp(line, "set") && arg) {  // set ssid Моя сеть / set pass ... / set host 192.168.1.44
        char *val = strchr(arg, ' ');
        if (val) *val++ = 0;
        if (cfg_set(arg, val ? val : "") == 0)
            link_printf(FRAME_LOG, "%s set (save — записать и перезагрузить)", arg);
        else
            link_printf(FRAME_LOG, "set: ключи ssid pass host port token name ap_pass");
    } else if (!strcmp(line, "cfg")) {
        link_printf(FRAME_LOG, "cfg ssid=\"%s\" pass=%s host=%s port=%ld name=%s token=%s gain=%.1f hpf=%ld limit=%ld",
                    g_cfg.ssid, g_cfg.pass[0] ? "***" : "-", g_cfg.host, (long)g_cfg.port, g_cfg.name,
                    g_cfg.token[0] ? "***" : "-", g_cfg.gain_x10 / 10.0, (long)g_cfg.hpf_hz, (long)g_cfg.limit);
    } else if (!strcmp(line, "save")) {
        cfg_save();
        link_printf(FRAME_LOG, "saved, rebooting");
        vTaskDelay(pdMS_TO_TICKS(200));
        esp_restart();
    } else if (!strcmp(line, "reboot")) {
        link_printf(FRAME_LOG, "rebooting");
        if (s_cfg_dirty_at) cfg_save();
        vTaskDelay(pdMS_TO_TICKS(100));
        esp_restart();
    } else {
        link_printf(FRAME_LOG, "unknown cmd: %s", line);
    }
}

static void mic_init(void)
{
    i2s_chan_config_t cc = I2S_CHANNEL_DEFAULT_CONFIG(I2S_NUM_0, I2S_ROLE_MASTER);
    cc.dma_desc_num = 12;  // ~190 мс запаса на заминки Wi-Fi
    cc.dma_frame_num = 256;
    ESP_ERROR_CHECK(i2s_new_channel(&cc, NULL, &s_rx));

    i2s_std_config_t sc = {
        .clk_cfg = I2S_STD_CLK_DEFAULT_CONFIG(SAMPLE_RATE),
        .slot_cfg = I2S_STD_PHILIPS_SLOT_DEFAULT_CONFIG(I2S_DATA_BIT_WIDTH_32BIT, I2S_SLOT_MODE_MONO),
        .gpio_cfg = {
            .mclk = I2S_GPIO_UNUSED,
            .bclk = CONFIG_MIC_SCK_GPIO,
            .ws = CONFIG_MIC_WS_GPIO,
            .dout = I2S_GPIO_UNUSED,
            .din = CONFIG_MIC_SD_GPIO,
        },
    };
#if CONFIG_MIC_RIGHT_CHANNEL
    sc.slot_cfg.slot_mask = I2S_STD_SLOT_RIGHT;
#else
    sc.slot_cfg.slot_mask = I2S_STD_SLOT_LEFT;
#endif
    ESP_ERROR_CHECK(i2s_channel_init_std_mode(s_rx, &sc));
    ESP_ERROR_CHECK(i2s_channel_enable(s_rx));
}

// мягкое колено: выше LIM_T растёт асимптотически к 32767
static inline int32_t soft_limit(int32_t v)
{
    int32_t a = v < 0 ? -v : v;
    if (a <= LIM_T) return v;
    int32_t room = 32767 - LIM_T, e = a - LIM_T;
    int32_t o = LIM_T + (int32_t)((int64_t)e * room / (e + room));
    return v < 0 ? -o : o;
}

static void audio_task(void *arg)
{
    static int32_t raw[BLOCK];
    static int16_t pcm[BLOCK];
    int32_t hp_x1 = 0, hp_y1 = 0;  // состояние ФВЧ (24-бит домен)
    bool first = true;

    for (;;) {
        size_t got = 0;
        esp_err_t err = i2s_channel_read(s_rx, raw, sizeof raw, &got, pdMS_TO_TICKS(1000));
        if (err != ESP_OK) {
            s_i2s_err++;
            continue;
        }
        if (got != sizeof raw) {
            s_short_reads++;
            continue;
        }

        int32_t g = s_gain_q12, a = s_hpf_a_q30;
        bool lim = g_cfg.limit;
        uint64_t sum_sq = 0;
        uint32_t peak = 0, clipped = 0, limited = 0, raw_peak = 0;
        int32_t rmin = INT32_MAX, rmax = INT32_MIN;
        if (first) hp_x1 = hp_y1 = raw[0] >> 8, first = false;

        for (int i = 0; i < BLOCK; i++) {
            int32_t x = raw[i] >> 8;  // 24 значащих бита
            if (x < rmin) rmin = x;
            if (x > rmax) rmax = x;
            uint32_t ra = x < 0 ? -x : x;
            if (ra > raw_peak) raw_peak = ra;

            // ФВЧ 1-го порядка: y = a * (y1 + x - x1)
            int32_t y = x;
            if (a) {
                y = (int32_t)(((int64_t)a * (hp_y1 + x - hp_x1)) >> 30);
                hp_x1 = x;
                hp_y1 = y;
            }
            // усиление: 24 -> 16 бит (>>8) и Q12
            int32_t v = (int32_t)(((int64_t)y * g) >> 20);
            int32_t av = v < 0 ? -v : v;
            if (av > 32767) clipped++;
            if (lim) {
                if (av > LIM_T) limited++;
                v = soft_limit(v);
            }
            if (v > 32767) v = 32767;
            if (v < -32768) v = -32768;
            pcm[i] = v;
            uint32_t pa = v < 0 ? -v : v;
            if (pa > peak) peak = pa;
            sum_sq += (int64_t)v * v;
        }
        if (!a) hp_x1 = hp_y1 = raw[BLOCK - 1] >> 8;  // чтобы включение ФВЧ было без щелчка

        s_acc.sum_sq += sum_sq;
        s_acc.n += BLOCK;
        s_acc.clipped += clipped;
        s_acc.limited += limited;
        if (peak > s_acc.peak) s_acc.peak = peak;
        if (raw_peak > s_acc.raw_peak) s_acc.raw_peak = raw_peak;
        if (rmin < s_acc.raw_min) s_acc.raw_min = rmin;
        if (rmax > s_acc.raw_max) s_acc.raw_max = rmax;

        uint32_t seq = s_seq++;
        if (s_stream) link_send(FRAME_AUDIO, &seq, sizeof seq, pcm, sizeof pcm);
    }
}

static float to_db(double v)
{
    return v > 0 ? 20.0f * log10f(v / 32768.0) : -120.0f;
}

static void stat_task(void *arg)
{
    TickType_t t = xTaskGetTickCount();
    for (;;) {
        s_acc.raw_min = INT32_MAX;
        s_acc.raw_max = INT32_MIN;
        vTaskDelayUntil(&t, pdMS_TO_TICKS(1000));

        uint64_t sum_sq = s_acc.sum_sq;
        uint32_t n = s_acc.n, peak = s_acc.peak, clipped = s_acc.clipped, limited = s_acc.limited,
                 raw_peak = s_acc.raw_peak;
        int32_t rmin = s_acc.raw_min, rmax = s_acc.raw_max;
        memset(&s_acc, 0, sizeof s_acc);

        // запись во флеш не чаще, чем через 3 с после последнего изменения
        if (s_cfg_dirty_at && esp_timer_get_time() - s_cfg_dirty_at > 3000000) {
            s_cfg_dirty_at = 0;
            cfg_save();
        }

        // новая прошивка прожила 30 с — подтверждаем, иначе загрузчик откатит её после сбоя
        static bool valid;
        if (!valid && esp_timer_get_time() > 30000000) {
            valid = true;
            esp_ota_mark_app_valid_cancel_rollback();
        }

        char netj[200];
        net_stat_json(netj, sizeof netj);
        double rms = n ? sqrt((double)sum_sq / n) : 0;
        link_printf(FRAME_STAT,
                    "{\"up\":%lld,\"seq\":%lu,\"rms_db\":%.1f,\"peak_db\":%.1f,\"clipped\":%lu,"
                    "\"limited\":%lu,\"raw_peak\":%lu,\"raw_min\":%ld,\"raw_max\":%ld,\"samples\":%lu,"
                    "\"i2s_err\":%lu,\"short\":%lu,\"gain_db\":%.1f,\"hpf\":%ld,\"limit\":%ld,"
                    "\"stream\":%d,\"heap\":%lu,\"heap_min\":%lu,%s}",
                    esp_timer_get_time() / 1000000, (unsigned long)s_seq, to_db(rms), to_db(peak),
                    (unsigned long)clipped, (unsigned long)limited, (unsigned long)raw_peak,
                    (long)(n ? rmin : 0), (long)(n ? rmax : 0), (unsigned long)n,
                    (unsigned long)s_i2s_err, (unsigned long)s_short_reads, g_cfg.gain_x10 / 10.0,
                    (long)g_cfg.hpf_hz, (long)g_cfg.limit, s_stream,
                    (unsigned long)esp_get_free_heap_size(),
                    (unsigned long)esp_get_minimum_free_heap_size(), netj);
    }
}

void app_main(void)
{
    cfg_load();
    cfg_apply();
    link_init(on_cmd);
    mic_init();
    send_hello();
    net_start();
    ESP_LOGI(TAG, "mic sck=%d ws=%d sd=%d gain=%.1f dB hpf=%ld Hz limit=%ld", CONFIG_MIC_SCK_GPIO,
             CONFIG_MIC_WS_GPIO, CONFIG_MIC_SD_GPIO, g_cfg.gain_x10 / 10.0, (long)g_cfg.hpf_hz,
             (long)g_cfg.limit);

    xTaskCreate(audio_task, "audio", 4096, NULL, 10, NULL);
    xTaskCreate(stat_task, "stat", 4096, NULL, 3, NULL);
}
