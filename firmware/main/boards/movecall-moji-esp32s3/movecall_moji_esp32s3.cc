#include "wifi_board.h"
#include "codecs/es8311_audio_codec.h"
#include "display/lcd_display.h"
#include "application.h"
#include "button.h"
#include "config.h"
#include "led/single_led.h"

#include <wifi_station.h>
#include <esp_log.h>
#include <esp_efuse_table.h>
#include <driver/i2c_master.h>

#include <esp_lcd_panel_io.h>
#include <esp_lcd_panel_ops.h>
#include <esp_lcd_gc9a01.h>

#include "driver/gpio.h"
#include "driver/spi_master.h"
#include "settings.h"
#include <esp_heap_caps.h>
#include <esp_lvgl_port.h>
#include <esp_timer.h>
#include <jpeg_decoder.h>
#include <lwip/sockets.h>
#include <strings.h>
#include <algorithm>
#include <atomic>
#include <cmath>
#include <cstring>
#include <ctime>
#include <cstdio>
#include <string>

#define TAG "MovecallMojiESP32S3"

enum class RoundWatchFace : int {
    kBot = 0,    // 0 / "bot"    : Live Expressive Bot (blinking, saccades, state-reactive)
    kBraun = 1,  // 1 / "braun"  : Braun Classic Analog (Dieter Rams + 0xEA580C orange second hand)
    kChrono = 2, // 2 / "chrono" : Chrono Ring (outer arc progress, HH:MM, date sub-dial, status)
    kSwiss = 3,  // 3 / "swiss"  : Swiss Minimal Digital (typographic time + hairline second sweep)
    kOrbit = 4,  // 4 / "orbit"  : Orbit Solar (concentric rings + orbiting sec/min markers)
    kRetro = 5,  // 5 / "retro"  : Retro Matrix (warm amber/green instrument + live seconds bar)
};

enum class BotFaceState : int {
    kIdle = 0,
    kListening = 1,
    kSpeaking = 2,
    kThinking = 3,
};

class CustomLcdDisplay : public SpiLcdDisplay {
private:
    lv_obj_t* ring_arc_ = nullptr;
    lv_obj_t* wf_root_ = nullptr;
    lv_timer_t* wf_timer_ = nullptr;

    bool has_chat_text_ = false;
    bool is_busy_state_ = false;
    std::string chat_subtitle_;
    BotFaceState bot_state_ = BotFaceState::kIdle;
    bool bot_happy_emotion_ = false;
    bool bot_sleepy_emotion_ = false;

    RoundWatchFace watch_face_ = RoundWatchFace::kBot;
    RoundWatchFace last_clock_face_ = RoundWatchFace::kBraun;
    RoundWatchFace built_face_ = RoundWatchFace::kBot;
    bool face_built_ = false;

    // Shared watch-face widget handles (all children of wf_root_)
    lv_obj_t* ck_arc_ = nullptr;
    lv_obj_t* ck_lbl1_ = nullptr;
    lv_obj_t* ck_lbl2_ = nullptr;
    lv_obj_t* ck_lbl3_ = nullptr;
    lv_obj_t* ck_lbl4_ = nullptr;
    lv_obj_t* ck_colon_ = nullptr;
    lv_obj_t* ck_dot_ = nullptr;
    lv_obj_t* ck_blip1_ = nullptr;
    lv_obj_t* ck_sec_fill_ = nullptr;
    lv_obj_t* ck_hand_h_ = nullptr;
    lv_obj_t* ck_hand_m_ = nullptr;
    lv_obj_t* ck_hand_s_ = nullptr;
    lv_point_precise_t ck_pts_h_[2]{};
    lv_point_precise_t ck_pts_m_[2]{};
    lv_point_precise_t ck_pts_s_[2]{};
    lv_point_precise_t ck_tick_pts_[60][2]{};

    // Live Expressive Bot widget handles (all children of wf_root_)
    lv_obj_t* bot_ring_ = nullptr;
    lv_obj_t* bot_eye_l_ = nullptr;
    lv_obj_t* bot_eye_r_ = nullptr;
    lv_obj_t* bot_hl_l_ = nullptr;
    lv_obj_t* bot_hl_r_ = nullptr;
    lv_obj_t* bot_cheek_l_ = nullptr;
    lv_obj_t* bot_cheek_r_ = nullptr;
    lv_obj_t* bot_mouth_ = nullptr;
    lv_obj_t* bot_vbar_[5]{};
    lv_obj_t* bot_tdot_[3]{};
    lv_obj_t* bot_time_lbl_ = nullptr;
    lv_obj_t* bot_sub_lbl_ = nullptr;

    // Smooth bot animation state
    uint32_t rng_state_ = 0x13579BDFu;
    int64_t next_blink_ms_ = 0;
    int64_t blink_start_ms_ = 0;
    bool blinking_ = false;
    bool double_blink_pending_ = false;
    int64_t next_saccade_ms_ = 0;
    float target_gx_ = 0.0f;
    float target_gy_ = 0.0f;
    float cur_gx_ = 0.0f;
    float cur_gy_ = 0.0f;
    float anim_phase_ = 0.0f;
    int last_bot_clock_min_ = -1;

    std::atomic<bool> video_active_{false};
    lv_obj_t* video_canvas_ = nullptr;
    uint8_t* video_buf_ = nullptr;

    static constexpr float kPi = 3.14159265f;
    static constexpr float kCx = 120.0f;
    static constexpr float kCy = 120.0f;

    static lv_point_precise_t MakePt(float x, float y) {
        return {static_cast<lv_value_precise_t>(lroundf(x)), static_cast<lv_value_precise_t>(lroundf(y))};
    }

    uint32_t NextRand() {
        uint32_t x = rng_state_;
        x ^= x << 13;
        x ^= x >> 17;
        x ^= x << 5;
        rng_state_ = x ? x : 0xA5A55A5Au;
        return rng_state_;
    }

    int RandRange(int lo, int hi) {
        if (hi <= lo) return lo;
        return lo + static_cast<int>(NextRand() % static_cast<uint32_t>(hi - lo + 1));
    }

    static const char* WatchFaceToName(RoundWatchFace wf) {
        switch (wf) {
            case RoundWatchFace::kBot:    return "bot";
            case RoundWatchFace::kBraun:  return "braun";
            case RoundWatchFace::kChrono: return "chrono";
            case RoundWatchFace::kSwiss:  return "swiss";
            case RoundWatchFace::kOrbit:  return "orbit";
            case RoundWatchFace::kRetro:  return "retro";
            default:                      return "bot";
        }
    }

    static bool ParseWatchFace(const char* style, RoundWatchFace* out) {
        if (!style || !out) return false;
        if (strcasecmp(style, "0") == 0 || strcasecmp(style, "bot") == 0 ||
            strcasecmp(style, "off") == 0 || strcasecmp(style, "face") == 0) {
            *out = RoundWatchFace::kBot;
            return true;
        }
        if (strcasecmp(style, "1") == 0 || strcasecmp(style, "braun") == 0 ||
            strcasecmp(style, "analog") == 0) {
            *out = RoundWatchFace::kBraun;
            return true;
        }
        if (strcasecmp(style, "2") == 0 || strcasecmp(style, "chrono") == 0 ||
            strcasecmp(style, "digital") == 0) {
            *out = RoundWatchFace::kChrono;
            return true;
        }
        if (strcasecmp(style, "3") == 0 || strcasecmp(style, "swiss") == 0 ||
            strcasecmp(style, "minimal") == 0) {
            *out = RoundWatchFace::kSwiss;
            return true;
        }
        if (strcasecmp(style, "4") == 0 || strcasecmp(style, "orbit") == 0 ||
            strcasecmp(style, "astro") == 0) {
            *out = RoundWatchFace::kOrbit;
            return true;
        }
        if (strcasecmp(style, "5") == 0 || strcasecmp(style, "retro") == 0 ||
            strcasecmp(style, "desk") == 0 || strcasecmp(style, "radar") == 0) {
            *out = RoundWatchFace::kRetro;
            return true;
        }
        return false;
    }

    RoundWatchFace EffectiveFace() const {
        return is_busy_state_ ? RoundWatchFace::kBot : watch_face_;
    }

    void ResetWidgetHandles() {
        wf_root_ = nullptr;
        ck_arc_ = nullptr;
        ck_lbl1_ = nullptr;
        ck_lbl2_ = nullptr;
        ck_lbl3_ = nullptr;
        ck_lbl4_ = nullptr;
        ck_colon_ = nullptr;
        ck_dot_ = nullptr;
        ck_blip1_ = nullptr;
        ck_sec_fill_ = nullptr;
        ck_hand_h_ = nullptr;
        ck_hand_m_ = nullptr;
        ck_hand_s_ = nullptr;

        bot_ring_ = nullptr;
        bot_eye_l_ = nullptr;
        bot_eye_r_ = nullptr;
        bot_hl_l_ = nullptr;
        bot_hl_r_ = nullptr;
        bot_cheek_l_ = nullptr;
        bot_cheek_r_ = nullptr;
        bot_mouth_ = nullptr;
        for (int i = 0; i < 5; ++i) bot_vbar_[i] = nullptr;
        for (int i = 0; i < 3; ++i) bot_tdot_[i] = nullptr;
        bot_time_lbl_ = nullptr;
        bot_sub_lbl_ = nullptr;
        last_bot_clock_min_ = -1;
    }

    void DestroyWatchFaceLocked() {
        if (wf_timer_) {
            lv_timer_delete(wf_timer_);
            wf_timer_ = nullptr;
        }
        if (wf_root_ && lv_obj_is_valid(wf_root_)) {
            lv_obj_del(wf_root_);
        }
        ResetWidgetHandles();
        face_built_ = false;
    }

