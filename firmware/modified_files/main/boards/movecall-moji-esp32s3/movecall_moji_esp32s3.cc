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
#include <jpeg_decoder.h>
#include <lwip/sockets.h>
#include <atomic>
#include <cmath>
#include <cstring>
#include <ctime>
#include <cstdio>
#include <string>

#define TAG "MovecallMojiESP32S3"

class CustomLcdDisplay : public SpiLcdDisplay {
private:
    lv_obj_t* ring_arc_ = nullptr;
    lv_obj_t* clock_label_ = nullptr;
    lv_timer_t* clock_timer_ = nullptr;
    bool has_chat_text_ = false;
    bool is_busy_state_ = false;
    std::string display_mode_ = "face";   // "face" | "clock"
    std::string clock_style_  = "analog"; // "digital" | "minimal" | "analog" | "desk"
    lv_obj_t* clock_root_ = nullptr;
    lv_obj_t* ck_arc_ = nullptr;
    lv_obj_t* ck_lbl1_ = nullptr;
    lv_obj_t* ck_lbl2_ = nullptr;
    lv_obj_t* ck_lbl3_ = nullptr;
    lv_obj_t* ck_colon_ = nullptr;
    lv_obj_t* ck_hand_h_ = nullptr;
    lv_obj_t* ck_hand_m_ = nullptr;
    lv_obj_t* ck_hand_s_ = nullptr;
    lv_point_precise_t ck_pts_h_[2]{};
    lv_point_precise_t ck_pts_m_[2]{};
    lv_point_precise_t ck_pts_s_[2]{};
    lv_point_precise_t ck_tick_pts_[12][2]{};
    std::atomic<bool> video_active_{false};
    lv_obj_t* video_canvas_ = nullptr;
    uint8_t* video_buf_ = nullptr;

    void DestroyClockFace() {
        if (clock_root_ && lv_obj_is_valid(clock_root_)) {
            lv_obj_del(clock_root_);
        }
        clock_root_ = nullptr;
        ck_arc_ = nullptr;
        ck_lbl1_ = nullptr;
        ck_lbl2_ = nullptr;
        ck_lbl3_ = nullptr;
        ck_colon_ = nullptr;
        ck_hand_h_ = nullptr;
        ck_hand_m_ = nullptr;
        ck_hand_s_ = nullptr;
    }

