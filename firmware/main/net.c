// Сеть: Wi-Fi клиент + точка доступа настройки, поток кадров на сервер по TCP, веб-настройка, OTA.
//
// Логика:
//   * сеть задана -> подключаемся; если IP нет CONFIG_NET_STA_TIMEOUT_S секунд — поднимаем точку
//     доступа ShahedMic-XXXX (APSTA) и продолжаем пытаться подключиться;
//   * сеть не задана -> сразу точка доступа;
//   * подключились и к точке никто не подключён 30 с -> точка гаснет;
//   * DNS на точке отвечает 192.168.4.1 на всё — телефон сам открывает страницу настройки;
//   * поток: TCP на host:port, первая строка "AUTH <token> <name>", дальше те же кадры, что и по USB;
//     команды с сервера — строки в обратную сторону.
#include "net.h"

#include <string.h>
#include <sys/param.h>

#include "cfg.h"
#include "esp_app_desc.h"
#include "esp_event.h"
#include "esp_http_server.h"
#include "esp_log.h"
#include "esp_mac.h"
#include "esp_netif.h"
#include "esp_ota_ops.h"
#include "esp_system.h"
#include "esp_timer.h"
#include "esp_wifi.h"
#include "freertos/FreeRTOS.h"
#include "freertos/event_groups.h"
#include "freertos/ringbuf.h"
#include "freertos/task.h"
#include "link.h"
#include "lwip/netdb.h"
#include "lwip/sockets.h"
#include "sdkconfig.h"

static const char *TAG = "net";

#define EV_GOT_IP BIT0
#define RB_SIZE   (48 * 1024)  // ~1,5 с звука на время заминок Wi-Fi

static EventGroupHandle_t s_ev;
static RingbufHandle_t s_rb;
static esp_netif_t *s_sta_if, *s_ap_if;
static char s_ip[16] = "", s_ap_ssid[33] = "";
static volatile bool s_ap_on, s_srv_conn;
static volatile int s_ap_clients;
static int64_t s_no_ip_since, s_ip_since, s_last_try;
static uint32_t s_drops, s_reconnects, s_sta_fails;
static int s_last_reason;

static int64_t now_ms(void) { return esp_timer_get_time() / 1000; }

// --- кадры в сеть ------------------------------------------------------------

static void tap(const uint8_t *frame, size_t n)
{
    if (!s_srv_conn || !s_rb) return;
    if (xRingbufferSend(s_rb, frame, n, 0) != pdTRUE) s_drops++;
}

// --- Wi-Fi -------------------------------------------------------------------

static void set_ap(bool on)
{
    if (on == s_ap_on) return;
    if (on) {
        wifi_config_t ap = {0};
        strlcpy((char *)ap.ap.ssid, s_ap_ssid, sizeof ap.ap.ssid);
        ap.ap.ssid_len = strlen(s_ap_ssid);
        ap.ap.max_connection = 4;
        ap.ap.channel = 1;
        if (strlen(g_cfg.ap_pass) >= 8) {
            strlcpy((char *)ap.ap.password, g_cfg.ap_pass, sizeof ap.ap.password);
            ap.ap.authmode = WIFI_AUTH_WPA2_PSK;
        } else {
            ap.ap.authmode = WIFI_AUTH_OPEN;
        }
        esp_wifi_set_mode(WIFI_MODE_APSTA);
        esp_wifi_set_config(WIFI_IF_AP, &ap);
        link_printf(FRAME_LOG, "AP on: %s (http://192.168.4.1)", s_ap_ssid);
    } else {
        esp_wifi_set_mode(WIFI_MODE_STA);
        link_printf(FRAME_LOG, "AP off");
    }
    s_ap_on = on;
}