    void BuildBotFaceLocked() {
        // ── 0) LIVE EXPRESSIVE BOT (Pure Black + Dynamic Ring + Animated Eyes + Reactive Mouth) ──
        lv_obj_set_style_bg_color(wf_root_, lv_color_black(), 0);

        // Outer glowing status/listening ring (236x236 hugging circular bezel)
        bot_ring_ = lv_arc_create(wf_root_);
        lv_obj_set_size(bot_ring_, 236, 236);
        lv_obj_center(bot_ring_);
        lv_arc_set_rotation(bot_ring_, 270);
        lv_arc_set_bg_angles(bot_ring_, 0, 360);
        lv_arc_set_angles(bot_ring_, 0, 0);
        lv_obj_remove_style(bot_ring_, nullptr, LV_PART_KNOB);
        lv_obj_clear_flag(bot_ring_, LV_OBJ_FLAG_CLICKABLE);
        lv_obj_set_style_bg_opa(bot_ring_, LV_OPA_TRANSP, 0);
        lv_obj_set_style_arc_width(bot_ring_, 4, LV_PART_MAIN);
        lv_obj_set_style_arc_color(bot_ring_, lv_color_hex(0x0284C7), LV_PART_MAIN);
        lv_obj_set_style_arc_opa(bot_ring_, LV_OPA_60, LV_PART_MAIN);
        lv_obj_set_style_arc_width(bot_ring_, 5, LV_PART_INDICATOR);
        lv_obj_set_style_arc_color(bot_ring_, lv_color_hex(0x38BDF8), LV_PART_INDICATOR);
        lv_obj_set_style_arc_opa(bot_ring_, LV_OPA_TRANSP, LV_PART_INDICATOR);
        lv_obj_set_style_arc_rounded(bot_ring_, true, LV_PART_INDICATOR);

        auto make_eye = [&](lv_obj_t*& hl_out) -> lv_obj_t* {
            lv_obj_t* eye = lv_obj_create(wf_root_);
            lv_obj_remove_style_all(eye);
            lv_obj_set_size(eye, 38, 48);
            lv_obj_set_style_radius(eye, 18, 0);
            lv_obj_set_style_bg_color(eye, lv_color_hex(0x38BDF8), 0);
            lv_obj_set_style_bg_opa(eye, LV_OPA_COVER, 0);
            lv_obj_clear_flag(eye, LV_OBJ_FLAG_CLICKABLE);
            lv_obj_clear_flag(eye, LV_OBJ_FLAG_SCROLLABLE);

            lv_obj_t* hl = lv_obj_create(eye);
            lv_obj_remove_style_all(hl);
            lv_obj_set_size(hl, 10, 10);
            lv_obj_set_pos(hl, 8, 8);
            lv_obj_set_style_radius(hl, 5, 0);
            lv_obj_set_style_bg_color(hl, lv_color_white(), 0);
            lv_obj_set_style_bg_opa(hl, LV_OPA_80, 0);
            lv_obj_clear_flag(hl, LV_OBJ_FLAG_CLICKABLE);
            hl_out = hl;
            return eye;
        };

        bot_eye_l_ = make_eye(bot_hl_l_);
        bot_eye_r_ = make_eye(bot_hl_r_);

        // Cheek masks (black rounded ovals carving happy squinting crescent eyes when Speaking/Happy)
        auto make_cheek = [&]() -> lv_obj_t* {
            lv_obj_t* ch = lv_obj_create(wf_root_);
            lv_obj_remove_style_all(ch);
            lv_obj_set_size(ch, 46, 30);
            lv_obj_set_style_radius(ch, 18, 0);
            lv_obj_set_style_bg_color(ch, lv_color_black(), 0);
            lv_obj_set_style_bg_opa(ch, LV_OPA_COVER, 0);
            lv_obj_clear_flag(ch, LV_OBJ_FLAG_CLICKABLE);
            lv_obj_add_flag(ch, LV_OBJ_FLAG_HIDDEN);
            return ch;
        };
        bot_cheek_l_ = make_cheek();
        bot_cheek_r_ = make_cheek();

        // Idle / Listening subtle mouth pill
        bot_mouth_ = lv_obj_create(wf_root_);
        lv_obj_remove_style_all(bot_mouth_);
        lv_obj_set_size(bot_mouth_, 26, 4);
        lv_obj_set_style_radius(bot_mouth_, 2, 0);
        lv_obj_set_style_bg_color(bot_mouth_, lv_color_hex(0x38BDF8), 0);
        lv_obj_set_style_bg_opa(bot_mouth_, LV_OPA_50, 0);
        lv_obj_clear_flag(bot_mouth_, LV_OBJ_FLAG_CLICKABLE);

        // Speaking: 5 smooth animated voice-bar equalizer bars
        for (int i = 0; i < 5; ++i) {
            lv_obj_t* bar = lv_obj_create(wf_root_);
            lv_obj_remove_style_all(bar);
            lv_obj_set_size(bar, 7, 10);
            lv_obj_set_style_radius(bar, 4, 0);
            lv_obj_set_style_bg_color(bar, lv_color_hex(0x38BDF8), 0);
            lv_obj_set_style_bg_opa(bar, LV_OPA_COVER, 0);
            lv_obj_clear_flag(bar, LV_OBJ_FLAG_CLICKABLE);
            lv_obj_add_flag(bar, LV_OBJ_FLAG_HIDDEN);
            bot_vbar_[i] = bar;
        }

        // Thinking: 3 pulsing thinking dots
        for (int i = 0; i < 3; ++i) {
            lv_obj_t* dot = lv_obj_create(wf_root_);
            lv_obj_remove_style_all(dot);
            lv_obj_set_size(dot, 10, 10);
            lv_obj_set_style_radius(dot, 5, 0);
            lv_obj_set_style_bg_color(dot, lv_color_hex(0xFBBF24), 0);
            lv_obj_set_style_bg_opa(dot, LV_OPA_COVER, 0);
            lv_obj_clear_flag(dot, LV_OBJ_FLAG_CLICKABLE);
            lv_obj_add_flag(dot, LV_OBJ_FLAG_HIDDEN);
            bot_tdot_[i] = dot;
        }

        // Subtle top robot name badge on Live Bot eye screen
        lv_obj_t* bot_name_lbl = lv_label_create(wf_root_);
        lv_obj_set_style_text_font(bot_name_lbl, &lv_font_montserrat_14, 0);
        lv_obj_set_style_text_color(bot_name_lbl, lv_color_hex(0xEA580C), 0);
        lv_label_set_text(bot_name_lbl, "ANDY");
        lv_obj_align(bot_name_lbl, LV_ALIGN_TOP_MID, 0, 22);

        // Subtle bottom ambient time when idle (no chat text)
        bot_time_lbl_ = lv_label_create(wf_root_);
        lv_obj_set_style_text_font(bot_time_lbl_, &lv_font_montserrat_14, 0);
        lv_obj_set_style_text_color(bot_time_lbl_, lv_color_hex(0x64748B), 0);
        lv_obj_align(bot_time_lbl_, LV_ALIGN_BOTTOM_MID, 0, -18);
        lv_label_set_text(bot_time_lbl_, "");
        lv_obj_add_flag(bot_time_lbl_, LV_OBJ_FLAG_HIDDEN);

        // Optional crisp bottom chat subtitle (inherits full Vietnamese font from screen)
        bot_sub_lbl_ = lv_label_create(wf_root_);
        const lv_font_t* scr_font = lv_obj_get_style_text_font(lv_screen_active(), LV_PART_MAIN);
        if (scr_font) lv_obj_set_style_text_font(bot_sub_lbl_, scr_font, 0);
        lv_obj_set_width(bot_sub_lbl_, 156);
        lv_label_set_long_mode(bot_sub_lbl_, LV_LABEL_LONG_SCROLL_CIRCULAR);
        lv_obj_set_style_text_align(bot_sub_lbl_, LV_TEXT_ALIGN_CENTER, 0);
        lv_obj_set_style_text_color(bot_sub_lbl_, lv_color_hex(0xCBD5E1), 0);
        lv_obj_align(bot_sub_lbl_, LV_ALIGN_BOTTOM_MID, 0, -20);
        lv_label_set_text(bot_sub_lbl_, chat_subtitle_.c_str());
        if (!has_chat_text_) {
            lv_obj_add_flag(bot_sub_lbl_, LV_OBJ_FLAG_HIDDEN);
        }

        int64_t now_ms = esp_timer_get_time() / 1000;
        rng_state_ ^= static_cast<uint32_t>(now_ms & 0xFFFFFFFFu);
        next_blink_ms_ = now_ms + RandRange(1800, 3800);
        next_saccade_ms_ = now_ms + RandRange(1500, 3200);
        blinking_ = false;
        double_blink_pending_ = false;
    }

    void BuildBraunFaceLocked() {
        // ── 1) BRAUN CLASSIC ANALOG (Dieter Rams Dial + 12/60 Ticks + Orange 0xEA580C Second Hand) ──
        lv_obj_set_style_bg_color(wf_root_, lv_color_hex(0x0A0A0C), 0);

        lv_obj_t* dial = lv_obj_create(wf_root_);
        lv_obj_remove_style_all(dial);
        lv_obj_set_size(dial, 234, 234);
        lv_obj_center(dial);
        lv_obj_set_style_radius(dial, 117, 0);
        lv_obj_set_style_bg_color(dial, lv_color_hex(0x0E0E11), 0);
        lv_obj_set_style_bg_opa(dial, LV_OPA_COVER, 0);
        lv_obj_set_style_border_width(dial, 1, 0);
        lv_obj_set_style_border_color(dial, lv_color_hex(0x27272A), 0);

        // 60 precision radial ticks (12 crisp white hour ticks + 48 cool gray minute ticks)
        for (int i = 0; i < 60; ++i) {
            float ang = (i * 6.0f - 90.0f) * kPi / 180.0f;
            bool is_hr = (i % 5 == 0);
            bool is_card = (i % 15 == 0);
            float r_out = 112.0f;
            float r_in  = is_card ? 96.0f : (is_hr ? 99.0f : 106.0f);
            ck_tick_pts_[i][0] = MakePt(kCx + r_in * cosf(ang), kCy + r_in * sinf(ang));
            ck_tick_pts_[i][1] = MakePt(kCx + r_out * cosf(ang), kCy + r_out * sinf(ang));
            lv_obj_t* tk = lv_line_create(wf_root_);
            lv_line_set_points(tk, ck_tick_pts_[i], 2);
            lv_obj_set_style_line_width(tk, is_card ? 3 : (is_hr ? 2 : 1), 0);
            lv_obj_set_style_line_color(
                tk,
                is_hr ? lv_color_hex(0xF8FAFC) : lv_color_hex(0x52525B),
                0);
            lv_obj_set_style_line_rounded(tk, false, 0);
        }

        // Minimalist cardinal numerals 12 / 3 / 6 / 9
        auto add_num = [&](const char* txt, int dx, int dy) {
            lv_obj_t* n = lv_label_create(wf_root_);
            lv_obj_set_style_text_font(n, &lv_font_montserrat_20, 0);
            lv_obj_set_style_text_color(n, lv_color_hex(0xE4E4E7), 0);
            lv_label_set_text(n, txt);
            lv_obj_align(n, LV_ALIGN_CENTER, dx, dy);
        };
        add_num("12", 0, -78);
        add_num("3", 80, 0);
        add_num("6", 0, 78);
        add_num("9", -80, 0);

        // Minimal Braun date window at 6 o'clock
        lv_obj_t* dwin = lv_obj_create(wf_root_);
        lv_obj_remove_style_all(dwin);
        lv_obj_set_size(dwin, 62, 20);
        lv_obj_align(dwin, LV_ALIGN_CENTER, 0, 42);
        lv_obj_set_style_radius(dwin, 4, 0);
        lv_obj_set_style_bg_color(dwin, lv_color_hex(0x18181B), 0);
        lv_obj_set_style_bg_opa(dwin, LV_OPA_COVER, 0);
        lv_obj_set_style_border_width(dwin, 1, 0);
        lv_obj_set_style_border_color(dwin, lv_color_hex(0x3F3F46), 0);
        ck_lbl3_ = lv_label_create(dwin);
        lv_obj_set_style_text_font(ck_lbl3_, &lv_font_montserrat_14, 0);
        lv_obj_set_style_text_color(ck_lbl3_, lv_color_hex(0xD4D4D8), 0);
        lv_obj_center(ck_lbl3_);

        auto make_hand = [&](int w, lv_color_t col) -> lv_obj_t* {
            lv_obj_t* ln = lv_line_create(wf_root_);
            lv_obj_set_style_line_width(ln, w, 0);
            lv_obj_set_style_line_color(ln, col, 0);
            lv_obj_set_style_line_rounded(ln, true, 0);
            return ln;
        };
        ck_hand_h_ = make_hand(6, lv_color_white());
        ck_hand_m_ = make_hand(4, lv_color_hex(0xF4F4F5));
        ck_hand_s_ = make_hand(2, lv_color_hex(0xEA580C)); // Iconic Braun Orange

        // Braun Orange center pivot with crisp white ring
        lv_obj_t* cap = lv_obj_create(wf_root_);
        lv_obj_remove_style_all(cap);
        lv_obj_set_size(cap, 12, 12);
        lv_obj_center(cap);
        lv_obj_set_style_radius(cap, 6, 0);
        lv_obj_set_style_bg_color(cap, lv_color_hex(0xEA580C), 0);
        lv_obj_set_style_bg_opa(cap, LV_OPA_COVER, 0);
        lv_obj_set_style_border_width(cap, 2, 0);
        lv_obj_set_style_border_color(cap, lv_color_white(), 0);
    }