    void BuildClockFace() {
        DestroyClockFace();
        auto screen = lv_screen_active();
        clock_root_ = lv_obj_create(screen);
        lv_obj_remove_style_all(clock_root_);
        lv_obj_set_size(clock_root_, DISPLAY_WIDTH, DISPLAY_HEIGHT);
        lv_obj_set_pos(clock_root_, 0, 0);
        lv_obj_set_style_bg_color(clock_root_, lv_color_black(), 0);
        lv_obj_set_style_bg_opa(clock_root_, LV_OPA_COVER, 0);
        lv_obj_clear_flag(clock_root_, LV_OBJ_FLAG_CLICKABLE);

        if (clock_style_ == "digital") {
            // Apple Watch Activity Ring Digital
            ck_arc_ = lv_arc_create(clock_root_);
            lv_obj_set_size(ck_arc_, 234, 234);
            lv_obj_center(ck_arc_);
            lv_arc_set_rotation(ck_arc_, 270);
            lv_arc_set_bg_angles(ck_arc_, 0, 360);
            lv_arc_set_range(ck_arc_, 0, 60);
            lv_obj_remove_style(ck_arc_, nullptr, LV_PART_KNOB);
            lv_obj_clear_flag(ck_arc_, LV_OBJ_FLAG_CLICKABLE);
            lv_obj_set_style_bg_opa(ck_arc_, LV_OPA_TRANSP, 0);
            lv_obj_set_style_arc_width(ck_arc_, 5, LV_PART_MAIN);
            lv_obj_set_style_arc_color(ck_arc_, lv_color_hex(0x1E293B), LV_PART_MAIN);
            lv_obj_set_style_arc_width(ck_arc_, 5, LV_PART_INDICATOR);
            lv_obj_set_style_arc_color(ck_arc_, lv_color_hex(0x38BDF8), LV_PART_INDICATOR);
            lv_obj_set_style_arc_rounded(ck_arc_, true, LV_PART_INDICATOR);

            ck_lbl1_ = lv_label_create(clock_root_);
            lv_obj_set_style_text_font(ck_lbl1_, &lv_font_montserrat_48, 0);
            lv_obj_set_style_text_color(ck_lbl1_, lv_color_white(), 0);
            lv_obj_align(ck_lbl1_, LV_ALIGN_CENTER, 0, -14);

            ck_lbl2_ = lv_label_create(clock_root_);
            lv_obj_set_style_text_font(ck_lbl2_, &lv_font_montserrat_22, 0);
            lv_obj_set_style_text_color(ck_lbl2_, lv_color_hex(0x38BDF8), 0);
            lv_obj_align(ck_lbl2_, LV_ALIGN_CENTER, 0, 28);

            ck_lbl3_ = lv_label_create(clock_root_);
            lv_obj_set_style_text_font(ck_lbl3_, &lv_font_montserrat_14, 0);
            lv_obj_set_style_text_color(ck_lbl3_, lv_color_hex(0x94A3B8), 0);
            lv_obj_align(ck_lbl3_, LV_ALIGN_CENTER, 0, 64);
        } else if (clock_style_ == "minimal") {
            // Pixel Watch Concentric Minimal
            ck_arc_ = lv_arc_create(clock_root_);
            lv_obj_set_size(ck_arc_, 234, 234);
            lv_obj_center(ck_arc_);
            lv_arc_set_bg_angles(ck_arc_, 0, 360);
            lv_arc_set_angles(ck_arc_, 0, 0);
            lv_obj_remove_style(ck_arc_, nullptr, LV_PART_KNOB);
            lv_obj_remove_style(ck_arc_, nullptr, LV_PART_INDICATOR);
            lv_obj_clear_flag(ck_arc_, LV_OBJ_FLAG_CLICKABLE);
            lv_obj_set_style_bg_opa(ck_arc_, LV_OPA_TRANSP, 0);
            lv_obj_set_style_arc_width(ck_arc_, 2, LV_PART_MAIN);
            lv_obj_set_style_arc_color(ck_arc_, lv_color_hex(0x1E293B), LV_PART_MAIN);

            ck_lbl3_ = lv_label_create(clock_root_);
            lv_obj_set_style_text_font(ck_lbl3_, &lv_font_montserrat_14, 0);
            lv_obj_set_style_text_color(ck_lbl3_, lv_color_hex(0x64748B), 0);
            lv_obj_align(ck_lbl3_, LV_ALIGN_TOP_MID, 0, 22);

            ck_lbl1_ = lv_label_create(clock_root_);
            lv_obj_set_style_text_font(ck_lbl1_, &lv_font_montserrat_48, 0);
            lv_obj_set_style_text_color(ck_lbl1_, lv_color_hex(0xF8FAFC), 0);
            lv_obj_align(ck_lbl1_, LV_ALIGN_CENTER, 0, -24);

            ck_lbl2_ = lv_label_create(clock_root_);
            lv_obj_set_style_text_font(ck_lbl2_, &lv_font_montserrat_48, 0);
            lv_obj_set_style_text_color(ck_lbl2_, lv_color_hex(0x38BDF8), 0);
            lv_obj_align(ck_lbl2_, LV_ALIGN_CENTER, 0, 28);
        } else if (clock_style_ == "desk") {
            // Circular Neon Flip Clock
            ck_arc_ = lv_arc_create(clock_root_);
            lv_obj_set_size(ck_arc_, 234, 234);
            lv_obj_center(ck_arc_);
            lv_arc_set_bg_angles(ck_arc_, 0, 360);
            lv_arc_set_angles(ck_arc_, 0, 0);
            lv_obj_remove_style(ck_arc_, nullptr, LV_PART_KNOB);
            lv_obj_remove_style(ck_arc_, nullptr, LV_PART_INDICATOR);
            lv_obj_clear_flag(ck_arc_, LV_OBJ_FLAG_CLICKABLE);
            lv_obj_set_style_bg_opa(ck_arc_, LV_OPA_TRANSP, 0);
            lv_obj_set_style_arc_width(ck_arc_, 3, LV_PART_MAIN);
            lv_obj_set_style_arc_color(ck_arc_, lv_color_hex(0x0284C7), LV_PART_MAIN);
            lv_obj_set_style_arc_opa(ck_arc_, LV_OPA_50, LV_PART_MAIN);

            ck_lbl3_ = lv_label_create(clock_root_);
            lv_obj_set_style_text_font(ck_lbl3_, &lv_font_montserrat_14, 0);
            lv_obj_set_style_text_color(ck_lbl3_, lv_color_hex(0x94A3B8), 0);
            lv_obj_align(ck_lbl3_, LV_ALIGN_TOP_MID, 0, 28);

            auto make_tile = [&](int x_off, lv_color_t txt_col) -> lv_obj_t* {
                lv_obj_t* box = lv_obj_create(clock_root_);
                lv_obj_remove_style_all(box);
                lv_obj_set_size(box, 82, 74);
                lv_obj_align(box, LV_ALIGN_CENTER, x_off, 0);
                lv_obj_set_style_bg_color(box, lv_color_hex(0x0F172A), 0);
                lv_obj_set_style_bg_opa(box, LV_OPA_COVER, 0);
                lv_obj_set_style_radius(box, 12, 0);
                lv_obj_set_style_border_width(box, 1, 0);
                lv_obj_set_style_border_color(box, lv_color_hex(0x334155), 0);
                lv_obj_t* lbl = lv_label_create(box);
                lv_obj_set_style_text_font(lbl, &lv_font_montserrat_48, 0);
                lv_obj_set_style_text_color(lbl, txt_col, 0);
                lv_obj_center(lbl);
                lv_obj_t* sep = lv_obj_create(box);
                lv_obj_remove_style_all(sep);
                lv_obj_set_size(sep, 80, 2);
                lv_obj_center(sep);
                lv_obj_set_style_bg_color(sep, lv_color_black(), 0);
                lv_obj_set_style_bg_opa(sep, LV_OPA_70, 0);
                return lbl;
            };
            ck_lbl1_ = make_tile(-49, lv_color_white());
            ck_lbl2_ = make_tile(49, lv_color_hex(0x7DD3FC));

            ck_colon_ = lv_label_create(clock_root_);
            lv_obj_set_style_text_font(ck_colon_, &lv_font_montserrat_28, 0);
            lv_obj_set_style_text_color(ck_colon_, lv_color_hex(0x38BDF8), 0);
            lv_label_set_text(ck_colon_, ":");
            lv_obj_align(ck_colon_, LV_ALIGN_CENTER, 0, -2);
        } else {
            // "analog" — Luxury Circular Analog Watch
            const float cx = 120.0f, cy = 120.0f;
            for (int i = 0; i < 12; ++i) {
                float ang = (i * 30.0f - 90.0f) * 3.14159265f / 180.0f;
                bool major = (i % 3 == 0);
                float r_out = 113.0f;
                float r_in  = major ? 99.0f : 104.0f;
                ck_tick_pts_[i][0].x = cx + r_in * cosf(ang);
                ck_tick_pts_[i][0].y = cy + r_in * sinf(ang);
                ck_tick_pts_[i][1].x = cx + r_out * cosf(ang);
                ck_tick_pts_[i][1].y = cy + r_out * sinf(ang);
                lv_obj_t* tk = lv_line_create(clock_root_);
                lv_line_set_points(tk, ck_tick_pts_[i], 2);
                lv_obj_set_style_line_width(tk, major ? 3 : 2, 0);
                lv_obj_set_style_line_color(tk, major ? lv_color_white() : lv_color_hex(0x475569), 0);
                lv_obj_set_style_line_rounded(tk, true, 0);
            }

            ck_lbl3_ = lv_label_create(clock_root_);
            lv_obj_set_style_text_font(ck_lbl3_, &lv_font_montserrat_14, 0);
            lv_obj_set_style_text_color(ck_lbl3_, lv_color_hex(0x94A3B8), 0);
            lv_obj_align(ck_lbl3_, LV_ALIGN_CENTER, 0, 50);

            auto make_hand = [&](int w, lv_color_t col) -> lv_obj_t* {
                lv_obj_t* ln = lv_line_create(clock_root_);
                lv_obj_set_style_line_width(ln, w, 0);
                lv_obj_set_style_line_color(ln, col, 0);
                lv_obj_set_style_line_rounded(ln, true, 0);
                return ln;
            };
            ck_hand_h_ = make_hand(5, lv_color_hex(0xF8FAFC));
            ck_hand_m_ = make_hand(3, lv_color_hex(0x38BDF8));
            ck_hand_s_ = make_hand(2, lv_color_hex(0xF43F5E));

            lv_obj_t* cap = lv_obj_create(clock_root_);
            lv_obj_remove_style_all(cap);
            lv_obj_set_size(cap, 10, 10);
            lv_obj_center(cap);
            lv_obj_set_style_radius(cap, 5, 0);
            lv_obj_set_style_bg_color(cap, lv_color_hex(0xF43F5E), 0);
            lv_obj_set_style_bg_opa(cap, LV_OPA_COVER, 0);
            lv_obj_set_style_border_width(cap, 2, 0);
            lv_obj_set_style_border_color(cap, lv_color_white(), 0);
        }
        UpdateClockVisibility();
    }

