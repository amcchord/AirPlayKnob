#pragma once
#include <stddef.h>
#include <stdint.h>

void log_ring_init(void);
void log_ring_printf(const char *fmt, ...) __attribute__((format(printf, 1, 2)));
size_t log_ring_copy(char *dst, size_t max_len, uint32_t since_seq, uint32_t *latest_seq_out);
void log_ring_clear(void);
uint32_t log_ring_latest_seq(void);

#ifdef ESP_PLATFORM
#define AK_LOG(fmt, ...) log_ring_printf(fmt, ##__VA_ARGS__)
#else
#define AK_LOG(...) ((void)0)
#endif
