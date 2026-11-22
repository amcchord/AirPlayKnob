#pragma once
#include <stdint.h>
#include <stdbool.h>

void radio_streamer_start(void);
uint32_t radio_get_buffered_ms(void);
void radio_get_vu_snapshot(uint8_t vu_out[12], uint8_t *peak_out, int8_t wl_out[128], int8_t wr_out[128]);