    void BuildChronoFaceLocked() {
        // ── 2) CHRONO RING (Outer lv_arc Progress + Bold HH:MM + Date Sub-dial + Status) ──
        lv_obj_set_style_bg_color(wf_root_, lv_color_black(), 0);

        ck_arc_ = lv_arc_create(wf_root_);
        lv_obj_set_size(ck_arc_, 234, 234);
        lv_obj_center(ck_arc_);
        lv_arc_set_rotation(ck_arc_, 270);
        lv_arc_set_bg_angles(ck_arc_, 0, 360);
        lv_arc_set_range(ck_arc_, 0, 60);
        lv_obj_remove_style(ck_arc_, nullptr, LV_PART_KNOB);
        lv_obj_clear_flag(ck_arc_, LV_OBJ_FLAG_CLICKABLE);
        lv_obj_set_style_bg_opa(ck_arc_, LV_OPA_TRANSP, 0);
        lv_obj_set_style_arc_width(ck_arc_, 7, LV_PART_MAIN);
        lv_obj_set_style_arc_color(ck_arc_, lv_color_hex(0x18181B), LV_PART_MAIN);
        lv_obj_set_style_arc_width(ck_arc_, 7, LV_PART_INDICATOR);
        lv_obj_set_style_arc_color(ck_arc_, lv_color_hex(0x06B6D4), LV_PART_INDICATOR);
        lv_obj_set_style_arc_rounded(ck_arc_, true, LV_PART_INDICATOR);

        // 12 crisp hour dot markers inside outer chrono ring
        for (int i = 0; i < 12; ++i) {
            float a = (i * 30.0f - 90.0f) * kPi / 180.0f;
            int dx = static_cast<int>(lroundf(kCx + 104.0f * cosf(a))) - 2;
            int dy = static_cast<int>(lroundf(kCy + 104.0f * sinf(a))) - 2;
            lv_obj_t* d = lv_obj_create(wf_root_);
            lv_obj_remove_style_all(d);
            lv_obj_set_size(d, 4, 4);
            lv_obj_set_pos(d, dx, dy);
            lv_obj_set_style_radius(d, 2, 0);
            lv_obj_set_style_bg_color(d, (i % 3 == 0) ? lv_color_hex(0x06B6D4) : lv_color_hex(0x334155), 0);
            lv_obj_set_style_bg_opa(d, LV_OPA_COVER, 0);
        }

        // Top subtle status indicator (Wi-Fi / RSSI)
        ck_lbl4_ = lv_label_create(wf_root_);
        lv_obj_set_style_text_font(ck_lbl4_, &lv_font_montserrat_14, 0);
        lv_obj_set_style_text_color(ck_lbl4_, lv_color_hex(0x10B981), 0);
        lv_obj_align(ck_lbl4_, LV_ALIGN_TOP_MID, 0, 32);

        // Bold centered HH:MM
        ck_lbl1_ = lv_label_create(wf_root_);
        lv_obj_set_style_text_font(ck_lbl1_, &lv_font_montserrat_48, 0);
        lv_obj_set_style_text_color(ck_lbl1_, lv_color_white(), 0);
        lv_obj_align(ck_lbl1_, LV_ALIGN_CENTER, 0, -10);

        // Date / weekday sub-dial pill
        lv_obj_t* sub_dial = lv_obj_create(wf_root_);
        lv_obj_remove_style_all(sub_dial);
        lv_obj_set_size(sub_dial, 112, 26);
        lv_obj_align(sub_dial, LV_ALIGN_CENTER, 0, 36);
        lv_obj_set_style_radius(sub_dial, 13, 0);
        lv_obj_set_style_bg_color(sub_dial, lv_color_hex(0x0F172A), 0);
        lv_obj_set_style_bg_opa(sub_dial, LV_OPA_COVER, 0);
        lv_obj_set_style_border_width(sub_dial, 1, 0);
        lv_obj_set_style_border_color(sub_dial, lv_color_hex(0x1E293B), 0);
        ck_lbl3_ = lv_label_create(sub_dial);
        lv_obj_set_style_text_font(ck_lbl3_, &lv_font_montserrat_14, 0);
        lv_obj_set_style_text_color(ck_lbl3_, lv_color_hex(0x38BDF8), 0);
        lv_obj_center(ck_lbl3_);

        // Bottom seconds readout
        ck_lbl2_ = lv_label_create(wf_root_);
        lv_obj_set_style_text_font(ck_lbl2_, &lv_font_montserrat_20, 0);
        lv_obj_set_style_text_color(ck_lbl2_, lv_color_hex(0x94A3B8), 0);
        lv_obj_align(ck_lbl2_, LV_ALIGN_BOTTOM_MID, 0, -24);
    }

    void BuildSwissFaceLocked() {
        // ── 3) SWISS MINIMAL DIGITAL (High-Contrast Typography + Hairline Second Sweep + Clean Date) ──
        lv_obj_set_style_bg_color(wf_root_, lv_color_black(), 0);

        // Thin hairline circular second sweep
        ck_arc_ = lv_arc_create(wf_root_);
        lv_obj_set_size(ck_arc_, 230, 230);
        lv_obj_center(ck_arc_);
        lv_arc_set_rotation(ck_arc_, 270);
        lv_arc_set_bg_angles(ck_arc_, 0, 360);
        lv_arc_set_range(ck_arc_, 0, 60);
        lv_obj_remove_style(ck_arc_, nullptr, LV_PART_KNOB);
        lv_obj_clear_flag(ck_arc_, LV_OBJ_FLAG_CLICKABLE);
        lv_obj_set_style_bg_opa(ck_arc_, LV_OPA_TRANSP, 0);
        lv_obj_set_style_arc_width(ck_arc_, 1, LV_PART_MAIN);
        lv_obj_set_style_arc_color(ck_arc_, lv_color_hex(0x27272A), LV_PART_MAIN);
        lv_obj_set_style_arc_width(ck_arc_, 2, LV_PART_INDICATOR);
        lv_obj_set_style_arc_color(ck_arc_, lv_color_hex(0xEF4444), LV_PART_INDICATOR);
        lv_obj_set_style_arc_rounded(ck_arc_, false, LV_PART_INDICATOR);

        // Top Swiss red seconds counter
        ck_lbl2_ = lv_label_create(wf_root_);
        lv_obj_set_style_text_font(ck_lbl2_, &lv_font_montserrat_14, 0);
        lv_obj_set_style_text_color(ck_lbl2_, lv_color_hex(0xEF4444), 0);
        lv_obj_align(ck_lbl2_, LV_ALIGN_TOP_MID, 0, 34);

        // High-contrast centered HH:MM
        ck_lbl1_ = lv_label_create(wf_root_);
        lv_obj_set_style_text_font(ck_lbl1_, &lv_font_montserrat_48, 0);
        lv_obj_set_style_text_color(ck_lbl1_, lv_color_white(), 0);
        lv_obj_set_style_text_letter_space(ck_lbl1_, 2, 0);
        lv_obj_align(ck_lbl1_, LV_ALIGN_CENTER, 0, -10);

        // Crisp hairline divider
        lv_obj_t* rule = lv_obj_create(wf_root_);
        lv_obj_remove_style_all(rule);
        lv_obj_set_size(rule, 64, 1);
        lv_obj_align(rule, LV_ALIGN_CENTER, 0, 24);
        lv_obj_set_style_bg_color(rule, lv_color_hex(0x3F3F46), 0);
        lv_obj_set_style_bg_opa(rule, LV_OPA_COVER, 0);

        // Clean typographic date below
        ck_lbl3_ = lv_label_create(wf_root_);
        lv_obj_set_style_text_font(ck_lbl3_, &lv_font_montserrat_14, 0);
        lv_obj_set_style_text_color(ck_lbl3_, lv_color_hex(0xA1A1AA), 0);
        lv_obj_set_style_text_letter_space(ck_lbl3_, 1, 0);
        lv_obj_align(ck_lbl3_, LV_ALIGN_CENTER, 0, 42);
    }