static void on_wifi(void *arg, esp_event_base_t base, int32_t id, void *data)
{
    if (base == WIFI_EVENT && id == WIFI_EVENT_STA_DISCONNECTED) {
        wifi_event_sta_disconnected_t *d = data;
        s_last_reason = d->reason;
        s_sta_fails++;
        if (xEventGroupGetBits(s_ev) & EV_GOT_IP) link_printf(FRAME_LOG, "wifi lost, reason %d", d->reason);
        xEventGroupClearBits(s_ev, EV_GOT_IP);
        s_ip[0] = 0;
        if (!s_no_ip_since) s_no_ip_since = now_ms();
    } else if (base == IP_EVENT && id == IP_EVENT_STA_GOT_IP) {
        ip_event_got_ip_t *e = data;
        snprintf(s_ip, sizeof s_ip, IPSTR, IP2STR(&e->ip_info.ip));
        s_no_ip_since = 0;
        s_ip_since = now_ms();
        xEventGroupSetBits(s_ev, EV_GOT_IP);
        link_printf(FRAME_LOG, "wifi ok: %s ip %s", g_cfg.ssid, s_ip);
    } else if (base == WIFI_EVENT && id == WIFI_EVENT_AP_STACONNECTED) {
        s_ap_clients++;
    } else if (base == WIFI_EVENT && id == WIFI_EVENT_AP_STADISCONNECTED) {
        if (s_ap_clients > 0) s_ap_clients--;
    }
}

// раз в секунду: решает, нужна ли точка доступа, и переподключается
static void supervisor_task(void *arg)
{
    for (;;) {
        vTaskDelay(pdMS_TO_TICKS(1000));
        int64_t t = now_ms();
        bool have_ssid = g_cfg.ssid[0] != 0;
        bool got_ip = xEventGroupGetBits(s_ev) & EV_GOT_IP;
        if (!have_ssid) {
            set_ap(true);
            continue;
        }
        if (!got_ip) {
            if (!s_no_ip_since) s_no_ip_since = t;
            if (t - s_no_ip_since > CONFIG_NET_STA_TIMEOUT_S * 1000) set_ap(true);
            // пока кто-то сидит на странице настройки — пробуем реже, чтобы не рвать точку доступа
            int64_t every = s_ap_clients ? 30000 : 5000;
            if (t - s_last_try > every) {
                s_last_try = t;
                esp_wifi_connect();
            }
        } else if (s_ap_on && s_ap_clients == 0 && t - s_ip_since > 30000) {
            set_ap(false);
        }
    }
}

// --- поток на сервер ------------------------------------------------------------

static int tcp_connect(void)
{
    char port[8];
    snprintf(port, sizeof port, "%ld", (long)g_cfg.port);
    struct addrinfo hints = {.ai_family = AF_INET, .ai_socktype = SOCK_STREAM}, *res = NULL;
    if (getaddrinfo(g_cfg.host, port, &hints, &res) != 0 || !res) {
        link_printf(FRAME_LOG, "dns fail: %s", g_cfg.host);
        return -1;
    }
    int s = socket(AF_INET, SOCK_STREAM, 0);
    if (s < 0) {
        freeaddrinfo(res);
        return -1;
    }
    // подключение с таймаутом 4 с
    fcntl(s, F_SETFL, fcntl(s, F_GETFL) | O_NONBLOCK);
    int r = connect(s, res->ai_addr, res->ai_addrlen);
    freeaddrinfo(res);
    if (r < 0 && errno == EINPROGRESS) {
        fd_set w;
        FD_ZERO(&w);
        FD_SET(s, &w);
        struct timeval tv = {.tv_sec = 4};
        int err = 0;
        socklen_t el = sizeof err;
        if (select(s + 1, NULL, &w, NULL, &tv) <= 0 || getsockopt(s, SOL_SOCKET, SO_ERROR, &err, &el) || err) {
            close(s);
            return -1;
        }
    } else if (r < 0) {
        close(s);
        return -1;
    }
    fcntl(s, F_SETFL, fcntl(s, F_GETFL) & ~O_NONBLOCK);
    int one = 1;
    setsockopt(s, IPPROTO_TCP, TCP_NODELAY, &one, sizeof one);
    struct timeval to = {.tv_sec = 3};
    setsockopt(s, SOL_SOCKET, SO_SNDTIMEO, &to, sizeof to);
    return s;
}

static bool send_all(int s, const void *d, size_t n)
{
    const uint8_t *p = d;
    while (n) {
        int w = send(s, p, n, 0);
        if (w <= 0) return false;
        p += w;
        n -= w;
    }
    return true;
}