    void UpdateClockVisibility() {
        time_t now = time(nullptr);
        struct tm ti {};
        localtime_r(&now, &ti);
        bool time_valid = (ti.tm_year + 1900) >= 2024;
        bool want_full_clock = (display_mode_ == "clock") && !media_overlay_active_ && !video_active_.load() && !is_busy_state_;

        if (want_full_clock) {
            if (!clock_root_ || !lv_obj_is_valid(clock_root_)) {
                BuildClockFace();
            }
            if (clock_root_) {
                lv_obj_clear_flag(clock_root_, LV_OBJ_FLAG_HIDDEN);
                lv_obj_move_foreground(clock_root_);
            }
            if (clock_label_) lv_obj_add_flag(clock_label_, LV_OBJ_FLAG_HIDDEN);

            static const char* kDays[] = {"CN", "T2", "T3", "T4", "T5", "T6", "T7"};
            char date_buf[24];
            if (time_valid) {
                snprintf(date_buf, sizeof(date_buf), "%s, %02d/%02d", kDays[ti.tm_wday % 7], ti.tm_mday, ti.tm_mon + 1);
            } else {
                snprintf(date_buf, sizeof(date_buf), "--/--");
            }
            if (ck_lbl3_) lv_label_set_text(ck_lbl3_, date_buf);

            if (clock_style_ == "digital") {
                char hm[8], ss[8];
                snprintf(hm, sizeof(hm), "%02d:%02d", ti.tm_hour, ti.tm_min);
                snprintf(ss, sizeof(ss), ":%02d", ti.tm_sec);
                if (ck_lbl1_) lv_label_set_text(ck_lbl1_, hm);
                if (ck_lbl2_) lv_label_set_text(ck_lbl2_, ss);
                if (ck_arc_) lv_arc_set_value(ck_arc_, ti.tm_sec);
            } else if (clock_style_ == "minimal") {
                char hh[4], mm[4];
                snprintf(hh, sizeof(hh), "%02d", ti.tm_hour);
                snprintf(mm, sizeof(mm), "%02d", ti.tm_min);
                if (ck_lbl1_) lv_label_set_text(ck_lbl1_, hh);
                if (ck_lbl2_) lv_label_set_text(ck_lbl2_, mm);
            } else if (clock_style_ == "desk") {
                char hh[4], mm[4];
                snprintf(hh, sizeof(hh), "%02d", ti.tm_hour);
                snprintf(mm, sizeof(mm), "%02d", ti.tm_min);
                if (ck_lbl1_) lv_label_set_text(ck_lbl1_, hh);
                if (ck_lbl2_) lv_label_set_text(ck_lbl2_, mm);
                if (ck_colon_) lv_obj_set_style_text_opa(ck_colon_, (ti.tm_sec % 2 == 0) ? LV_OPA_COVER : LV_OPA_30, 0);
            } else {
                // analog hands
                const float cx = 120.0f, cy = 120.0f;
                auto pt = [](float x, float y) -> lv_point_precise_t {
                    return {static_cast<lv_value_precise_t>(lroundf(x)), static_cast<lv_value_precise_t>(lroundf(y))};
                };
                float a_h = (((ti.tm_hour % 12) + ti.tm_min / 60.0f) * 30.0f - 90.0f) * 3.14159265f / 180.0f;
                float a_m = ((ti.tm_min + ti.tm_sec / 60.0f) * 6.0f - 90.0f) * 3.14159265f / 180.0f;
                float a_s = (ti.tm_sec * 6.0f - 90.0f) * 3.14159265f / 180.0f;

                ck_pts_h_[0] = pt(cx, cy);
                ck_pts_h_[1] = pt(cx + 54.0f * cosf(a_h), cy + 54.0f * sinf(a_h));
                ck_pts_m_[0] = pt(cx, cy);
                ck_pts_m_[1] = pt(cx + 80.0f * cosf(a_m), cy + 80.0f * sinf(a_m));
                ck_pts_s_[0] = pt(cx - 16.0f * cosf(a_s), cy - 16.0f * sinf(a_s));
                ck_pts_s_[1] = pt(cx + 90.0f * cosf(a_s), cy + 90.0f * sinf(a_s));
                if (ck_hand_h_) lv_line_set_points(ck_hand_h_, ck_pts_h_, 2);
                if (ck_hand_m_) lv_line_set_points(ck_hand_m_, ck_pts_m_, 2);
                if (ck_hand_s_) lv_line_set_points(ck_hand_s_, ck_pts_s_, 2);
            }
            return;
        }

        if (clock_root_ && lv_obj_is_valid(clock_root_)) {
            lv_obj_add_flag(clock_root_, LV_OBJ_FLAG_HIDDEN);
        }
        if (!clock_label_) return;
        if (time_valid && !has_chat_text_ && !media_overlay_active_ && !video_active_.load()) {
            char buf[8];
            snprintf(buf, sizeof(buf), "%02d:%02d", ti.tm_hour, ti.tm_min);
            lv_label_set_text(clock_label_, buf);
            lv_obj_clear_flag(clock_label_, LV_OBJ_FLAG_HIDDEN);
        } else {
            lv_obj_add_flag(clock_label_, LV_OBJ_FLAG_HIDDEN);
        }
    }