    void BuildOrbitFaceLocked() {
        // ── 4) ORBIT SOLAR (Concentric Orbital Rings + Glowing Sec Dot + Min Marker + Crisp Time) ──
        lv_obj_set_style_bg_color(wf_root_, lv_color_hex(0x030712), 0);

        // 3 concentric subtle orbital rings
        const int ring_sizes[3] = {224, 186, 144};
        const uint32_t ring_cols[3] = {0x1E3A8A, 0x334155, 0x1E293B};
        for (int i = 0; i < 3; ++i) {
            lv_obj_t* r = lv_obj_create(wf_root_);
            lv_obj_remove_style_all(r);
            lv_obj_set_size(r, ring_sizes[i], ring_sizes[i]);
            lv_obj_center(r);
            lv_obj_set_style_radius(r, ring_sizes[i] / 2, 0);
            lv_obj_set_style_bg_opa(r, LV_OPA_TRANSP, 0);
            lv_obj_set_style_border_width(r, 1, 0);
            lv_obj_set_style_border_color(r, lv_color_hex(ring_cols[i]), 0);
            lv_obj_set_style_border_opa(r, LV_OPA_80, 0);
        }

        // Orbiting solar amber marker for minutes (on r = 93)
        ck_blip1_ = lv_obj_create(wf_root_);
        lv_obj_remove_style_all(ck_blip1_);
        lv_obj_set_size(ck_blip1_, 10, 10);
        lv_obj_set_style_radius(ck_blip1_, 5, 0);
        lv_obj_set_style_bg_color(ck_blip1_, lv_color_hex(0xF59E0B), 0);
        lv_obj_set_style_bg_opa(ck_blip1_, LV_OPA_COVER, 0);
        lv_obj_set_style_border_width(ck_blip1_, 1, 0);
        lv_obj_set_style_border_color(ck_blip1_, lv_color_hex(0xFDE68A), 0);

        // Orbiting glowing cyan dot for seconds (on r = 112)
        ck_dot_ = lv_obj_create(wf_root_);
        lv_obj_remove_style_all(ck_dot_);
        lv_obj_set_size(ck_dot_, 12, 12);
        lv_obj_set_style_radius(ck_dot_, 6, 0);
        lv_obj_set_style_bg_color(ck_dot_, lv_color_hex(0x38BDF8), 0);
        lv_obj_set_style_bg_opa(ck_dot_, LV_OPA_COVER, 0);
        lv_obj_set_style_border_width(ck_dot_, 2, 0);
        lv_obj_set_style_border_color(ck_dot_, lv_color_white(), 0);

        // Subtle :SS above centered time
        ck_lbl2_ = lv_label_create(wf_root_);
        lv_obj_set_style_text_font(ck_lbl2_, &lv_font_montserrat_14, 0);
        lv_obj_set_style_text_color(ck_lbl2_, lv_color_hex(0x38BDF8), 0);
        lv_obj_align(ck_lbl2_, LV_ALIGN_CENTER, 0, -40);

        // Centered crisp HH:MM
        ck_lbl1_ = lv_label_create(wf_root_);
        lv_obj_set_style_text_font(ck_lbl1_, &lv_font_montserrat_48, 0);
        lv_obj_set_style_text_color(ck_lbl1_, lv_color_white(), 0);
        lv_obj_align(ck_lbl1_, LV_ALIGN_CENTER, 0, -6);

        // Clean date below
        ck_lbl3_ = lv_label_create(wf_root_);
        lv_obj_set_style_text_font(ck_lbl3_, &lv_font_montserrat_14, 0);
        lv_obj_set_style_text_color(ck_lbl3_, lv_color_hex(0x94A3B8), 0);
        lv_obj_align(ck_lbl3_, LV_ALIGN_CENTER, 0, 32);
    }

    void BuildRetroFaceLocked() {
        // ── 5) RETRO MATRIX (Warm Amber / Phosphor Green Instrument + Tabular Cells + Live Seconds Bar) ──
        lv_obj_set_style_bg_color(wf_root_, lv_color_hex(0x050904), 0);

        // Subtle outer instrument bezel
        lv_obj_t* bezel = lv_obj_create(wf_root_);
        lv_obj_remove_style_all(bezel);
        lv_obj_set_size(bezel, 234, 234);
        lv_obj_center(bezel);
        lv_obj_set_style_radius(bezel, 117, 0);
        lv_obj_set_style_bg_opa(bezel, LV_OPA_TRANSP, 0);
        lv_obj_set_style_border_width(bezel, 2, 0);
        lv_obj_set_style_border_color(bezel, lv_color_hex(0x14532D), 0);

        // Top instrument date header
        ck_lbl3_ = lv_label_create(wf_root_);
        lv_obj_set_style_text_font(ck_lbl3_, &lv_font_montserrat_14, 0);
        lv_obj_set_style_text_color(ck_lbl3_, lv_color_hex(0x22C55E), 0);
        lv_obj_align(ck_lbl3_, LV_ALIGN_TOP_MID, 0, 30);

        // Segmented/tabular digital tiles for HH (amber) and MM (phosphor green)
        auto make_tile = [&](int x_off, lv_color_t txt_col, lv_color_t brd_col) -> lv_obj_t* {
            lv_obj_t* box = lv_obj_create(wf_root_);
            lv_obj_remove_style_all(box);
            lv_obj_set_size(box, 78, 72);
            lv_obj_align(box, LV_ALIGN_CENTER, x_off, -6);
            lv_obj_set_style_bg_color(box, lv_color_hex(0x0A1408), 0);
            lv_obj_set_style_bg_opa(box, LV_OPA_COVER, 0);
            lv_obj_set_style_radius(box, 8, 0);
            lv_obj_set_style_border_width(box, 1, 0);
            lv_obj_set_style_border_color(box, brd_col, 0);
            lv_obj_t* lbl = lv_label_create(box);
            lv_obj_set_style_text_font(lbl, &lv_font_montserrat_48, 0);
            lv_obj_set_style_text_color(lbl, txt_col, 0);
            lv_obj_center(lbl);
            // Retro CRT horizontal scanline crease
            lv_obj_t* sep = lv_obj_create(box);
            lv_obj_remove_style_all(sep);
            lv_obj_set_size(sep, 76, 2);
            lv_obj_center(sep);
            lv_obj_set_style_bg_color(sep, lv_color_hex(0x050904), 0);
            lv_obj_set_style_bg_opa(sep, LV_OPA_70, 0);
            return lbl;
        };
        ck_lbl1_ = make_tile(-46, lv_color_hex(0xFBBF24), lv_color_hex(0x92400E));
        ck_lbl2_ = make_tile(46, lv_color_hex(0x4ADE80), lv_color_hex(0x166534));

        ck_colon_ = lv_label_create(wf_root_);
        lv_obj_set_style_text_font(ck_colon_, &lv_font_montserrat_28, 0);
        lv_obj_set_style_text_color(ck_colon_, lv_color_hex(0xF59E0B), 0);
        lv_label_set_text(ck_colon_, ":");
        lv_obj_align(ck_colon_, LV_ALIGN_CENTER, 0, -8);

        // Live horizontal seconds bar track
        lv_obj_t* bar_bg = lv_obj_create(wf_root_);
        lv_obj_remove_style_all(bar_bg);
        lv_obj_set_size(bar_bg, 140, 10);
        lv_obj_align(bar_bg, LV_ALIGN_CENTER, 0, 48);
        lv_obj_set_style_radius(bar_bg, 5, 0);
        lv_obj_set_style_bg_color(bar_bg, lv_color_hex(0x0D1B0B), 0);
        lv_obj_set_style_bg_opa(bar_bg, LV_OPA_COVER, 0);
        lv_obj_set_style_border_width(bar_bg, 1, 0);
        lv_obj_set_style_border_color(bar_bg, lv_color_hex(0x166534), 0);

        ck_sec_fill_ = lv_obj_create(bar_bg);
        lv_obj_remove_style_all(ck_sec_fill_);
        lv_obj_set_size(ck_sec_fill_, 4, 6);
        lv_obj_set_pos(ck_sec_fill_, 1, 1);
        lv_obj_set_style_radius(ck_sec_fill_, 3, 0);
        lv_obj_set_style_bg_color(ck_sec_fill_, lv_color_hex(0x22C55E), 0);
        lv_obj_set_style_bg_opa(ck_sec_fill_, LV_OPA_COVER, 0);

        // Bottom tabular seconds readout
        ck_lbl4_ = lv_label_create(wf_root_);
        lv_obj_set_style_text_font(ck_lbl4_, &lv_font_montserrat_14, 0);
        lv_obj_set_style_text_color(ck_lbl4_, lv_color_hex(0xF59E0B), 0);
        lv_obj_align(ck_lbl4_, LV_ALIGN_BOTTOM_MID, 0, -24);
    }

    void BuildWatchFaceLocked(RoundWatchFace face) {
        DestroyWatchFaceLocked();
        auto screen = lv_screen_active();
        wf_root_ = lv_obj_create(screen);
        lv_obj_remove_style_all(wf_root_);
        lv_obj_set_size(wf_root_, DISPLAY_WIDTH, DISPLAY_HEIGHT);
        lv_obj_set_pos(wf_root_, 0, 0);
        lv_obj_set_style_bg_color(wf_root_, lv_color_black(), 0);
        lv_obj_set_style_bg_opa(wf_root_, LV_OPA_COVER, 0);
        lv_obj_clear_flag(wf_root_, LV_OBJ_FLAG_CLICKABLE);
        lv_obj_clear_flag(wf_root_, LV_OBJ_FLAG_SCROLLABLE);

        uint32_t period_ms = 1000;
        switch (face) {
            case RoundWatchFace::kBot:
                BuildBotFaceLocked();
                period_ms = 33; // ~30 FPS for fluid blinking, saccades, breathing & equalizer
                break;
            case RoundWatchFace::kBraun:
                BuildBraunFaceLocked();
                break;
            case RoundWatchFace::kChrono:
                BuildChronoFaceLocked();
                break;
            case RoundWatchFace::kSwiss:
                BuildSwissFaceLocked();
                break;
            case RoundWatchFace::kOrbit:
                BuildOrbitFaceLocked();
                break;
            case RoundWatchFace::kRetro:
                BuildRetroFaceLocked();
                break;
        }

        built_face_ = face;
        face_built_ = true;
        UpdateFaceVisibilityLocked();
        TickWatchFaceLocked();
        wf_timer_ = lv_timer_create(WfTimerCb, period_ms, this);
    }

    void EnsureActiveFaceLocked() {
        RoundWatchFace target = EffectiveFace();
        if (!face_built_ || !wf_root_ || !lv_obj_is_valid(wf_root_) || built_face_ != target) {
            BuildWatchFaceLocked(target);
        } else {
            UpdateFaceVisibilityLocked();
            TickWatchFaceLocked();
        }
    }

    void UpdateFaceVisibilityLocked() {
        bool hide_for_media = media_overlay_active_ || video_active_.load();
        if (wf_root_ && lv_obj_is_valid(wf_root_)) {
            if (hide_for_media) {
                lv_obj_add_flag(wf_root_, LV_OBJ_FLAG_HIDDEN);
            } else {
                lv_obj_clear_flag(wf_root_, LV_OBJ_FLAG_HIDDEN);
                lv_obj_move_foreground(wf_root_);
            }
        }
        if (ring_arc_ && lv_obj_is_valid(ring_arc_)) {
            // Watch faces & Bot face own their own bezel/ring; keep legacy ring hidden when wf_root_ is shown
            lv_obj_add_flag(ring_arc_, LV_OBJ_FLAG_HIDDEN);
        }
    }