static void stream_task(void *arg)
{
    char line[128];
    size_t ll = 0;
    for (;;) {
        xEventGroupWaitBits(s_ev, EV_GOT_IP, pdFALSE, pdTRUE, portMAX_DELAY);
        if (!g_cfg.host[0]) {
            vTaskDelay(pdMS_TO_TICKS(2000));
            continue;
        }
        int s = tcp_connect();
        if (s < 0) {
            vTaskDelay(pdMS_TO_TICKS(3000));
            continue;
        }
        char auth[96];
        int an = snprintf(auth, sizeof auth, "AUTH %s %s\n", g_cfg.token[0] ? g_cfg.token : "-", g_cfg.name);
        if (!send_all(s, auth, an)) {
            close(s);
            continue;
        }
        // выбросить то, что накопилось до подключения
        size_t sz;
        void *it;
        while ((it = xRingbufferReceive(s_rb, &sz, 0))) vRingbufferReturnItem(s_rb, it);
        s_srv_conn = true;
        link_printf(FRAME_LOG, "server ok: %s:%ld", g_cfg.host, (long)g_cfg.port);
        link_on_cmd((char[]){"hello"});

        bool ok = true;
        while (ok) {
            it = xRingbufferReceive(s_rb, &sz, pdMS_TO_TICKS(50));
            if (it) {
                ok = send_all(s, it, sz);
                vRingbufferReturnItem(s_rb, it);
            }
            uint8_t buf[64];
            int n = recv(s, buf, sizeof buf, MSG_DONTWAIT);
            if (n == 0) ok = false;
            else if (n < 0 && errno != EAGAIN && errno != EWOULDBLOCK) ok = false;
            for (int i = 0; i < n; i++) {
                char c = buf[i];
                if (c == '\n' || c == '\r') {
                    if (ll) {
                        line[ll] = 0;
                        link_on_cmd(line);
                        ll = 0;
                    }
                } else if (ll < sizeof line - 1) {
                    line[ll++] = c;
                }
            }
            if (!(xEventGroupGetBits(s_ev) & EV_GOT_IP)) ok = false;
        }
        s_srv_conn = false;
        close(s);
        s_reconnects++;
        link_printf(FRAME_LOG, "server lost, retry");
        vTaskDelay(pdMS_TO_TICKS(2000));
    }
}

// --- DNS для «входа в сеть» ---------------------------------------------------

static void dns_task(void *arg)
{
    int s = socket(AF_INET, SOCK_DGRAM, 0);
    struct sockaddr_in a = {.sin_family = AF_INET, .sin_port = htons(53), .sin_addr.s_addr = htonl(INADDR_ANY)};
    if (s < 0 || bind(s, (struct sockaddr *)&a, sizeof a) < 0) {
        ESP_LOGE(TAG, "dns bind");
        vTaskDelete(NULL);
    }
    uint8_t b[512];
    for (;;) {
        struct sockaddr_in from;
        socklen_t fl = sizeof from;
        int n = recvfrom(s, b, sizeof b - 16, 0, (struct sockaddr *)&from, &fl);
        if (n < 12 || !s_ap_on) continue;
        // пропустить имя вопроса
        int p = 12;
        while (p < n && b[p]) p += b[p] + 1;
        p += 1;
        if (p + 4 > n) continue;
        uint16_t qtype = (b[p] << 8) | b[p + 1];
        p += 4;
        b[2] = 0x81, b[3] = 0x80;               // ответ, рекурсия доступна
        b[6] = 0, b[7] = (qtype == 1) ? 1 : 0;  // ANCOUNT: только на A-запросы
        b[8] = b[9] = b[10] = b[11] = 0;
        if (qtype == 1) {
            const uint8_t ans[] = {0xC0, 0x0C, 0, 1, 0, 1, 0, 0, 0, 60, 0, 4, 192, 168, 4, 1};
            memcpy(b + p, ans, sizeof ans);
            p += sizeof ans;
        }
        sendto(s, b, p, 0, (struct sockaddr *)&from, fl);
    }
}

