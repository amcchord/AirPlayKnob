#include "log_ring.h"
#include "app_state.h"
#include <Arduino.h>
#include <esp_heap_caps.h>
#include <stdarg.h>
#include <stdio.h>
#include <string.h>

static constexpr size_t LOG_RING_LINES = 320;
static constexpr size_t LOG_LINE_BYTES = 192;

static char (*s_lines)[LOG_LINE_BYTES] = nullptr;
static uint32_t *s_line_seq = nullptr;
static uint32_t s_next_seq = 1;
static portMUX_TYPE s_log_mux = portMUX_INITIALIZER_UNLOCKED;

void log_ring_init(void) {
    if (s_lines && s_line_seq) return;
    char (*lines)[LOG_LINE_BYTES] = (char (*)[LOG_LINE_BYTES])heap_caps_calloc(
        LOG_RING_LINES, LOG_LINE_BYTES, MALLOC_CAP_SPIRAM | MALLOC_CAP_8BIT);
    uint32_t *seqs = (uint32_t *)heap_caps_calloc(
        LOG_RING_LINES, sizeof(uint32_t), MALLOC_CAP_SPIRAM | MALLOC_CAP_8BIT);
    if (!lines || !seqs) {
        if (lines) heap_caps_free(lines);
        if (seqs) heap_caps_free(seqs);
        return;
    }
    portENTER_CRITICAL(&s_log_mux);
    s_lines = lines;
    s_line_seq = seqs;
    s_next_seq = 1;
    portEXIT_CRITICAL(&s_log_mux);
}

void log_ring_clear(void) {
    if (!s_lines || !s_line_seq) return;
    portENTER_CRITICAL(&s_log_mux);
    memset(s_line_seq, 0, LOG_RING_LINES * sizeof(uint32_t));
    portEXIT_CRITICAL(&s_log_mux);
}

uint32_t log_ring_latest_seq(void) {
    uint32_t latest = 0;
    portENTER_CRITICAL(&s_log_mux);
    latest = (s_next_seq > 1) ? (s_next_seq - 1) : 0;
    portEXIT_CRITICAL(&s_log_mux);
    return latest;
}

void log_ring_printf(const char *fmt, ...) {
    if (!fmt) return;
    char buf[LOG_LINE_BYTES];
    int prefix_len = snprintf(buf, sizeof(buf), "[%8lu] ", (unsigned long)millis());
    if (prefix_len < 0) prefix_len = 0;
    if (prefix_len >= (int)sizeof(buf) - 2) prefix_len = (int)sizeof(buf) - 2;

    va_list args;
    va_start(args, fmt);
    int msg_len = vsnprintf(buf + prefix_len, sizeof(buf) - (size_t)prefix_len, fmt, args);
    va_end(args);

    int total = prefix_len + (msg_len > 0 ? msg_len : 0);
    if (total >= (int)sizeof(buf)) {
        total = (int)sizeof(buf) - 1;
        buf[total] = '\0';
        buf[total - 1] = '\n';
    } else if (total == 0 || buf[total - 1] != '\n') {
        if (total + 1 < (int)sizeof(buf)) {
            buf[total++] = '\n';
            buf[total] = '\0';
        } else {
            buf[sizeof(buf) - 2] = '\n';
            buf[sizeof(buf) - 1] = '\0';
        }
    }

    if (s_lines && s_line_seq) {
        portENTER_CRITICAL(&s_log_mux);
        uint32_t seq = s_next_seq++;
        if (s_next_seq == 0) s_next_seq = 1;
        size_t idx = seq % LOG_RING_LINES;
        s_line_seq[idx] = 0;
        memcpy(s_lines[idx], buf, LOG_LINE_BYTES);
        s_lines[idx][LOG_LINE_BYTES - 1] = '\0';
        s_line_seq[idx] = seq;
        portEXIT_CRITICAL(&s_log_mux);
    }

    if (!g_screenshot_dump_active) {
        Serial.print(buf);
    }
}

size_t log_ring_copy(char *dst, size_t max_len, uint32_t since_seq, uint32_t *latest_seq_out) {
    if (!dst || max_len == 0) return 0;
    dst[0] = '\0';
    if (!s_lines || !s_line_seq) {
        if (latest_seq_out) *latest_seq_out = 0;
        return 0;
    }

    uint32_t end_seq = 0;
    portENTER_CRITICAL(&s_log_mux);
    end_seq = s_next_seq;
    portEXIT_CRITICAL(&s_log_mux);

    uint32_t cur_latest = (end_seq > 1) ? (end_seq - 1) : 0;
    uint32_t start_seq = (end_seq > LOG_RING_LINES) ? (end_seq - LOG_RING_LINES) : 1;
    if (since_seq >= start_seq) {
        start_seq = since_seq + 1;
    }

    size_t pos = 0;
    uint32_t last_copied = since_seq;
    char tmp[LOG_LINE_BYTES];

    for (uint32_t q = start_seq; q < end_seq; q++) {
        bool valid = false;
        portENTER_CRITICAL(&s_log_mux);
        size_t idx = q % LOG_RING_LINES;
        if (s_line_seq[idx] == q) {
            memcpy(tmp, s_lines[idx], LOG_LINE_BYTES);
            tmp[LOG_LINE_BYTES - 1] = '\0';
            valid = true;
        }
        portEXIT_CRITICAL(&s_log_mux);
        if (!valid) continue;

        size_t len = strlen(tmp);
        if (pos + len + 1 > max_len) {
            break;
        }
        memcpy(dst + pos, tmp, len);
        pos += len;
        last_copied = q;
    }
    dst[pos] = '\0';
    if (latest_seq_out) {
        *latest_seq_out = (pos > 0) ? last_copied : cur_latest;
    }
    return pos;
}