    void TickBotFaceLocked() {
        if (!bot_eye_l_ || !bot_eye_r_) return;
        int64_t now_ms = esp_timer_get_time() / 1000;
        anim_phase_ += 0.033f;
        if (anim_phase_ > 6283.0f) anim_phase_ = 0.0f;

        // 1) Natural randomized blinking (single + ~22% double blink)
        float blink_scale = 1.0f;
        bool allow_blink = (bot_state_ == BotFaceState::kIdle || bot_state_ == BotFaceState::kThinking);
        if (allow_blink) {
            if (!blinking_ && now_ms >= next_blink_ms_) {
                blinking_ = true;
                blink_start_ms_ = now_ms;
                if (!double_blink_pending_) {
                    double_blink_pending_ = (RandRange(0, 99) < 22);
                }
            }
            if (blinking_) {
                int64_t dt = now_ms - blink_start_ms_;
                if (dt < 75) {
                    blink_scale = 1.0f - (static_cast<float>(dt) / 75.0f) * 0.92f;
                } else if (dt < 105) {
                    blink_scale = 0.08f;
                } else if (dt < 195) {
                    blink_scale = 0.08f + (static_cast<float>(dt - 105) / 90.0f) * 0.92f;
                } else {
                    blinking_ = false;
                    blink_scale = 1.0f;
                    if (double_blink_pending_) {
                        double_blink_pending_ = false;
                        next_blink_ms_ = now_ms + 135;
                    } else {
                        next_blink_ms_ = now_ms + RandRange(2400, 5200);
                    }
                }
            }
        } else {
            blinking_ = false;
            double_blink_pending_ = false;
        }

        // 2) State-reactive gaze targets & idle saccades
        if (bot_state_ == BotFaceState::kIdle) {
            if (now_ms >= next_saccade_ms_) {
                static const int8_t kGaze[][2] = {
                    {0, 0}, {0, 0}, {0, 0}, {-11, 0}, {11, 0}, {-8, -5}, {8, -5}, {0, -6}
                };
                int idx = RandRange(0, 7);
                target_gx_ = static_cast<float>(kGaze[idx][0]);
                target_gy_ = static_cast<float>(kGaze[idx][1]);
                next_saccade_ms_ = now_ms + RandRange(1900, 4200);
            }
        } else if (bot_state_ == BotFaceState::kListening) {
            target_gx_ = 0.0f;
            target_gy_ = -2.0f;
        } else if (bot_state_ == BotFaceState::kSpeaking) {
            target_gx_ = sinf(anim_phase_ * 2.2f) * 3.0f;
            target_gy_ = -2.0f + sinf(anim_phase_ * 5.0f) * 2.0f;
        } else { // kThinking
            target_gx_ = 11.0f;
            target_gy_ = -10.0f;
        }
        cur_gx_ += (target_gx_ - cur_gx_) * 0.22f;
        cur_gy_ += (target_gy_ - cur_gy_) * 0.22f;

        // 3) Eye geometry, color & happy squint cheeks per state
        int base_w = 38;
        int base_hl = 48;
        int base_hr = 48;
        uint32_t eye_hex = 0x38BDF8;
        bool show_cheeks = false;
        float breath_y = sinf(anim_phase_ * 1.7f) * 2.5f;

        if (bot_state_ == BotFaceState::kListening) {
            base_w = 44;
            base_hl = 54;
            base_hr = 54;
            eye_hex = 0x6EE7B7; // Bright attentive emerald-mint
            breath_y = sinf(anim_phase_ * 3.2f) * 1.5f;
        } else if (bot_state_ == BotFaceState::kSpeaking) {
            base_w = 44;
            base_hl = 38;
            base_hr = 38;
            eye_hex = 0x38BDF8; // Luminous happy cyan
            show_cheeks = true; // Curved happy squinting crescent eyes
            breath_y = sinf(anim_phase_ * 6.0f) * 2.0f;
        } else if (bot_state_ == BotFaceState::kThinking) {
            base_w = 38;
            base_hl = 42;
            base_hr = 32; // Slightly squinted thoughtful brow
            eye_hex = 0xFBBF24;
            breath_y = sinf(anim_phase_ * 2.0f) * 1.5f;
        } else {
            if (bot_happy_emotion_) {
                base_w = 42;
                base_hl = 38;
                base_hr = 38;
                show_cheeks = true;
            } else if (bot_sleepy_emotion_) {
                base_hl = 24;
                base_hr = 24;
            }
        }

        int hl = std::max(4, static_cast<int>(lroundf(base_hl * blink_scale)));
        int hr = std::max(4, static_cast<int>(lroundf(base_hr * blink_scale)));
        int eye_cy = static_cast<int>(lroundf(kCy - 14.0f + cur_gy_ + breath_y));
        int eye_lx = static_cast<int>(lroundf(kCx - 42.0f + cur_gx_));
        int eye_rx = static_cast<int>(lroundf(kCx + 42.0f + cur_gx_));

        auto apply_eye = [&](lv_obj_t* eye, lv_obj_t* hl_dot, lv_obj_t* cheek, int cx_i, int w_i, int h_i) {
            lv_obj_set_size(eye, w_i, h_i);
            lv_obj_set_pos(eye, cx_i - w_i / 2, eye_cy - h_i / 2);
            lv_obj_set_style_radius(eye, std::min(18, h_i / 2), 0);
            lv_obj_set_style_bg_color(eye, lv_color_hex(eye_hex), 0);
            if (hl_dot) {
                if (h_i >= 18 && !show_cheeks) {
                    lv_obj_clear_flag(hl_dot, LV_OBJ_FLAG_HIDDEN);
                    int hl_x = 8 + static_cast<int>(lroundf(cur_gx_ * 0.25f));
                    int hl_y = 7 + static_cast<int>(lroundf(cur_gy_ * 0.25f));
                    lv_obj_set_pos(hl_dot, std::clamp(hl_x, 4, w_i - 14), std::clamp(hl_y, 4, h_i - 14));
                } else {
                    lv_obj_add_flag(hl_dot, LV_OBJ_FLAG_HIDDEN);
                }
            }
            if (cheek) {
                if (show_cheeks && h_i >= 24) {
                    lv_obj_clear_flag(cheek, LV_OBJ_FLAG_HIDDEN);
                    lv_obj_set_pos(cheek, cx_i - 23, eye_cy + 1);
                } else {
                    lv_obj_add_flag(cheek, LV_OBJ_FLAG_HIDDEN);
                }
            }
        };
        apply_eye(bot_eye_l_, bot_hl_l_, bot_cheek_l_, eye_lx, base_w, hl);
        apply_eye(bot_eye_r_, bot_hl_r_, bot_cheek_r_, eye_rx, base_w, hr);

        // 4) Outer glowing status/listening ring animation
        if (bot_ring_) {
            if (bot_state_ == BotFaceState::kListening) {
                float p = 0.5f + 0.5f * sinf(anim_phase_ * 5.5f);
                lv_obj_set_style_arc_color(bot_ring_, lv_color_hex(0x10B981), LV_PART_MAIN);
                lv_obj_set_style_arc_opa(bot_ring_, static_cast<lv_opa_t>(150 + p * 105), LV_PART_MAIN);
                lv_obj_set_style_arc_color(bot_ring_, lv_color_hex(0x6EE7B7), LV_PART_INDICATOR);
                lv_obj_set_style_arc_opa(bot_ring_, LV_OPA_COVER, LV_PART_INDICATOR);
                int ang = static_cast<int>(anim_phase_ * 140.0f) % 360;
                lv_arc_set_angles(bot_ring_, ang, (ang + 85) % 360);
            } else if (bot_state_ == BotFaceState::kSpeaking) {
                float p = 0.5f + 0.5f * sinf(anim_phase_ * 9.0f);
                lv_obj_set_style_arc_color(bot_ring_, lv_color_hex(0x38BDF8), LV_PART_MAIN);
                lv_obj_set_style_arc_opa(bot_ring_, static_cast<lv_opa_t>(165 + p * 90), LV_PART_MAIN);
                lv_obj_set_style_arc_opa(bot_ring_, LV_OPA_TRANSP, LV_PART_INDICATOR);
            } else if (bot_state_ == BotFaceState::kThinking) {
                lv_obj_set_style_arc_color(bot_ring_, lv_color_hex(0x78350F), LV_PART_MAIN);
                lv_obj_set_style_arc_opa(bot_ring_, LV_OPA_80, LV_PART_MAIN);
                lv_obj_set_style_arc_color(bot_ring_, lv_color_hex(0xF59E0B), LV_PART_INDICATOR);
                lv_obj_set_style_arc_opa(bot_ring_, LV_OPA_COVER, LV_PART_INDICATOR);
                int ang = static_cast<int>(anim_phase_ * 180.0f) % 360;
                lv_arc_set_angles(bot_ring_, ang, (ang + 70) % 360);
            } else {
                float p = 0.5f + 0.5f * sinf(anim_phase_ * 1.5f);
                lv_obj_set_style_arc_color(bot_ring_, lv_color_hex(0x0284C7), LV_PART_MAIN);
                lv_obj_set_style_arc_opa(bot_ring_, static_cast<lv_opa_t>(85 + p * 85), LV_PART_MAIN);
                lv_obj_set_style_arc_opa(bot_ring_, LV_OPA_TRANSP, LV_PART_INDICATOR);
            }
        }

        // 5) State-reactive mouth / voice bars / thinking dots
        const int mouth_cy = static_cast<int>(kCy) + 38;
        if (bot_state_ == BotFaceState::kSpeaking) {
            if (bot_mouth_) lv_obj_add_flag(bot_mouth_, LV_OBJ_FLAG_HIDDEN);
            for (int i = 0; i < 3; ++i) if (bot_tdot_[i]) lv_obj_add_flag(bot_tdot_[i], LV_OBJ_FLAG_HIDDEN);

            static const float kBarWeight[5] = {0.55f, 0.85f, 1.0f, 0.85f, 0.55f};
            static const float kBarFreq[5]   = {9.5f, 12.2f, 14.0f, 11.4f, 8.8f};
            static const float kBarOff[5]    = {0.0f, 1.1f, 2.3f, 3.6f, 4.9f};
            for (int i = 0; i < 5; ++i) {
                if (!bot_vbar_[i]) continue;
                lv_obj_clear_flag(bot_vbar_[i], LV_OBJ_FLAG_HIDDEN);
                float wave = fabsf(sinf(anim_phase_ * kBarFreq[i] + kBarOff[i]));
                int bh = 6 + static_cast<int>(lroundf(22.0f * kBarWeight[i] * (0.25f + 0.75f * wave)));
                int bx = static_cast<int>(kCx) + (i - 2) * 12 - 3;
                lv_obj_set_size(bot_vbar_[i], 7, bh);
                lv_obj_set_pos(bot_vbar_[i], bx, mouth_cy - bh / 2);
            }
        } else if (bot_state_ == BotFaceState::kThinking) {
            if (bot_mouth_) lv_obj_add_flag(bot_mouth_, LV_OBJ_FLAG_HIDDEN);
            for (int i = 0; i < 5; ++i) if (bot_vbar_[i]) lv_obj_add_flag(bot_vbar_[i], LV_OBJ_FLAG_HIDDEN);

            for (int i = 0; i < 3; ++i) {
                if (!bot_tdot_[i]) continue;
                lv_obj_clear_flag(bot_tdot_[i], LV_OBJ_FLAG_HIDDEN);
                float w = 0.5f + 0.5f * sinf(anim_phase_ * 5.2f - i * 1.15f);
                int hop = static_cast<int>(lroundf(w * 6.0f));
                int dx = static_cast<int>(kCx) + (i - 1) * 18 - 5;
                lv_obj_set_pos(bot_tdot_[i], dx, mouth_cy - 5 - hop);
                lv_obj_set_style_bg_opa(bot_tdot_[i], static_cast<lv_opa_t>(75 + w * 180), 0);
            }
        } else if (bot_state_ == BotFaceState::kListening) {
            for (int i = 0; i < 5; ++i) if (bot_vbar_[i]) lv_obj_add_flag(bot_vbar_[i], LV_OBJ_FLAG_HIDDEN);
            for (int i = 0; i < 3; ++i) if (bot_tdot_[i]) lv_obj_add_flag(bot_tdot_[i], LV_OBJ_FLAG_HIDDEN);
            if (bot_mouth_) {
                lv_obj_clear_flag(bot_mouth_, LV_OBJ_FLAG_HIDDEN);
                float p = 0.5f + 0.5f * sinf(anim_phase_ * 6.0f);
                int sz = 10 + static_cast<int>(lroundf(p * 4.0f));
                lv_obj_set_size(bot_mouth_, sz, sz);
                lv_obj_set_style_radius(bot_mouth_, sz / 2, 0);
                lv_obj_set_style_bg_color(bot_mouth_, lv_color_hex(0x34D399), 0);
                lv_obj_set_style_bg_opa(bot_mouth_, LV_OPA_90, 0);
                lv_obj_set_pos(bot_mouth_, static_cast<int>(kCx) - sz / 2, mouth_cy - sz / 2);
            }
        } else { // kIdle
            for (int i = 0; i < 5; ++i) if (bot_vbar_[i]) lv_obj_add_flag(bot_vbar_[i], LV_OBJ_FLAG_HIDDEN);
            for (int i = 0; i < 3; ++i) if (bot_tdot_[i]) lv_obj_add_flag(bot_tdot_[i], LV_OBJ_FLAG_HIDDEN);
            if (bot_mouth_) {
                lv_obj_clear_flag(bot_mouth_, LV_OBJ_FLAG_HIDDEN);
                int mw = bot_happy_emotion_ ? 30 : 24;
                int mh = bot_happy_emotion_ ? 6 : 4;
                lv_obj_set_size(bot_mouth_, mw, mh);
                lv_obj_set_style_radius(bot_mouth_, mh / 2, 0);
                lv_obj_set_style_bg_color(bot_mouth_, lv_color_hex(0x38BDF8), 0);
                lv_obj_set_style_bg_opa(bot_mouth_, LV_OPA_50, 0);
                lv_obj_set_pos(bot_mouth_, static_cast<int>(kCx) - mw / 2, mouth_cy - mh / 2 + static_cast<int>(lroundf(breath_y * 0.4f)));
            }
        }

        // 6) Bottom ambient time vs. chat subtitle (update clock text only on minute change)
        if (has_chat_text_ && bot_sub_lbl_) {
            lv_obj_clear_flag(bot_sub_lbl_, LV_OBJ_FLAG_HIDDEN);
            if (bot_time_lbl_) lv_obj_add_flag(bot_time_lbl_, LV_OBJ_FLAG_HIDDEN);
        } else {
            if (bot_sub_lbl_) lv_obj_add_flag(bot_sub_lbl_, LV_OBJ_FLAG_HIDDEN);
            if (bot_time_lbl_) {
                time_t now = time(nullptr);
                struct tm ti {};
                localtime_r(&now, &ti);
                if ((ti.tm_year + 1900) >= 2024 && bot_state_ == BotFaceState::kIdle) {
                    int key = ti.tm_hour * 60 + ti.tm_min;
                    if (key != last_bot_clock_min_) {
                        last_bot_clock_min_ = key;
                        char buf[8];
                        snprintf(buf, sizeof(buf), "%02d:%02d", ti.tm_hour, ti.tm_min);
                        lv_label_set_text(bot_time_lbl_, buf);
                    }
                    lv_obj_clear_flag(bot_time_lbl_, LV_OBJ_FLAG_HIDDEN);
                } else {
                    lv_obj_add_flag(bot_time_lbl_, LV_OBJ_FLAG_HIDDEN);
                }
            }
        }
    }

