#include "link.h"

#include <stdarg.h>
#include <stdio.h>
#include <string.h>

#include "driver/uart.h"
#include "driver/usb_serial_jtag.h"
#include "esp_log.h"
#include "freertos/FreeRTOS.h"
#include "freertos/semphr.h"
#include "freertos/task.h"
#include "sdkconfig.h"

#define LINK_UART UART_NUM_0

static SemaphoreHandle_t s_tx_lock;
static link_cmd_cb s_on_cmd;

static uint16_t crc16(const uint8_t *d, size_t n, uint16_t crc)
{
    while (n--) {
        crc ^= (uint16_t)(*d++) << 8;
        for (int i = 0; i < 8; i++)
            crc = (crc & 0x8000) ? (crc << 1) ^ 0x1021 : crc << 1;
    }
    return crc;
}

static void out(const void *d, size_t n)
{
    uart_write_bytes(LINK_UART, d, n);
    if (usb_serial_jtag_is_connected())
        usb_serial_jtag_write_bytes(d, n, 0);  // хост не читает — просто теряем
}

static uint8_t s_frame[5 + 1100 + 2];
static link_tap_cb s_tap;

void link_set_tap(link_tap_cb cb) { s_tap = cb; }

void link_send(uint8_t type, const void *p1, size_t n1, const void *p2, size_t n2)
{
    size_t len = n1 + n2;
    if (len > 1100) return;
    xSemaphoreTake(s_tx_lock, portMAX_DELAY);
    uint8_t *f = s_frame;
    f[0] = 0xA5, f[1] = 0x5A, f[2] = type, f[3] = len & 0xFF, f[4] = len >> 8;
    memcpy(f + 5, p1, n1);
    if (p2) memcpy(f + 5 + n1, p2, n2);
    uint16_t crc = crc16(f + 2, 3 + len, 0xFFFF);
    f[5 + len] = crc & 0xFF;
    f[6 + len] = crc >> 8;
    out(f, len + 7);
    if (s_tap) s_tap(f, len + 7);
    xSemaphoreGive(s_tx_lock);
}

void link_printf(uint8_t type, const char *fmt, ...)
{
    char buf[512];
    va_list ap;
    va_start(ap, fmt);
    int n = vsnprintf(buf, sizeof buf, fmt, ap);
    va_end(ap);
    if (n < 0) return;
    if (n >= (int)sizeof buf) n = sizeof buf - 1;
    link_send(type, buf, n, NULL, 0);
}

// ESP_LOG -> кадры FRAME_LOG, чтобы текст не рвал бинарный поток
static int log_vprintf(const char *fmt, va_list ap)
{
    char buf[200];
    int n = vsnprintf(buf, sizeof buf, fmt, ap);
    if (n <= 0) return n;
    if (n >= (int)sizeof buf) n = sizeof buf - 1;
    while (n && (buf[n - 1] == '\n' || buf[n - 1] == '\r')) n--;
    if (n) link_send(FRAME_LOG, buf, n, NULL, 0);
    return n;
}

void link_on_cmd(char *line) { s_on_cmd(line); }

static void feed_cmd(char *line, size_t *len, const uint8_t *d, int n)
{
    for (int i = 0; i < n; i++) {
        char c = d[i];
        if (c == '\n' || c == '\r') {
            if (*len) {
                line[*len] = 0;
                s_on_cmd(line);
                *len = 0;
            }
        } else if (*len < 127) {
            line[(*len)++] = c;
        }
    }
}

static void rx_task(void *arg)
{
    char l_uart[128], l_usb[128];
    size_t n_uart = 0, n_usb = 0;
    uint8_t buf[64];
    for (;;) {
        int n = uart_read_bytes(LINK_UART, buf, sizeof buf, pdMS_TO_TICKS(10));
        if (n > 0) feed_cmd(l_uart, &n_uart, buf, n);
        n = usb_serial_jtag_read_bytes(buf, sizeof buf, pdMS_TO_TICKS(10));
        if (n > 0) feed_cmd(l_usb, &n_usb, buf, n);
    }
}

void link_init(link_cmd_cb on_cmd)
{
    s_on_cmd = on_cmd;
    s_tx_lock = xSemaphoreCreateMutex();

    ESP_ERROR_CHECK(uart_driver_install(LINK_UART, 1024, 16384, 0, NULL, 0));
    uart_set_baudrate(LINK_UART, CONFIG_LINK_UART_BAUD);

    usb_serial_jtag_driver_config_t uc = {.tx_buffer_size = 16384, .rx_buffer_size = 1024};
    ESP_ERROR_CHECK(usb_serial_jtag_driver_install(&uc));

    esp_log_set_vprintf(log_vprintf);
    xTaskCreate(rx_task, "link_rx", 3072, NULL, 5, NULL);
}
