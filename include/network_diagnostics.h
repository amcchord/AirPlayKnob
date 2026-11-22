#pragma once
#include <stddef.h>
#include <stdint.h>

// A successful submission means the driver accepted a frame, not that the
// receiver heard it. This deliberately does not claim over-the-air delivery.
struct NetworkTxSnapshot {
    uint32_t submitted, accepted, rejected, mdns_submitted, mdns_rejected;
    int32_t last_error;
};
NetworkTxSnapshot network_tx_snapshot();

// Pure helpers shared with the host regression checks.
inline bool network_is_mdns(const uint8_t *p, size_t n) {
    if (!p || n < 14) return false;
    size_t udp = 0;
    if (p[12] == 8 && p[13] == 0 && n >= 34) {
        const size_t ihl = (p[14] & 15) * 4;
        if ((p[14] >> 4) != 4 || ihl < 20 || p[23] != 17 || (p[20] & 31) || p[21]) return false;
        udp = 14 + ihl;
    } else if (p[12] == 0x86 && p[13] == 0xDD && n >= 54 && p[20] == 17) {
        udp = 54;
    } else return false;
    return n >= udp + 8 && p[udp + 2] == 0x14 && p[udp + 3] == 0xE9;
}

struct UdpTxStats {
    uint32_t attempted = 0, accepted = 0, rejected = 0, retries = 0;
    int last_error = 0;
    bool record(int result, size_t expected, int error) {
        ++attempted;
        if (result == (int)expected) { ++accepted; return true; }
        ++rejected;
        last_error = error;
        return false;
    }
};

inline bool artwork_network_allowed(bool playing, bool native_only, bool busy,
                                    uint32_t buffered_ms, uint32_t minimum_ms,
                                    uint32_t mp3_bytes = 0, uint32_t minimum_mp3_bytes = 0) {
    return !busy && (!playing || native_only ||
                     (buffered_ms >= minimum_ms && mp3_bytes >= minimum_mp3_bytes));
}

inline bool discovery_must_wait(bool playing, bool native_only, bool selected_needs_ip,
                                bool initial_scan, bool raop_connected, bool connecting) {
    return playing && !selected_needs_ip &&
           (raop_connected || connecting || (!native_only && !initial_scan));
}

inline int score_wifi_ap_candidate(int rssi, int channel, int penalty,
                                   bool is_pref_bssid, int unique_aci_neighbors) {
    int score = rssi;
    if (channel == 1 || channel == 6 || channel == 11) {
        score += 15;
    } else {
        score -= 15;
    }
    int aci_penalty = unique_aci_neighbors * 2;
    if (aci_penalty > 12) aci_penalty = 12;
    score -= aci_penalty;
    score -= penalty;
    if (is_pref_bssid && penalty == 0 && rssi >= -68) {
        score += 5;
    }
    return score;
}

enum class Ap2TransientFailAction {
    RetryLater,
    FallbackHkp3,
    PromptPin,
    ShowAirPlayLocked,
};

inline Ap2TransientFailAction ap2_after_hkp4_failure(int hkp4_status, bool hkp4_auth_rejected) {
    if (hkp4_status == 0 && !hkp4_auth_rejected) {
        return Ap2TransientFailAction::RetryLater;
    }
    return Ap2TransientFailAction::FallbackHkp3;
}

inline Ap2TransientFailAction ap2_after_hkp3_failure(int hkp4_status, bool hkp4_auth_rejected,
                                                     int hkp3_status, bool hkp3_auth_rejected) {
    if (hkp4_status == 403 && hkp3_status == 403) {
        return Ap2TransientFailAction::ShowAirPlayLocked;
    }
    if (hkp3_status == 0 && !hkp3_auth_rejected) {
        return Ap2TransientFailAction::RetryLater;
    }
    if (hkp4_auth_rejected && hkp3_auth_rejected) {
        return Ap2TransientFailAction::PromptPin;
    }
    if (hkp4_status == 470 || hkp3_status == 470 || hkp4_status == 401 || hkp3_status == 401) {
        return Ap2TransientFailAction::PromptPin;
    }
    return Ap2TransientFailAction::RetryLater;
}

inline bool wifi_failover_candidate_allowed(int cand_rssi, int cand_ch,
                                            int cur_rssi, int cur_ch, uint8_t cur_strikes) {
    if (cand_rssi < -70) return false;
    if (cur_ch > 0 && cand_ch == cur_ch && cand_rssi < (cur_rssi - 3) && cur_strikes < 4) {
        return false;
    }
    if (cur_rssi >= -65 && cur_strikes < 3 && (cand_rssi < -68 || cand_rssi < (cur_rssi - 5))) {
        return false;
    }
    return true;
}