    void TickWatchFaceLocked() {
        if (!wf_root_ || !lv_obj_is_valid(wf_root_)) return;
        if (media_overlay_active_ || video_active_.load()) return;

        if (built_face_ == RoundWatchFace::kBot) {
            TickBotFaceLocked();
            return;
        }

        time_t now = time(nullptr);
        struct tm ti {};
        localtime_r(&now, &ti);
        bool time_valid = (ti.tm_year + 1900) >= 2024;
        static const char* kDays[] = {"CN", "T2", "T3", "T4", "T5", "T6", "T7"};

        char date_buf[48];
        if (time_valid) {
            if (built_face_ == RoundWatchFace::kSwiss) {
                snprintf(date_buf, sizeof(date_buf), "%s  %02d.%02d.%04d",
                         kDays[ti.tm_wday % 7], ti.tm_mday, ti.tm_mon + 1, ti.tm_year + 1900);
            } else if (built_face_ == RoundWatchFace::kRetro) {
                snprintf(date_buf, sizeof(date_buf), "%s %02d-%02d-%04d",
                         kDays[ti.tm_wday % 7], ti.tm_mday, ti.tm_mon + 1, ti.tm_year + 1900);
            } else if (built_face_ == RoundWatchFace::kBraun) {
                snprintf(date_buf, sizeof(date_buf), "%s %02d", kDays[ti.tm_wday % 7], ti.tm_mday);
            } else {
                snprintf(date_buf, sizeof(date_buf), "%s  %02d/%02d", kDays[ti.tm_wday % 7], ti.tm_mday, ti.tm_mon + 1);
            }
        } else {
            snprintf(date_buf, sizeof(date_buf), "--/--");
        }
        if (ck_lbl3_) lv_label_set_text(ck_lbl3_, date_buf);

        switch (built_face_) {
            case RoundWatchFace::kBraun: {
                float a_h = (((ti.tm_hour % 12) + ti.tm_min / 60.0f) * 30.0f - 90.0f) * kPi / 180.0f;
                float a_m = ((ti.tm_min + ti.tm_sec / 60.0f) * 6.0f - 90.0f) * kPi / 180.0f;
                float a_s = (ti.tm_sec * 6.0f - 90.0f) * kPi / 180.0f;

                ck_pts_h_[0] = MakePt(kCx, kCy);
                ck_pts_h_[1] = MakePt(kCx + 50.0f * cosf(a_h), kCy + 50.0f * sinf(a_h));
                ck_pts_m_[0] = MakePt(kCx, kCy);
                ck_pts_m_[1] = MakePt(kCx + 78.0f * cosf(a_m), kCy + 78.0f * sinf(a_m));
                ck_pts_s_[0] = MakePt(kCx - 18.0f * cosf(a_s), kCy - 18.0f * sinf(a_s));
                ck_pts_s_[1] = MakePt(kCx + 94.0f * cosf(a_s), kCy + 94.0f * sinf(a_s));
                if (ck_hand_h_) lv_line_set_points(ck_hand_h_, ck_pts_h_, 2);
                if (ck_hand_m_) lv_line_set_points(ck_hand_m_, ck_pts_m_, 2);
                if (ck_hand_s_) lv_line_set_points(ck_hand_s_, ck_pts_s_, 2);
                break;
            }
            case RoundWatchFace::kChrono: {
                char hm[8], ss[8], wf[24];
                snprintf(hm, sizeof(hm), "%02d:%02d", ti.tm_hour, ti.tm_min);
                snprintf(ss, sizeof(ss), ":%02d", ti.tm_sec);
                auto& wf_st = WifiStation::GetInstance();
                if (wf_st.IsConnected()) {
                    snprintf(wf, sizeof(wf), "WiFi %ddBm", wf_st.GetRssi());
                } else {
                    snprintf(wf, sizeof(wf), "WiFi ...");
                }
                if (ck_lbl1_) lv_label_set_text(ck_lbl1_, hm);
                if (ck_lbl2_) lv_label_set_text(ck_lbl2_, ss);
                if (ck_lbl4_) lv_label_set_text(ck_lbl4_, wf);
                if (ck_arc_) lv_arc_set_value(ck_arc_, ti.tm_sec);
                break;
            }
            case RoundWatchFace::kSwiss: {
                char hm[8], ss[8];
                snprintf(hm, sizeof(hm), "%02d:%02d", ti.tm_hour, ti.tm_min);
                snprintf(ss, sizeof(ss), "%02d", ti.tm_sec);
                if (ck_lbl1_) lv_label_set_text(ck_lbl1_, hm);
                if (ck_lbl2_) lv_label_set_text(ck_lbl2_, ss);
                if (ck_arc_) lv_arc_set_value(ck_arc_, ti.tm_sec);
                break;
            }
            case RoundWatchFace::kOrbit: {
                char hm[8], ss[8];
                snprintf(hm, sizeof(hm), "%02d:%02d", ti.tm_hour, ti.tm_min);
                snprintf(ss, sizeof(ss), ":%02d", ti.tm_sec);
                if (ck_lbl1_) lv_label_set_text(ck_lbl1_, hm);
                if (ck_lbl2_) lv_label_set_text(ck_lbl2_, ss);
                if (ck_dot_) {
                    float a_s = (ti.tm_sec * 6.0f - 90.0f) * kPi / 180.0f;
                    int dx = static_cast<int>(lroundf(kCx + 112.0f * cosf(a_s))) - 6;
                    int dy = static_cast<int>(lroundf(kCy + 112.0f * sinf(a_s))) - 6;
                    lv_obj_set_pos(ck_dot_, dx, dy);
                }
                if (ck_blip1_) {
                    float a_m = ((ti.tm_min + ti.tm_sec / 60.0f) * 6.0f - 90.0f) * kPi / 180.0f;
                    int mx = static_cast<int>(lroundf(kCx + 93.0f * cosf(a_m))) - 5;
                    int my = static_cast<int>(lroundf(kCy + 93.0f * sinf(a_m))) - 5;
                    lv_obj_set_pos(ck_blip1_, mx, my);
                }
                break;
            }
            case RoundWatchFace::kRetro: {
                char hh[4], mm[4], ss[16];
                snprintf(hh, sizeof(hh), "%02d", ti.tm_hour);
                snprintf(mm, sizeof(mm), "%02d", ti.tm_min);
                snprintf(ss, sizeof(ss), "SEC %02d / 60", ti.tm_sec);
                if (ck_lbl1_) lv_label_set_text(ck_lbl1_, hh);
                if (ck_lbl2_) lv_label_set_text(ck_lbl2_, mm);
                if (ck_lbl4_) lv_label_set_text(ck_lbl4_, ss);
                if (ck_colon_) {
                    lv_obj_set_style_text_opa(ck_colon_, (ti.tm_sec % 2 == 0) ? LV_OPA_COVER : LV_OPA_20, 0);
                }
                if (ck_sec_fill_) {
                    int fill_w = std::max(4, (ti.tm_sec * 136) / 59);
                    lv_obj_set_width(ck_sec_fill_, fill_w);
                }
                break;
            }
            default:
                break;
        }
    }

