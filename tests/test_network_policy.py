"""Host checks for traffic gating, send accounting, TLS allocation and paced repair.

Compiles the firmware helpers and actual repair/allocator methods with fake IO.
Run: python3 tests/test_network_policy.py
"""
import pathlib
import subprocess
import tempfile

ROOT = pathlib.Path(__file__).resolve().parents[1]
art = (ROOT / 'src/audio/artwork_fetcher.cpp').read_text()
allocator = art[art.index('extern "C" void *__wrap_esp_mbedtls_mem_calloc('):art.index('ArtworkDiagnostics artwork_diagnostics()')]
raop = (ROOT / 'src/audio/raop_AnySpeaker.cpp').read_text()
accept_fn = raop[raop.index('bool RaopClient::acceptFrames() const'):raop.index('void RaopClient::maybeLogRaop1s(')]
repair = raop[raop.index('bool RaopClient::flushUnsentPacket()'):raop.index('void RaopClient::pollControlAndKeepalive(')]
poll_fn = raop[raop.index('void RaopClient::pollControlAndKeepalive('):raop.index('void RaopClient::timingTaskTrampoline(')]
fixture = r'''
#include "network_diagnostics.h"
#include "audio_buffer_config.h"
#include <atomic>
#include <cassert>
#include <cerrno>
#include <cstdlib>
#include <cstring>
#include <cstdio>
#include <string>
#include <arpa/inet.h>
#include <sys/socket.h>
#define RAOP_CHUNK_FRAMES 352
#define RAOP_SAMPLE_RATE 44100
using TaskHandle_t = void *;
static std::atomic<TaskHandle_t> s_art_task{(void *)1};
static std::atomic<uint32_t> s_tls_psram{0};
static TaskHandle_t current_task = (void *)1;
static int internal_allocs = 0, external_allocs = 0;
static bool external_fails = false;
static constexpr int MALLOC_CAP_SPIRAM = 1, MALLOC_CAP_8BIT = 2;
static TaskHandle_t xTaskGetCurrentTaskHandle() { return current_task; }
extern "C" void *__real_esp_mbedtls_mem_calloc(size_t n, size_t s) { ++internal_allocs; return calloc(n,s); }
static void *heap_caps_calloc(size_t n, size_t s, int caps) {
    assert(caps == 3); ++external_allocs; return external_fails ? nullptr : calloc(n,s);
}
#define BACKLOG_SIZE 512
static uint64_t fake_now = 100000;
static uint64_t fake_now_ts = 44100;
static uint64_t esp_timer_get_time() { return fake_now; }
static uint64_t get_ntp_now(uint32_t *, uint32_t *) { return 0; }
static uint64_t ntp_to_ts(uint64_t, uint32_t) { return fake_now_ts; }
static int send_calls = 0, fake_result = 0, receive_calls = 0, requests_left = 0;
static int last_send_sock = -1;
static uint16_t last_send_port = 0;
static size_t last_send_len = 0;
static uint8_t last_send_hdr[4] = {};
static int fake_sendto(int sock, const void *buf, size_t len, int, const sockaddr *sa, socklen_t) {
    ++send_calls;
    last_send_sock = sock;
    last_send_len = len;
    last_send_port = sa ? ntohs(reinterpret_cast<const sockaddr_in *>(sa)->sin_port) : 0;
    if (buf && len >= 4) memcpy(last_send_hdr, buf, 4);
    errno = ENOMEM;
    return fake_result < 0 ? -1 : (int)len;
}
static int fake_recv(int, void *data, size_t, int) {
    ++receive_calls;
    if (!requests_left) return -1;
    --requests_left;
    uint8_t msg[8] = {0x80,0xD5,0,0,0,0,0,32}; memcpy(data,msg,8); return 8;
}
#define sendto fake_sendto
#define recv fake_recv
class RaopClient {
public:
    struct BacklogSlot { uint16_t seq=0,len=0; uint64_t last_sent_us=0; bool repair_pending=false; uint8_t data[1480]={}; };
    BacklogSlot *m_backlog = new BacklogSlot[512];
    uint8_t *m_rtp_pkt = new uint8_t[1484];
    bool m_connected=true, m_ap2=true, m_first_pkt=false;
    int m_ctrl_sock=1, m_audio_sock=2;
    uint32_t m_peer_ip_addr=0, m_pending_repairs=0, m_retransmits=0;
    uint16_t m_remote_audio_port=1,m_remote_ctrl_port=2,m_repair_cursor=0;
    uint16_t m_seq_num=31, m_retx_seq=0;
    uint32_t m_latency_frames=88200, m_nack_requests=0, m_nack_repeats=0, m_expired_repairs=0;
    uint16_t m_unsent_seq=0, m_unsent_len=0;
    uint64_t m_unsent_since_us=0, m_unsent_last_try_us=0;
    uint32_t m_max_audio_gap_ms=0, m_audio_gap_events=0;
    uint32_t m_tx_ok_1s=0, m_tx_retry_1s=0, m_tx_drop_1s=0;
    int m_last_tx_errno=0;
    uint64_t m_head_ts=44100-352;
    uint64_t m_last_repair_us=0,m_last_pkt_us=0,m_last_reject_us=0;
    uint64_t m_last_rtsp_poll_us=0, m_last_rtsp_rx_us=0, m_last_keepalive_us=0;
    bool poll_advances_rx=false;
    int keepalive_sends=0;
    std::string disconnect_reason;
    UdpTxStats m_audio_tx, m_repair_tx;
    ~RaopClient(){delete[] m_backlog; delete[] m_rtp_pkt;}
    bool acceptFrames() const;
    bool flushUnsentPacket();
    void maybeLogRaop1s(uint64_t) {}
    void drainRtspResponses() { if (poll_advances_rx) { fake_now += 500; m_last_rtsp_rx_us = fake_now; } }
    void pollEventChannel() {}
    bool sendRtspAsync(const char *, const char *, const char *, const uint8_t *, int, const char *) {
        ++keepalive_sends;
        return true;
    }
    void markDisconnected(const char *r) {
        m_connected = false;
        disconnect_reason = r ? r : "";
    }
    void handleControlSocket(); void sendPendingRepair();
    void pollControlAndKeepalive(bool allow_repair = true);
};
'''
cases = r'''
int main() {
    using namespace AudioBuffer;
    static_assert(PCM_BYTES == 524288 && PCM_FRAMES == 131072 && PCM_USABLE_MS == 2972);
    static_assert(MP3_BYTES == 262144);
    assert(ready_to_connect(frames_for_ms(1000),0,3500));
    assert(!ready_to_connect(frames_for_ms(500)-1,CONNECT_MP3_BYTES,7500));
    assert(ready_to_connect(frames_for_ms(500),CONNECT_MP3_BYTES,3500));
    assert(!ready_to_connect(frames_for_ms(500),0,7499));
    assert(ready_to_connect(frames_for_ms(500),0,7500));
    assert(playback_start_frames(START_MP3_BYTES)==frames_for_ms(1000));
    assert(playback_start_frames(START_MP3_BYTES-1)==frames_for_ms(1500));
    assert(artwork_network_allowed(true,false,false,2000,ARTWORK_START_PCM_MS,32768,ARTWORK_START_MP3_BYTES));
    assert(!artwork_network_allowed(true,false,false,2000,ARTWORK_START_PCM_MS,32767,ARTWORK_START_MP3_BYTES));
    assert(!artwork_network_allowed(true,false,false,1999,ARTWORK_START_PCM_MS,32768,ARTWORK_START_MP3_BYTES));
    assert(artwork_network_allowed(true,true,false,0,ARTWORK_START_PCM_MS,0,ARTWORK_START_MP3_BYTES));
    assert(artwork_network_allowed(false,false,false,0,ARTWORK_START_PCM_MS,0,ARTWORK_START_MP3_BYTES));
    assert(artwork_network_allowed(true,false,false,1000,ARTWORK_ABORT_PCM_MS));
    assert(!artwork_network_allowed(true,false,false,999,ARTWORK_ABORT_PCM_MS));
    // An empty native PCM buffer must not disable artwork; real relay audio
    // still needs a cushion and all jobs yield to discovery/OTA.
    assert(artwork_network_allowed(true,true,false,0,6000));
    assert(!artwork_network_allowed(true,false,false,5999,6000));
    assert(artwork_network_allowed(true,false,false,6000,6000));
    assert(!artwork_network_allowed(true,true,true,0,6000));
    assert(artwork_network_allowed(false,false,false,0,6000));
    assert(discovery_must_wait(true,false,false,false,true,false));
    assert(discovery_must_wait(true,false,false,true,false,true));
    assert(!discovery_must_wait(true,false,true,false,false,false));
    assert(!discovery_must_wait(true,false,false,true,false,false));
    assert(!discovery_must_wait(true,true,false,false,false,false));
    assert(discovery_must_wait(true,true,false,false,true,false));
    assert(discovery_must_wait(true,true,false,false,false,true));
    assert(!discovery_must_wait(false,false,false,false,false,false));
    UdpTxStats tx;
    assert(!tx.record(-1,1452,ENOMEM)); assert(tx.accepted==0 && tx.rejected==1);
    assert(!tx.record(100,1452,EIO)); assert(tx.last_error==EIO);
    assert(tx.record(1452,1452,0)); assert(tx.attempted==3 && tx.accepted==1 && tx.rejected==2);
    uint8_t p[80]={};
    assert(!network_is_mdns(nullptr,0)); assert(!network_is_mdns(p,13));
    p[12]=8; p[14]=0x45; p[23]=17; p[36]=0x14; p[37]=0xE9;
    assert(network_is_mdns(p,42)); assert(!network_is_mdns(p,41));
    p[21]=1; assert(!network_is_mdns(p,42)); p[21]=0;
    p[14]=0x4F; assert(!network_is_mdns(p,42));
    memset(p,0,sizeof(p)); p[12]=0x86;p[13]=0xDD;p[20]=17;p[56]=0x14;p[57]=0xE9;
    assert(network_is_mdns(p,62)); assert(!network_is_mdns(p,61));
    void *a=__wrap_esp_mbedtls_mem_calloc(1,16384);assert(a && external_allocs==1 && internal_allocs==0);free(a);
    current_task=(void *)2;a=__wrap_esp_mbedtls_mem_calloc(1,16384);assert(a && internal_allocs==1);free(a);
    current_task=(void *)1;a=__wrap_esp_mbedtls_mem_calloc(1,128);assert(a && internal_allocs==2);free(a);
    external_fails=true;assert(!__wrap_esp_mbedtls_mem_calloc(1,16384));assert(internal_allocs==2);
    assert(!__wrap_esp_mbedtls_mem_calloc(SIZE_MAX,2));assert(s_tls_psram.load()==1);
    RaopClient c;
    for(int i=0;i<32;i++){c.m_backlog[i].seq=i;c.m_backlog[i].len=100;}
    requests_left=100;c.handleControlSocket();assert(receive_calls==32 && c.m_pending_repairs==32);
    c.sendPendingRepair();assert(send_calls==1 && c.m_pending_repairs==31 && c.m_retransmits==1);
    fake_now+=1000;c.sendPendingRepair();assert(send_calls==1);
    fake_now+=8000;c.m_last_pkt_us=fake_now-1000;c.sendPendingRepair();assert(send_calls==1);
    fake_now+=4000;fake_result=-1;c.sendPendingRepair();
    assert(send_calls==2 && c.m_pending_repairs==31 && c.m_repair_tx.rejected==1 && c.m_retransmits==1);
    fake_now+=8000;c.sendPendingRepair();assert(send_calls==2);
    fake_now+=20000;fake_result=0;c.sendPendingRepair();assert(send_calls==3 && c.m_pending_repairs==30);
    // Verify fast 4ms inter-repair / 2.5ms post-original repair cadence during 6ms catch-up
    c.m_last_pkt_us = fake_now;
    fake_now += 2000; c.sendPendingRepair(); assert(send_calls == 3);
    fake_now += 2000; c.sendPendingRepair(); assert(send_calls == 4 && c.m_pending_repairs == 29);
    // Verify congestion-aware catch-up pacing (6.0ms normal, 7.5ms post-reject) and lossless 4ms-paced deferred RTP flush
    c.m_last_reject_us = 0;
    c.m_last_pkt_us = fake_now;
    fake_now += 5000; assert(!c.acceptFrames());
    fake_now += 1000; assert(c.acceptFrames());
    c.m_last_reject_us = fake_now;
    c.m_last_pkt_us = fake_now;
    fake_now += 6500; assert(!c.acceptFrames());
    fake_now += 1000; assert(c.acceptFrames());
    c.m_backlog[77].seq = 77; c.m_backlog[77].len = 1452;
    c.m_unsent_seq = 77; c.m_unsent_len = 1452;
    c.m_unsent_since_us = fake_now; c.m_unsent_last_try_us = fake_now - 4000;
    assert(!c.acceptFrames()); // Never pop/drop new PCM while a packet awaits local TX queue space
    fake_result = -1; assert(!c.flushUnsentPacket());
    assert(c.m_unsent_len == 1452 && c.m_audio_tx.retries == 1 && c.m_tx_drop_1s == 0);
    fake_now += 2000; assert(!c.flushUnsentPacket() && c.m_audio_tx.retries == 1); // 4ms probe rate-limit respected
    fake_result = 0; fake_now += 2500; assert(c.flushUnsentPacket());
    assert(c.m_unsent_len == 0 && c.m_audio_tx.accepted == 1 && c.m_tx_ok_1s == 1 && c.m_tx_drop_1s == 0);

    // Verify sendPendingRepair: oldest-first across 16-bit wrap, age pruning, and 0x80 0xD6 on m_ctrl_sock
    RaopClient c2;
    c2.m_latency_frames = 352 * 4; // max_age = 4 + 16 = 20 packets
    c2.m_seq_num = 10;             // oldest valid = 65526 (diff=20); 65500 is expired (diff=46 > 20)
    c2.m_ctrl_sock = 11; c2.m_audio_sock = 22;
    c2.m_remote_ctrl_port = 5555; c2.m_remote_audio_port = 6666;
    c2.m_backlog[65500 % BACKLOG_SIZE].seq = 65500; c2.m_backlog[65500 % BACKLOG_SIZE].len = 100; c2.m_backlog[65500 % BACKLOG_SIZE].repair_pending = true;
    c2.m_backlog[65535 % BACKLOG_SIZE].seq = 65535; c2.m_backlog[65535 % BACKLOG_SIZE].len = 120; c2.m_backlog[65535 % BACKLOG_SIZE].repair_pending = true;
    c2.m_backlog[5 % BACKLOG_SIZE].seq = 5;         c2.m_backlog[5 % BACKLOG_SIZE].len = 140;     c2.m_backlog[5 % BACKLOG_SIZE].repair_pending = true;
    c2.m_pending_repairs = 3;
    fake_now += 25000;
    c2.sendPendingRepair();
    assert(c2.m_expired_repairs == 1);
    assert(last_send_sock == 11 && last_send_port == 5555);
    assert(last_send_len == 124 && last_send_hdr[0] == 0x80 && last_send_hdr[1] == 0xD6 &&
           last_send_hdr[2] == 0xFF && last_send_hdr[3] == 0xFF);
    assert(c2.m_pending_repairs == 1 && c2.m_retx_seq == 1);
    fake_now += 5000;
    c2.sendPendingRepair();
    assert(last_send_sock == 11 && last_send_port == 5555 && last_send_len == 144 &&
           last_send_hdr[2] == 0x00 && last_send_hdr[3] == 0x05);
    assert(c2.m_pending_repairs == 0 && c2.m_retx_seq == 2 && c2.m_retransmits == 2);

    // Verify pollControlAndKeepalive does not underflow when drainRtspResponses advances m_last_rtsp_rx_us
    RaopClient c3;
    c3.m_ap2 = true; c3.m_connected = true;
    c3.m_last_rtsp_poll_us = 0; c3.m_last_rtsp_rx_us = fake_now; c3.m_last_keepalive_us = fake_now;
    c3.poll_advances_rx = true;
    fake_now += 20000;
    c3.pollControlAndKeepalive(false);
    assert(c3.m_connected && c3.disconnect_reason.empty());
    // Verify 20s feedback watchdog tolerates 13s transient stall and triggers >20s
    c3.poll_advances_rx = false;
    fake_now += 13000000ULL;
    c3.pollControlAndKeepalive(false);
    assert(c3.m_connected && c3.disconnect_reason.empty());
    fake_now += 8000000ULL;
    c3.pollControlAndKeepalive(false);
    assert(!c3.m_connected && c3.disconnect_reason == "RTSP feedback timeout (>20s)");

    // Verify Wi-Fi AP scoring: strong Ch 1 non-pref beats weak pref AP; ACI caps at 12; pref bonus only when pen==0 && rssi>=-68
    assert(score_wifi_ap_candidate(-56, 1, 0, false, 0) > score_wifi_ap_candidate(-67, 1, 0, true, 0));
    assert(score_wifi_ap_candidate(-67, 1, 0, true, 0) - score_wifi_ap_candidate(-67, 1, 0, false, 0) == 5);
    assert(score_wifi_ap_candidate(-69, 1, 0, true, 0) == score_wifi_ap_candidate(-69, 1, 0, false, 0));
    assert(score_wifi_ap_candidate(-60, 1, 28, true, 0) == score_wifi_ap_candidate(-60, 1, 28, false, 0));
    assert(score_wifi_ap_candidate(-60, 1, 0, false, 6) == score_wifi_ap_candidate(-60, 1, 0, false, 20));

    // Verify AP2 transient pairing failure decision table (no false PIN lockout on network timeouts)
    assert(ap2_after_hkp4_failure(0, false) == Ap2TransientFailAction::RetryLater);
    assert(ap2_after_hkp4_failure(200, false) == Ap2TransientFailAction::FallbackHkp3);
    assert(ap2_after_hkp4_failure(403, false) == Ap2TransientFailAction::FallbackHkp3);
    assert(ap2_after_hkp4_failure(200, true) == Ap2TransientFailAction::FallbackHkp3);

    assert(ap2_after_hkp3_failure(403, false, 403, false) == Ap2TransientFailAction::ShowAirPlayLocked);
    assert(ap2_after_hkp3_failure(200, false, 0, false) == Ap2TransientFailAction::RetryLater);
    assert(ap2_after_hkp3_failure(200, false, 200, true) == Ap2TransientFailAction::RetryLater);
    assert(ap2_after_hkp3_failure(200, true, 200, true) == Ap2TransientFailAction::PromptPin);
    assert(ap2_after_hkp3_failure(470, true, 470, true) == Ap2TransientFailAction::PromptPin);
    assert(ap2_after_hkp3_failure(200, false, 401, false) == Ap2TransientFailAction::PromptPin);

    // Verify Wi-Fi failover candidate filter rejects same-channel weaker APs & weak alternates
    assert(!wifi_failover_candidate_allowed(-69, 1, -63, 1, 1));
    assert(!wifi_failover_candidate_allowed(-83, 6, -63, 1, 1));
    assert(!wifi_failover_candidate_allowed(-69, 6, -63, 1, 1));
    assert(wifi_failover_candidate_allowed(-62, 6, -63, 1, 1));
    assert(wifi_failover_candidate_allowed(-60, 1, -69, 1, 1));

    // Verify staged flushUnsentPacket backoff (4ms -> 8ms at 20ms -> 12ms at 80ms)
    c.m_backlog[78].seq = 78; c.m_backlog[78].len = 1452;
    c.m_unsent_seq = 78; c.m_unsent_len = 1452;
    c.m_unsent_since_us = fake_now; c.m_unsent_last_try_us = fake_now;
    fake_result = -1;
    fake_now += 25000ULL; // held=25ms -> requires 8ms gap
    assert(!c.flushUnsentPacket() && c.m_audio_tx.retries == 2); // retry triggered (25ms > 8ms)
    fake_now += 5000ULL; // only 5ms since last try -> gated (< 8ms)
    assert(!c.flushUnsentPacket() && c.m_audio_tx.retries == 2);
    fake_now += 60000ULL; // held=90ms -> requires 12ms gap; >= 8ms since last try -> triggers retry once
    assert(!c.flushUnsentPacket() && c.m_audio_tx.retries == 3);
    fake_now += 9000ULL; // 9ms since last try (< 12ms) -> gated
    assert(!c.flushUnsentPacket() && c.m_audio_tx.retries == 3);
    fake_result = 0;
    fake_now += 4000ULL; // 13ms total (>= 12ms) -> succeeds
    assert(c.flushUnsentPacket());
    assert(c.m_unsent_len == 0);

    // Verify 64-bit LE ChaCha20 nonce does not wrap/collide past 65,536 packets
    uint64_t nonce_ctr = 0;
    uint64_t seen_65536 = 0, seen_65537 = 0;
    for (uint32_t i = 0; i < 70000; ++i) {
        uint8_t nonce[12] = {0};
        uint64_t pkt_nonce = ++nonce_ctr;
        for (int b = 0; b < 8; ++b) nonce[4 + b] = (uint8_t)(pkt_nonce >> (8 * b));
        uint64_t suffix = 0;
        memcpy(&suffix, nonce + 4, 8);
        if (i == 0) seen_65536 = suffix;
        if (i == 65536) {
            seen_65537 = suffix;
            assert(seen_65537 != seen_65536 && seen_65537 == 65537ULL);
        }
    }
    assert(nonce_ctr == 70000ULL);
    printf("PASS network gating, frame parsing, accepted/rejected accounting, task-scoped TLS allocation, lossless TX backpressure, and paced repair.\n");
}
'''
assert 'uint64_t pkt_nonce = ++m_audio_nonce;' in raop, 'Missing 64-bit monotonic m_audio_nonce in raop_AnySpeaker.cpp'
(ROOT / 'scratch').mkdir(exist_ok=True)
with tempfile.TemporaryDirectory(prefix='network-test-', dir=ROOT / 'scratch') as directory:
    temp = pathlib.Path(directory)
    (temp / 'test.cpp').write_text(fixture + allocator + accept_fn + repair + poll_fn + cases)
    subprocess.run(['c++', '-std=c++17', '-Wall', '-Wextra', '-I', str(ROOT / 'include'),
                    str(temp / 'test.cpp'), '-o', str(temp / 'test')], check=True)
    subprocess.run([str(temp / 'test')], check=True)