// --- веб-настройка ------------------------------------------------------------

extern const char portal_html_start[] asm("_binary_portal_html_start");
extern const char portal_html_end[] asm("_binary_portal_html_end");

static bool token_ok(httpd_req_t *r)
{
    if (!g_cfg.token[0]) return true;
    char t[40] = "";
    httpd_req_get_hdr_value_str(r, "X-Token", t, sizeof t);
    return !strcmp(t, g_cfg.token);
}

static esp_err_t h_root(httpd_req_t *r)
{
    httpd_resp_set_type(r, "text/html; charset=utf-8");
    return httpd_resp_send(r, portal_html_start, portal_html_end - portal_html_start - 1);  // без завершающего \0
}

static esp_err_t h_status(httpd_req_t *r)
{
    char b[900];
    wifi_ap_record_t ap;
    int rssi = (xEventGroupGetBits(s_ev) & EV_GOT_IP) && esp_wifi_sta_get_ap_info(&ap) == ESP_OK ? ap.rssi : 0;
    const esp_app_desc_t *app = esp_app_get_description();
    snprintf(b, sizeof b,
             "{\"name\":\"%s\",\"fw\":\"%s %s %s\",\"up\":%lld,\"ssid\":\"%s\",\"has_pass\":%d,"
             "\"ip\":\"%s\",\"rssi\":%d,\"reason\":%d,\"ap\":%d,\"ap_ssid\":\"%s\",\"ap_clients\":%d,"
             "\"host\":\"%s\",\"port\":%ld,\"has_token\":%d,\"srv\":%d,\"drops\":%lu,\"reconnects\":%lu,"
             "\"part\":\"%s\"}",
             g_cfg.name, app->version, app->date, app->time, esp_timer_get_time() / 1000000, g_cfg.ssid,
             g_cfg.pass[0] != 0, s_ip, rssi, s_last_reason, s_ap_on, s_ap_ssid, s_ap_clients, g_cfg.host,
             (long)g_cfg.port, g_cfg.token[0] != 0, s_srv_conn, (unsigned long)s_drops,
             (unsigned long)s_reconnects, esp_ota_get_running_partition()->label);
    httpd_resp_set_type(r, "application/json");
    return httpd_resp_sendstr(r, b);
}

static esp_err_t h_scan(httpd_req_t *r)
{
    wifi_scan_config_t sc = {.show_hidden = false};
    if (esp_wifi_scan_start(&sc, true) != ESP_OK) return httpd_resp_sendstr(r, "[]");
    uint16_t n = 20;
    wifi_ap_record_t *rec = calloc(n, sizeof *rec);
    esp_wifi_scan_get_ap_records(&n, rec);
    char *b = malloc(2048);
    int p = snprintf(b, 2048, "[");
    for (int i = 0; i < n && p < 1900; i++) {
        char ss[70];
        int k = 0;  // экранировать кавычки/слэши
        for (const char *c = (char *)rec[i].ssid; *c && k < 66; c++) {
            if (*c == '"' || *c == '\\') ss[k++] = '\\';
            ss[k++] = *c;
        }
        ss[k] = 0;
        p += snprintf(b + p, 2048 - p, "%s{\"ssid\":\"%s\",\"rssi\":%d,\"open\":%d}", i ? "," : "", ss,
                      rec[i].rssi, rec[i].authmode == WIFI_AUTH_OPEN);
    }
    snprintf(b + p, 2048 - p, "]");
    httpd_resp_set_type(r, "application/json");
    esp_err_t e = httpd_resp_sendstr(r, b);
    free(rec);
    free(b);
    return e;
}

static void url_decode(char *s)
{
    char *o = s;
    for (; *s; s++) {
        if (*s == '+') *o++ = ' ';
        else if (*s == '%' && s[1] && s[2]) {
            char h[3] = {s[1], s[2], 0};
            *o++ = strtol(h, NULL, 16);
            s += 2;
        } else *o++ = *s;
    }
    *o = 0;
}

static void restart_cb(void *arg) { esp_restart(); }