    static void WfTimerCb(lv_timer_t* t) {
        auto* self = static_cast<CustomLcdDisplay*>(lv_timer_get_user_data(t));
        if (self) self->TickWatchFaceLocked();
    }

    void ApplyRoundUiStyle() {
        auto screen = lv_screen_active();
        lv_color_t bg = lv_color_black();
        lv_color_t fg = lv_color_hex(0xF8FAFC);

        lv_obj_set_style_bg_color(screen, bg, 0);
        lv_obj_set_style_bg_opa(screen, LV_OPA_COVER, 0);
        lv_obj_set_style_text_color(screen, fg, 0);

        if (container_) {
            lv_obj_set_style_bg_color(container_, bg, 0);
            lv_obj_set_style_bg_opa(container_, LV_OPA_TRANSP, 0);
            lv_obj_set_style_border_width(container_, 0, 0);
            lv_obj_set_flex_align(container_, LV_FLEX_ALIGN_START, LV_FLEX_ALIGN_CENTER, LV_FLEX_ALIGN_CENTER);
        }

        if (status_bar_) {
            lv_obj_set_size(status_bar_, 144, 26);
            lv_obj_set_style_radius(status_bar_, 13, 0);
            lv_obj_set_style_bg_color(status_bar_, lv_color_hex(0x0F172A), 0);
            lv_obj_set_style_bg_opa(status_bar_, LV_OPA_90, 0);
            lv_obj_set_style_border_width(status_bar_, 1, 0);
            lv_obj_set_style_border_color(status_bar_, lv_color_hex(0x1E293B), 0);
            lv_obj_set_style_margin_top(status_bar_, 12, 0);
            lv_obj_set_style_pad_top(status_bar_, 2, 0);
            lv_obj_set_style_pad_bottom(status_bar_, 2, 0);
            lv_obj_set_style_pad_left(status_bar_, 10, 0);
            lv_obj_set_style_pad_right(status_bar_, 10, 0);
            lv_obj_set_style_text_color(status_bar_, fg, 0);
        }

        if (content_) {
            lv_obj_set_style_bg_color(content_, bg, 0);
            lv_obj_set_style_bg_opa(content_, LV_OPA_TRANSP, 0);
            lv_obj_set_style_border_width(content_, 0, 0);
            lv_obj_set_style_pad_top(content_, 4, 0);
            lv_obj_set_style_pad_bottom(content_, 34, 0);
            lv_obj_set_style_pad_left(content_, 20, 0);
            lv_obj_set_style_pad_right(content_, 20, 0);
        }

        if (chat_message_label_) {
            lv_obj_set_width(chat_message_label_, 172);
            lv_obj_set_style_text_align(chat_message_label_, LV_TEXT_ALIGN_CENTER, 0);
            lv_obj_set_style_text_color(chat_message_label_, lv_color_hex(0xE2E8F0), 0);
        }

        for (lv_obj_t* lbl : {network_label_, status_label_, notification_label_, mute_label_, battery_label_, emoji_label_}) {
            if (lbl) {
                lv_obj_set_style_text_color(lbl, fg, 0);
            }
        }
        if (network_label_) {
            lv_obj_set_style_text_color(network_label_, lv_color_hex(0x38BDF8), 0);
        }

        if (low_battery_popup_) {
            lv_obj_set_width(low_battery_popup_, 152);
            lv_obj_align(low_battery_popup_, LV_ALIGN_BOTTOM_MID, 0, -24);
            lv_obj_set_style_radius(low_battery_popup_, 16, 0);
        }

        EnsureActiveFaceLocked();
    }

public:
    CustomLcdDisplay(esp_lcd_panel_io_handle_t io_handle,
                    esp_lcd_panel_handle_t panel_handle,
                    int width,
                    int height,
                    int offset_x,
                    int offset_y,
                    bool mirror_x,
                    bool mirror_y,
                    bool swap_xy)
        : SpiLcdDisplay(io_handle, panel_handle, width, height, offset_x, offset_y, mirror_x, mirror_y, swap_xy) {
        {
            Settings s("display", false);
            std::string dm = s.GetString("disp_mode", "face");
            std::string cs = s.GetString("clock_style", "bot");
            RoundWatchFace parsed = RoundWatchFace::kBot;
            if (ParseWatchFace(cs.c_str(), &parsed)) {
                if (parsed != RoundWatchFace::kBot) {
                    last_clock_face_ = parsed;
                }
                watch_face_ = (dm == "face") ? RoundWatchFace::kBot : parsed;
            } else {
                watch_face_ = (dm == "clock") ? RoundWatchFace::kBraun : RoundWatchFace::kBot;
            }
        }
        DisplayLockGuard lock(this);
        ApplyRoundUiStyle();
    }

    ~CustomLcdDisplay() {
        DisplayLockGuard lock(this);
        DestroyWatchFaceLocked();
    }

    void SetTheme(Theme* theme) override {
        SpiLcdDisplay::SetTheme(theme);
        DisplayLockGuard lock(this);
        ApplyRoundUiStyle();
    }

    void SetStatus(const char* status) override {
        SpiLcdDisplay::SetStatus(status);
        DisplayLockGuard lock(this);
        if (!status) return;
        if (strstr(status, "nghe") || strstr(status, "Nghe") || strstr(status, "Listening") || strstr(status, "listening")) {
            bot_state_ = BotFaceState::kListening;
            is_busy_state_ = true;
        } else if (strstr(status, "nói") || strstr(status, "Nói") || strstr(status, "Speaking") || strstr(status, "speaking")) {
            bot_state_ = BotFaceState::kSpeaking;
            is_busy_state_ = true;
        } else if (strstr(status, "nghĩ") || strstr(status, "Nghĩ") || strstr(status, "Thinking") || strstr(status, "thinking") ||
                   strstr(status, "kết nối") || strstr(status, "Kết nối") || strstr(status, "Connect") || strstr(status, "xử lý")) {
            bot_state_ = BotFaceState::kThinking;
            is_busy_state_ = true;
        } else {
            bot_state_ = BotFaceState::kIdle;
            is_busy_state_ = false;
        }
        EnsureActiveFaceLocked();
    }

    void SetEmotion(const char* emotion) override {
        SpiLcdDisplay::SetEmotion(emotion);
        DisplayLockGuard lock(this);
        if (!emotion) return;
        bot_happy_emotion_ = (strstr(emotion, "happy") || strstr(emotion, "laugh") || strstr(emotion, "loving") || strstr(emotion, "wink"));
        bot_sleepy_emotion_ = (strstr(emotion, "sleepy") || strstr(emotion, "sad") || strstr(emotion, "crying"));
        if (strstr(emotion, "thinking") || strstr(emotion, "confused")) {
            if (bot_state_ == BotFaceState::kIdle) {
                bot_state_ = BotFaceState::kThinking;
            }
        } else if (bot_state_ == BotFaceState::kThinking && !is_busy_state_) {
            bot_state_ = BotFaceState::kIdle;
        }
        if (built_face_ == RoundWatchFace::kBot) {
            TickBotFaceLocked();
        }
    }

    bool SetWatchFace(const std::string& style) {
        RoundWatchFace parsed = RoundWatchFace::kBot;
        if (!ParseWatchFace(style.c_str(), &parsed)) {
            return false;
        }
        watch_face_ = parsed;
        if (parsed != RoundWatchFace::kBot) {
            last_clock_face_ = parsed;
        }
        {
            Settings s("display", true);
            s.SetString("clock_style", WatchFaceToName(watch_face_));
            s.SetString("disp_mode", (watch_face_ == RoundWatchFace::kBot) ? "face" : "clock");
        }
        DisplayLockGuard lock(this);
        BuildWatchFaceLocked(EffectiveFace());
        return true;
    }

    const char* GetDisplayMode() const override {
        return (watch_face_ == RoundWatchFace::kBot) ? "face" : "clock";
    }

    const char* GetClockStyle() const override {
        return WatchFaceToName(watch_face_);
    }

    bool SetDisplayMode(const char* mode) override {
        if (!mode) return false;
        if (strcasecmp(mode, "face") == 0 || strcasecmp(mode, "bot") == 0 || strcasecmp(mode, "off") == 0) {
            return SetWatchFace("bot");
        }
        if (strcasecmp(mode, "clock") == 0) {
            return SetWatchFace(WatchFaceToName(
                (watch_face_ == RoundWatchFace::kBot) ? last_clock_face_ : watch_face_));
        }
        return false;
    }

    bool SetClockStyle(const char* style) override {
        if (!style) return false;
        return SetWatchFace(std::string(style));
    }

    void SetChatMessage(const char* role, const char* content) override {
        SpiLcdDisplay::SetChatMessage(role, content);
        DisplayLockGuard lock(this);
        has_chat_text_ = (content != nullptr && content[0] != '\0');
        chat_subtitle_ = has_chat_text_ ? std::string(content) : std::string();
        if (bot_sub_lbl_ && lv_obj_is_valid(bot_sub_lbl_)) {
            lv_label_set_text(bot_sub_lbl_, chat_subtitle_.c_str());
        }
        UpdateFaceVisibilityLocked();
    }

    void SetMediaOverlayActive(bool active) override {
        SpiLcdDisplay::SetMediaOverlayActive(active);
        DisplayLockGuard lock(this);
        if (status_bar_) {
            if (active) lv_obj_add_flag(status_bar_, LV_OBJ_FLAG_HIDDEN);
            else lv_obj_clear_flag(status_bar_, LV_OBJ_FLAG_HIDDEN);
        }
        UpdateFaceVisibilityLocked();
    }

    bool IsLiveVideoActive() const override {
        return video_active_.load();
    }