    static void ClockTimerCb(lv_timer_t* t) {
        auto* self = static_cast<CustomLcdDisplay*>(lv_timer_get_user_data(t));
        if (self) self->UpdateClockVisibility();
    }

    void SetHaloColor(uint32_t hex, lv_opa_t opa = LV_OPA_COVER) {
        if (!ring_arc_) return;
        lv_obj_set_style_arc_color(ring_arc_, lv_color_hex(hex), LV_PART_MAIN);
        lv_obj_set_style_arc_opa(ring_arc_, opa, LV_PART_MAIN);
    }

    void ApplyRoundUiStyle() {
        auto screen = lv_screen_active();
        lv_color_t bg = lv_color_black();
        lv_color_t fg = lv_color_hex(0xF8FAFC);

        // Pure black seamless circular canvas
        lv_obj_set_style_bg_color(screen, bg, 0);
        lv_obj_set_style_bg_opa(screen, LV_OPA_COVER, 0);
        lv_obj_set_style_text_color(screen, fg, 0);

        // 1) Luminous 360-degree outer status halo ring hugging the 240x240 circular bezel
        if (!ring_arc_) {
            ring_arc_ = lv_arc_create(screen);
            lv_obj_set_size(ring_arc_, 236, 236);
            lv_obj_center(ring_arc_);
            lv_arc_set_bg_angles(ring_arc_, 0, 360);
            lv_arc_set_angles(ring_arc_, 0, 0);
            lv_obj_remove_style(ring_arc_, nullptr, LV_PART_KNOB);
            lv_obj_remove_style(ring_arc_, nullptr, LV_PART_INDICATOR);
            lv_obj_clear_flag(ring_arc_, LV_OBJ_FLAG_CLICKABLE);
            lv_obj_set_style_arc_width(ring_arc_, 4, LV_PART_MAIN);
            lv_obj_set_style_bg_opa(ring_arc_, LV_OPA_TRANSP, 0);
            SetHaloColor(0x0284C7, LV_OPA_60);
        }

        if (container_) {
            lv_obj_set_style_bg_color(container_, bg, 0);
            lv_obj_set_style_bg_opa(container_, LV_OPA_TRANSP, 0);
            lv_obj_set_style_border_width(container_, 0, 0);
            lv_obj_set_flex_align(container_, LV_FLEX_ALIGN_START, LV_FLEX_ALIGN_CENTER, LV_FLEX_ALIGN_CENTER);
        }

        // 2) Floating Dynamic-Island style top pill centered in the upper circular chord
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

        // 3) Center & bottom circular-safe content area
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

        // 4) Subtle ambient clock at the bottom chord when idle
        if (!clock_label_) {
            clock_label_ = lv_label_create(screen);
            lv_obj_set_style_text_font(clock_label_, &lv_font_montserrat_20, 0);
            lv_obj_set_style_text_color(clock_label_, lv_color_hex(0x7DD3FC), 0);
            lv_obj_set_style_text_opa(clock_label_, LV_OPA_80, 0);
            lv_obj_align(clock_label_, LV_ALIGN_BOTTOM_MID, 0, -16);
            lv_label_set_text(clock_label_, "");
            lv_obj_add_flag(clock_label_, LV_OBJ_FLAG_HIDDEN);
        }
        if (!clock_timer_) {
            clock_timer_ = lv_timer_create(ClockTimerCb, 1000, this);
        }
        if (ring_arc_) {
            lv_obj_move_foreground(ring_arc_);
        }
        UpdateClockVisibility();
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
            std::string cs = s.GetString("clock_style", "analog");
            if (dm == "clock" || dm == "face") display_mode_ = dm;
            if (cs == "digital" || cs == "minimal" || cs == "analog" || cs == "desk") clock_style_ = cs;
        }
        DisplayLockGuard lock(this);
        ApplyRoundUiStyle();
    }

    ~CustomLcdDisplay() {
        if (clock_timer_) {
            lv_timer_delete(clock_timer_);
            clock_timer_ = nullptr;
        }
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
        if (strstr(status, "nghe") || strstr(status, "Nghe") || strstr(status, "Listening")) {
            is_busy_state_ = true;
            SetHaloColor(0x10B981, LV_OPA_COVER);  // Vibrant emerald when listening
        } else if (strstr(status, "nói") || strstr(status, "Nói") || strstr(status, "Speaking")) {
            is_busy_state_ = true;
            SetHaloColor(0x38BDF8, LV_OPA_COVER);  // Luminous cyan when speaking
        } else if (strstr(status, "kết nối") || strstr(status, "Kết nối") || strstr(status, "Khởi") || strstr(status, "Connect")) {
            is_busy_state_ = false;
            SetHaloColor(0xF59E0B, LV_OPA_90);     // Warm amber when connecting
        } else if (strstr(status, "lỗi") || strstr(status, "Lỗi") || strstr(status, "Mất")) {
            is_busy_state_ = false;
            SetHaloColor(0xF43F5E, LV_OPA_COVER);  // Soft crimson on error
        } else {
            is_busy_state_ = false;
            SetHaloColor(0x0284C7, LV_OPA_60);     // Calm ocean glow when idle/ready
        }
        UpdateClockVisibility();
    }

    const char* GetDisplayMode() const override { return display_mode_.c_str(); }
    const char* GetClockStyle() const override { return clock_style_.c_str(); }

    bool SetDisplayMode(const char* mode) override {
        if (!mode) return false;
        std::string m(mode);
        if (m != "face" && m != "clock") return false;
        display_mode_ = m;
        {
            Settings s("display", true);
            s.SetString("disp_mode", display_mode_);
        }
        DisplayLockGuard lock(this);
        if (display_mode_ == "clock") BuildClockFace();
        else UpdateClockVisibility();
        return true;
    }

    bool SetClockStyle(const char* style) override {
        if (!style) return false;
        std::string st(style);
        if (st != "digital" && st != "minimal" && st != "analog" && st != "desk") return false;
        clock_style_ = st;
        display_mode_ = "clock";
        {
            Settings s("display", true);
            s.SetString("clock_style", clock_style_);
            s.SetString("disp_mode", display_mode_);
        }
        DisplayLockGuard lock(this);
        BuildClockFace();
        return true;
    }

    void SetChatMessage(const char* role, const char* content) override {
        SpiLcdDisplay::SetChatMessage(role, content);
        DisplayLockGuard lock(this);
        has_chat_text_ = (content != nullptr && content[0] != '\0');
        UpdateClockVisibility();
    }

    void SetMediaOverlayActive(bool active) override {
        SpiLcdDisplay::SetMediaOverlayActive(active);
        DisplayLockGuard lock(this);
        if (status_bar_) {
            if (active) lv_obj_add_flag(status_bar_, LV_OBJ_FLAG_HIDDEN);
            else lv_obj_clear_flag(status_bar_, LV_OBJ_FLAG_HIDDEN);
        }
        if (ring_arc_) {
            if (active) lv_obj_add_flag(ring_arc_, LV_OBJ_FLAG_HIDDEN);
            else lv_obj_clear_flag(ring_arc_, LV_OBJ_FLAG_HIDDEN);
        }
        UpdateClockVisibility();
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