static void restart_later(void)
{
    const esp_timer_create_args_t a = {.callback = restart_cb, .name = "rst"};
    esp_timer_handle_t t;
    esp_timer_create(&a, &t);
    esp_timer_start_once(t, 1500 * 1000);
}

static esp_err_t h_save(httpd_req_t *r)
{
    if (!token_ok(r) && !s_ap_on) return httpd_resp_send_err(r, HTTPD_403_FORBIDDEN, "token");
    char *b = calloc(1, 1024);
    int n = httpd_req_recv(r, b, 1023);
    if (n <= 0) {
        free(b);
        return httpd_resp_send_err(r, HTTPD_400_BAD_REQUEST, "empty");
    }
    b[n] = 0;
    char val[128];
    static const char *keys[] = {"ssid", "pass", "host", "port", "token", "name", "ap_pass"};
    for (int i = 0; i < 7; i++) {
        if (httpd_query_key_value(b, keys[i], val, sizeof val) != ESP_OK) continue;
        url_decode(val);
        // пустой пароль/ключ в форме = «не менять»
        if (!val[0] && (!strcmp(keys[i], "pass") || !strcmp(keys[i], "token") || !strcmp(keys[i], "ap_pass"))) continue;
        if (!strcmp(val, "-") && (!strcmp(keys[i], "pass") || !strcmp(keys[i], "token"))) val[0] = 0;  // «-» = очистить
        cfg_set(keys[i], val);
    }
    free(b);
    cfg_save();
    httpd_resp_set_type(r, "application/json");
    httpd_resp_sendstr(r, "{\"ok\":true}");
    link_printf(FRAME_LOG, "cfg saved via web, rebooting");
    restart_later();
    return ESP_OK;
}

static esp_err_t h_ota(httpd_req_t *r)
{
    if (!token_ok(r)) return httpd_resp_send_err(r, HTTPD_403_FORBIDDEN, "token");
    const esp_partition_t *part = esp_ota_get_next_update_partition(NULL);
    esp_ota_handle_t h;
    if (!part || esp_ota_begin(part, OTA_SIZE_UNKNOWN, &h) != ESP_OK)
        return httpd_resp_send_err(r, HTTPD_500_INTERNAL_SERVER_ERROR, "ota begin");
    link_printf(FRAME_LOG, "OTA -> %s, %d bytes", part->label, r->content_len);
    char *buf = malloc(4096);
    int left = r->content_len;
    esp_err_t err = ESP_OK;
    while (left > 0) {
        int n = httpd_req_recv(r, buf, MIN(left, 4096));
        if (n == HTTPD_SOCK_ERR_TIMEOUT) continue;
        if (n <= 0) {
            err = ESP_FAIL;
            break;
        }
        if ((err = esp_ota_write(h, buf, n)) != ESP_OK) break;
        left -= n;
    }
    free(buf);
    if (err != ESP_OK || (err = esp_ota_end(h)) != ESP_OK || (err = esp_ota_set_boot_partition(part)) != ESP_OK) {
        if (err != ESP_OK) esp_ota_abort(h);
        link_printf(FRAME_LOG, "OTA fail: %s", esp_err_to_name(err));
        return httpd_resp_send_err(r, HTTPD_500_INTERNAL_SERVER_ERROR, esp_err_to_name(err));
    }
    httpd_resp_sendstr(r, "{\"ok\":true}");
    link_printf(FRAME_LOG, "OTA ok, rebooting");
    restart_later();
    return ESP_OK;
}

// всё неизвестное (проверки captive portal у Android/iOS/Windows) -> на страницу настройки
static esp_err_t h_404(httpd_req_t *r, httpd_err_code_t e)
{
    httpd_resp_set_status(r, "302 Found");
    httpd_resp_set_hdr(r, "Location", "http://192.168.4.1/");
    return httpd_resp_send(r, NULL, 0);
}