    void ShowVideoFrame(uint8_t* jpeg_data, size_t jpeg_len, void* work_buf, size_t work_len) {
        if (!jpeg_data || jpeg_len < 128) return;
        const size_t fb_size = DISPLAY_WIDTH * DISPLAY_HEIGHT * sizeof(uint16_t);
        if (!video_buf_) {
            video_buf_ = static_cast<uint8_t*>(heap_caps_malloc(fb_size, MALLOC_CAP_SPIRAM | MALLOC_CAP_8BIT));
            if (!video_buf_) {
                ESP_LOGE(TAG, "Failed to alloc PSRAM video framebuffer");
                return;
            }
            memset(video_buf_, 0, fb_size);
        }

        esp_jpeg_image_cfg_t jcfg = {};
        jcfg.indata = jpeg_data;
        jcfg.indata_size = jpeg_len;
        jcfg.outbuf = video_buf_;
        jcfg.outbuf_size = fb_size;
        jcfg.out_format = JPEG_IMAGE_FORMAT_RGB565;
        jcfg.out_scale = JPEG_IMAGE_SCALE_0;
        jcfg.flags.swap_color_bytes = 0;
        jcfg.advanced.working_buffer = work_buf;
        jcfg.advanced.working_buffer_size = work_len;

        esp_jpeg_image_output_t out_img = {};
        if (esp_jpeg_decode(&jcfg, &out_img) != ESP_OK) {
            return;
        }

        if (lvgl_port_lock(100)) {
            if (!video_canvas_ || !lv_obj_is_valid(video_canvas_)) {
                video_canvas_ = lv_canvas_create(lv_layer_top());
                lv_canvas_set_buffer(video_canvas_, video_buf_, DISPLAY_WIDTH, DISPLAY_HEIGHT, LV_COLOR_FORMAT_RGB565);
                lv_obj_set_pos(video_canvas_, 0, 0);
                lv_obj_set_size(video_canvas_, DISPLAY_WIDTH, DISPLAY_HEIGHT);
                lv_obj_clear_flag(video_canvas_, LV_OBJ_FLAG_CLICKABLE);
            }
            video_active_.store(true);
            lv_obj_invalidate(video_canvas_);
            lvgl_port_unlock();
        }
    }

    void StopVideo() {
        video_active_.store(false);
        if (lvgl_port_lock(200)) {
            if (video_canvas_ && lv_obj_is_valid(video_canvas_)) {
                lv_obj_del(video_canvas_);
            }
            video_canvas_ = nullptr;
            UpdateFaceVisibilityLocked();
            lvgl_port_unlock();
        }
    }
};

class MovecallMojiESP32S3 : public WifiBoard {
private:
    i2c_master_bus_handle_t codec_i2c_bus_;
    Button boot_button_;
    Display* display_;

    void InitializeCodecI2c() {
        // Initialize I2C peripheral
        i2c_master_bus_config_t i2c_bus_cfg = {
            .i2c_port = I2C_NUM_0,
            .sda_io_num = AUDIO_CODEC_I2C_SDA_PIN,
            .scl_io_num = AUDIO_CODEC_I2C_SCL_PIN,
            .clk_source = I2C_CLK_SRC_DEFAULT,
            .glitch_ignore_cnt = 7,
            .intr_priority = 0,
            .trans_queue_depth = 0,
            .flags = {
                .enable_internal_pullup = 1,
            },
        };
        ESP_ERROR_CHECK(i2c_new_master_bus(&i2c_bus_cfg, &codec_i2c_bus_));
    }

    // SPI初始化
    void InitializeSpi() {
        ESP_LOGI(TAG, "Initialize SPI bus");
        spi_bus_config_t buscfg = GC9A01_PANEL_BUS_SPI_CONFIG(DISPLAY_SPI_SCLK_PIN, DISPLAY_SPI_MOSI_PIN, 
                                    DISPLAY_WIDTH * DISPLAY_HEIGHT * sizeof(uint16_t));
        ESP_ERROR_CHECK(spi_bus_initialize(SPI3_HOST, &buscfg, SPI_DMA_CH_AUTO));
    }

    // GC9A01初始化
    void InitializeGc9a01Display() {
        ESP_LOGI(TAG, "Init GC9A01 display");

        ESP_LOGI(TAG, "Install panel IO");
        esp_lcd_panel_io_handle_t io_handle = NULL;
        esp_lcd_panel_io_spi_config_t io_config = GC9A01_PANEL_IO_SPI_CONFIG(DISPLAY_SPI_CS_PIN, DISPLAY_SPI_DC_PIN, NULL, NULL);
        io_config.pclk_hz = DISPLAY_SPI_SCLK_HZ;
        ESP_ERROR_CHECK(esp_lcd_new_panel_io_spi(SPI3_HOST, &io_config, &io_handle));
    
        ESP_LOGI(TAG, "Install GC9A01 panel driver");
        esp_lcd_panel_handle_t panel_handle = NULL;
        esp_lcd_panel_dev_config_t panel_config = {};
        panel_config.reset_gpio_num = DISPLAY_SPI_RESET_PIN;    // Set to -1 if not use
        panel_config.rgb_endian = LCD_RGB_ENDIAN_BGR;           //LCD_RGB_ENDIAN_RGB;
        panel_config.bits_per_pixel = 16;                       // Implemented by LCD command `3Ah` (16/18)

        ESP_ERROR_CHECK(esp_lcd_new_panel_gc9a01(io_handle, &panel_config, &panel_handle));
        ESP_ERROR_CHECK(esp_lcd_panel_reset(panel_handle));
        ESP_ERROR_CHECK(esp_lcd_panel_init(panel_handle));
        ESP_ERROR_CHECK(esp_lcd_panel_invert_color(panel_handle, true));
        ESP_ERROR_CHECK(esp_lcd_panel_mirror(panel_handle, true, false));
        ESP_ERROR_CHECK(esp_lcd_panel_disp_on_off(panel_handle, true)); 

        display_ = new CustomLcdDisplay(io_handle, panel_handle,
                                        DISPLAY_WIDTH, DISPLAY_HEIGHT, DISPLAY_OFFSET_X, DISPLAY_OFFSET_Y, DISPLAY_MIRROR_X, DISPLAY_MIRROR_Y, DISPLAY_SWAP_XY);
    }

    void InitializeButtons() {
        boot_button_.OnClick([this]() {
            auto& app = Application::GetInstance();
            if (app.GetDeviceState() == kDeviceStateStarting && !WifiStation::GetInstance().IsConnected()) {
                ResetWifiConfiguration();
            }
            app.ToggleChatState();
        });
    }

public:
    MovecallMojiESP32S3() : boot_button_(BOOT_BUTTON_GPIO) {  
        InitializeCodecI2c();
        InitializeSpi();
        InitializeGc9a01Display();
        InitializeButtons();
        GetBacklight()->RestoreBrightness();
    }

    void StartVideoReceiver() {
        xTaskCreatePinnedToCore([](void* arg) {
            auto* disp = static_cast<CustomLcdDisplay*>(arg);
            constexpr size_t kMaxJpeg = 32 * 1024;
            constexpr size_t kWorkBuf = 8 * 1024;
            uint8_t* jpeg_buf = static_cast<uint8_t*>(heap_caps_malloc(kMaxJpeg, MALLOC_CAP_SPIRAM | MALLOC_CAP_8BIT));
            uint8_t* work_buf = static_cast<uint8_t*>(heap_caps_malloc(kWorkBuf, MALLOC_CAP_SPIRAM | MALLOC_CAP_8BIT));
            if (!jpeg_buf || !work_buf) {
                ESP_LOGE(TAG, "PSRAM alloc failed for MJPEG video receiver");
                vTaskDelete(nullptr);
                return;
            }

            int srv = socket(AF_INET, SOCK_STREAM, IPPROTO_IP);
            if (srv < 0) {
                vTaskDelete(nullptr);
                return;
            }
            int opt = 1;
            setsockopt(srv, SOL_SOCKET, SO_REUSEADDR, &opt, sizeof(opt));
            sockaddr_in addr = {};
            addr.sin_family = AF_INET;
            addr.sin_addr.s_addr = htonl(INADDR_ANY);
            addr.sin_port = htons(8891);
            if (bind(srv, reinterpret_cast<sockaddr*>(&addr), sizeof(addr)) != 0 || listen(srv, 1) != 0) {
                ESP_LOGE(TAG, "TCP MJPEG bind/listen :8891 failed");
                close(srv);
                vTaskDelete(nullptr);
                return;
            }
            ESP_LOGI(TAG, "Round LCD MJPEG TCP receiver listening on :8891");

            auto recv_exact = [](int fd, uint8_t* dst, size_t n) -> bool {
                size_t got = 0;
                while (got < n) {
                    int r = recv(fd, dst + got, n - got, 0);
                    if (r <= 0) return false;
                    got += static_cast<size_t>(r);
                }
                return true;
            };

            while (true) {
                int cli = accept(srv, nullptr, nullptr);
                if (cli < 0) {
                    vTaskDelay(pdMS_TO_TICKS(100));
                    continue;
                }
                struct timeval tv = { .tv_sec = 5, .tv_usec = 0 };
                setsockopt(cli, SOL_SOCKET, SO_RCVTIMEO, &tv, sizeof(tv));
                int nodelay = 1;
                setsockopt(cli, IPPROTO_TCP, TCP_NODELAY, &nodelay, sizeof(nodelay));

                uint8_t hdr[8];
                while (recv_exact(cli, hdr, 4)) {
                    if (memcmp(hdr, "STOP", 4) == 0) {
                        break;
                    }
                    if (memcmp(hdr, "MJPG", 4) != 0) {
                        break;
                    }
                    if (!recv_exact(cli, hdr + 4, 4)) break;
                    uint32_t flen = static_cast<uint32_t>(hdr[4]) |
                                    (static_cast<uint32_t>(hdr[5]) << 8) |
                                    (static_cast<uint32_t>(hdr[6]) << 16) |
                                    (static_cast<uint32_t>(hdr[7]) << 24);
                    if (flen == 0 || flen > kMaxJpeg) break;
                    if (!recv_exact(cli, jpeg_buf, flen)) break;
                    disp->ShowVideoFrame(jpeg_buf, flen, work_buf, kWorkBuf);
                }
                close(cli);
                disp->StopVideo();
            }
        }, "lcd_mjpg_rx", 6144, display_, 1, nullptr, 0);
    }

    virtual void StartNetwork() override {
        WifiBoard::StartNetwork();
        StartVideoReceiver();
    }

    virtual Led* GetLed() override {
        static SingleLed led_strip(BUILTIN_LED_GPIO);
        return &led_strip;
    }

    virtual Display* GetDisplay() override {
        return display_;
    }
    
    virtual Backlight* GetBacklight() override {
        static PwmBacklight backlight(DISPLAY_BACKLIGHT_PIN, DISPLAY_BACKLIGHT_OUTPUT_INVERT);
        return &backlight;
    }

    virtual AudioCodec* GetAudioCodec() override {
        static Es8311AudioCodec audio_codec(codec_i2c_bus_, I2C_NUM_0, AUDIO_INPUT_SAMPLE_RATE, AUDIO_OUTPUT_SAMPLE_RATE,
            AUDIO_I2S_GPIO_MCLK, AUDIO_I2S_GPIO_BCLK, AUDIO_I2S_GPIO_WS, AUDIO_I2S_GPIO_DOUT, AUDIO_I2S_GPIO_DIN,
            AUDIO_CODEC_PA_PIN, AUDIO_CODEC_ES8311_ADDR);
        return &audio_codec;
    }
};

DECLARE_BOARD(MovecallMojiESP32S3);
