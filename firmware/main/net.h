#pragma once
#include <stdbool.h>
#include <stddef.h>

void net_start(void);
// поля сети для STAT (без фигурных скобок): "wifi":1,"rssi":-60,...
void net_stat_json(char *buf, size_t n);
bool net_server_connected(void);