static void web_start(void)
{
    httpd_config_t c = HTTPD_DEFAULT_CONFIG();
    c.stack_size = 6144;
    c.lru_purge_enable = true;
    c.max_open_sockets = 5;
    c.recv_wait_timeout = 10;
    httpd_handle_t srv;
    if (httpd_start(&srv, &c) != ESP_OK) return;
    const httpd_uri_t u[] = {
        {.uri = "/", .method = HTTP_GET, .handler = h_root},
        {.uri = "/status.json", .method = HTTP_GET, .handler = h_status},
        {.uri = "/scan.json", .method = HTTP_GET, .handler = h_scan},
        {.uri = "/save", .method = HTTP_POST, .handler = h_save},
        {.uri = "/ota", .method = HTTP_POST, .handler = h_ota},
    };
    for (int i = 0; i < sizeof u / sizeof u[0]; i++) httpd_register_uri_handler(srv, &u[i]);
    httpd_register_err_handler(srv, HTTPD_404_NOT_FOUND, h_404);
}

// --- публичное -------------------------------------------------------------------

void net_start(void)
{
    s_ev = xEventGroupCreate();
    s_rb = xRingbufferCreate(RB_SIZE, RINGBUF_TYPE_NOSPLIT);

    uint8_t mac[6];
    esp_read_mac(mac, ESP_MAC_WIFI_STA);
    snprintf(s_ap_ssid, sizeof s_ap_ssid, "ShahedMic-%02X%02X", mac[4], mac[5]);

    ESP_ERROR_CHECK(esp_netif_init());
    ESP_ERROR_CHECK(esp_event_loop_create_default());
    s_sta_if = esp_netif_create_default_wifi_sta();
    s_ap_if = esp_netif_create_default_wifi_ap();
    esp_netif_set_hostname(s_sta_if, "shahed-mic");
    wifi_init_config_t wc = WIFI_INIT_CONFIG_DEFAULT();
    ESP_ERROR_CHECK(esp_wifi_init(&wc));
    esp_wifi_set_storage(WIFI_STORAGE_RAM);
    esp_event_handler_register(WIFI_EVENT, ESP_EVENT_ANY_ID, on_wifi, NULL);
    esp_event_handler_register(IP_EVENT, IP_EVENT_STA_GOT_IP, on_wifi, NULL);

    wifi_config_t sta = {0};
    strlcpy((char *)sta.sta.ssid, g_cfg.ssid, sizeof sta.sta.ssid);
    strlcpy((char *)sta.sta.password, g_cfg.pass, sizeof sta.sta.password);
    sta.sta.threshold.authmode = g_cfg.pass[0] ? WIFI_AUTH_WPA_PSK : WIFI_AUTH_OPEN;
    sta.sta.scan_method = WIFI_ALL_CHANNEL_SCAN;
    sta.sta.sort_method = WIFI_CONNECT_AP_BY_SIGNAL;
    esp_wifi_set_mode(WIFI_MODE_STA);
    esp_wifi_set_config(WIFI_IF_STA, &sta);
    ESP_ERROR_CHECK(esp_wifi_start());
    esp_wifi_set_ps(WIFI_PS_NONE);  // стабильный поток важнее экономии
    s_no_ip_since = now_ms();
    if (g_cfg.ssid[0]) {
        s_last_try = now_ms();
        esp_wifi_connect();
    }

    link_set_tap(tap);
    web_start();
    xTaskCreate(supervisor_task, "net_sup", 3072, NULL, 4, NULL);
    xTaskCreate(stream_task, "net_tx", 4096, NULL, 6, NULL);
    xTaskCreate(dns_task, "dns", 3072, NULL, 3, NULL);
}

void net_stat_json(char *b, size_t n)
{
    wifi_ap_record_t ap;
    bool got = xEventGroupGetBits(s_ev) & EV_GOT_IP;
    int rssi = got && esp_wifi_sta_get_ap_info(&ap) == ESP_OK ? ap.rssi : 0;
    snprintf(b, n, "\"wifi\":%d,\"rssi\":%d,\"ip\":\"%s\",\"ap\":%d,\"ap_clients\":%d,\"srv\":%d,\"net_drop\":%lu,\"net_rc\":%lu",
             got, rssi, s_ip, s_ap_on, s_ap_clients, s_srv_conn, (unsigned long)s_drops, (unsigned long)s_reconnects);
}

bool net_server_connected(void) { return s_srv_conn; }
