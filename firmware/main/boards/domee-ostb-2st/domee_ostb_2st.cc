#include "wifi_board.h"
#include "codecs/box_audio_codec.h"
#include "display/lcd_display.h"
#include "application.h"
#include "button.h"
#include "config.h"
#include "led/single_led.h"
#include "backlight.h"

#include <wifi_station.h>
#include <esp_log.h>
#include <esp_lcd_panel_vendor.h>
#include <esp_lcd_panel_io.h>
#include <esp_lcd_panel_ops.h>
#include <esp_lcd_nv3023.h>
#include <driver/i2c_master.h>
#include <driver/spi_common.h>
#include <driver/rtc_io.h>
#include <esp_adc/adc_oneshot.h>
#include <esp_lvgl_port.h>
#include <esp_heap_caps.h>
#include <esp_timer.h>
#include <jpeg_decoder.h>
#include <lwip/sockets.h>
#include <lwip/netdb.h>
#include <freertos/FreeRTOS.h>
#include <freertos/task.h>

#include <atomic>
#include <cmath>
#include <cstdio>
#include <cstring>
#include <ctime>
#include <string>

#define TAG "DomeeOstb2st"

// Exact 33-command NV3023 panel init sequence extracted from stock domee-ostb-2st v2.5.2
static const nv3023_lcd_init_cmd_t kNv3023InitCmds[] = {
    {0xfd, (uint8_t[]){0x06, 0x08}, 2, 0},
    {0x61, (uint8_t[]){0x07, 0x04}, 2, 0},
    {0x62, (uint8_t[]){0x00, 0x44, 0x45}, 3, 0},
    {0x63, (uint8_t[]){0x41, 0x07, 0x12, 0x12}, 4, 0},
    {0x64, (uint8_t[]){0x37}, 1, 0},
    {0x65, (uint8_t[]){0x09, 0x10, 0x21}, 3, 0},
    {0x66, (uint8_t[]){0x09, 0x10, 0x21}, 3, 0},
    {0x67, (uint8_t[]){0x20, 0x40}, 2, 0},
    {0x68, (uint8_t[]){0x90, 0x4c, 0x7c, 0x66}, 4, 0},
    {0xb1, (uint8_t[]){0x0f, 0x02, 0x01}, 3, 0},
    {0xb4, (uint8_t[]){0x01}, 1, 0},
    {0xb5, (uint8_t[]){0x02, 0x02, 0x0a, 0x14}, 4, 0},
    {0xb6, (uint8_t[]){0x04, 0x01, 0x9f, 0x00, 0x02}, 5, 0},
    {0xdf, (uint8_t[]){0x11}, 1, 0},
    {0xe2, (uint8_t[]){0x13, 0x00, 0x00, 0x30, 0x33, 0x3f}, 6, 0},
    {0xe5, (uint8_t[]){0x3f, 0x33, 0x30, 0x00, 0x00, 0x13}, 6, 0},
    {0xe1, (uint8_t[]){0x00, 0x57}, 2, 0},
    {0xe4, (uint8_t[]){0x58, 0x00}, 2, 0},
    {0xe0, (uint8_t[]){0x01, 0x03, 0x0d, 0x0e, 0x0e, 0x0c, 0x15, 0x19}, 8, 0},
    {0xe3, (uint8_t[]){0x1a, 0x16, 0x0c, 0x0f, 0x0e, 0x0d, 0x02, 0x01}, 8, 0},
    {0xe6, (uint8_t[]){0x00, 0xff}, 2, 0},
    {0xe7, (uint8_t[]){0x01, 0x04, 0x03, 0x03, 0x00, 0x12}, 6, 0},
    {0xe8, (uint8_t[]){0x00, 0x70, 0x00}, 3, 0},
    {0xec, (uint8_t[]){0x52}, 1, 0},
    {0xf1, (uint8_t[]){0x01, 0x01, 0x02}, 3, 0},
    {0xf6, (uint8_t[]){0x09, 0x10, 0x00, 0x00}, 4, 0},
    {0xfd, (uint8_t[]){0xfa, 0xfc}, 2, 0},
    {0x3a, (uint8_t[]){0x05}, 1, 0},
    {0x35, (uint8_t[]){0x00}, 1, 0},
    {0x36, (uint8_t[]){0x08}, 1, 0},
    {0x21, (uint8_t[]){}, 0, 0},
    {0x11, (uint8_t[]){}, 0, 200},
    {0x29, (uint8_t[]){}, 0, 10},
};

// =============================================================================
// CyberDeskDisplay — Signature Widescreen 284x240 Neon Cyber-Deck HUD
//   • Glass Top Telemetry Bar (Status Pill + Wi-Fi Signal + Real Battery %)
//   • Corner-Bracket Reticle Center Stage + Translucent Subtitle Card
//   • 6 Bespoke Widescreen Color Watch Faces (analog, digital, desk, minimal, radar, astro)
//   • Full-Screen PSRAM MJPEG Color YouTube Video Receiver (TCP :8891)
// =============================================================================
class CyberDeskDisplay : public SpiLcdDisplay {
private:
    // HUD Chrome Elements
    lv_obj_t* hud_top_bar_      = nullptr;
    lv_obj_t* hud_status_dot_   = nullptr;
    lv_obj_t* hud_status_lbl_   = nullptr;
    lv_obj_t* hud_wifi_lbl_     = nullptr;
    lv_obj_t* hud_bat_shell_    = nullptr;
    lv_obj_t* hud_bat_fill_     = nullptr;
    lv_obj_t* hud_bat_pct_      = nullptr;
    lv_obj_t* hud_footer_bar_   = nullptr;
    lv_obj_t* hud_clock_lbl_    = nullptr;
    lv_obj_t* hud_hint_lbl_     = nullptr;
    lv_obj_t* reticle_tl_       = nullptr;
    lv_obj_t* reticle_tr_       = nullptr;
    lv_obj_t* reticle_bl_       = nullptr;
    lv_obj_t* reticle_br_       = nullptr;
    lv_timer_t* hud_timer_      = nullptr;

    // Floating Notification Toast Pill (top layer)
    lv_obj_t* notif_pill_       = nullptr;
    lv_obj_t* notif_lbl_        = nullptr;
    lv_timer_t* notif_timer_    = nullptr;
    bool cyber_media_active_    = false;

    // Watch Face Overlay (thread-safe atomic enum)
    enum WfStyle : int {
        kWfOff = 0,
        kWfDigital,
        kWfAnalog,
        kWfDesk,
        kWfMinimal,
        kWfRadar,
        kWfAstro
    };
    static const char* WfStyleToName(int s) {
        switch (s) {
            case kWfDigital: return "digital";
            case kWfAnalog:  return "analog";
            case kWfDesk:    return "desk";
            case kWfMinimal: return "minimal";
            case kWfRadar:   return "radar";
            case kWfAstro:   return "astro";
            default:         return "off";
        }
    }
    static WfStyle ParseWfStyle(const std::string& style) {
        if (style.empty() || style == "off" || style == "none") return kWfOff;
        if (style == "analog")  return kWfAnalog;
        if (style == "digital") return kWfDigital;
        if (style == "desk")    return kWfDesk;
        if (style == "minimal") return kWfMinimal;
        if (style == "radar")   return kWfRadar;
        if (style == "astro")   return kWfAstro;
        return kWfDigital;
    }

    lv_obj_t* wf_root_          = nullptr;
    lv_timer_t* wf_timer_       = nullptr;
    std::atomic<int> wf_style_{kWfOff};

    // Analog (Chrono Cockpit)
    lv_obj_t* an_hr_line_       = nullptr;
    lv_obj_t* an_min_line_      = nullptr;
    lv_obj_t* an_sec_line_      = nullptr;
    lv_point_precise_t an_hr_pts_[2]  = {};
    lv_point_precise_t an_min_pts_[2] = {};
    lv_point_precise_t an_sec_pts_[2] = {};
    lv_obj_t* an_day_lbl_       = nullptr;
    lv_obj_t* an_date_lbl_      = nullptr;
    lv_obj_t* an_bat_lbl_       = nullptr;
    lv_obj_t* an_wifi_lbl_      = nullptr;
    lv_obj_t* an_sec_lbl_       = nullptr;

    // Digital / Desk / Minimal shared handles
    lv_obj_t* dg_hh_lbl_        = nullptr;
    lv_obj_t* dg_mm_lbl_        = nullptr;
    lv_obj_t* dg_sec_lbl_       = nullptr;
    lv_obj_t* dg_date_lbl_      = nullptr;
    lv_obj_t* dg_meta_lbl_      = nullptr;
    lv_obj_t* dg_sec_bar_       = nullptr;

    // Radar (Tactical Sonar HUD)
    lv_obj_t* rd_sweep_         = nullptr;
    lv_point_precise_t rd_pts_[2] = {};
    lv_obj_t* rd_blip1_         = nullptr;
    lv_obj_t* rd_blip2_         = nullptr;
    lv_obj_t* rd_time_lbl_      = nullptr;
    lv_obj_t* rd_bat_lbl_       = nullptr;
    lv_obj_t* rd_date_lbl_      = nullptr;
    int rd_angle_               = 0;

    // Astro (Orbital Mission Control)
    lv_obj_t* as_sat_           = nullptr;
    lv_obj_t* as_time_lbl_      = nullptr;
    lv_obj_t* as_sec_lbl_       = nullptr;
    lv_obj_t* as_date_lbl_      = nullptr;
    lv_obj_t* as_bat_lbl_       = nullptr;
    int as_angle_               = 0;

    // Battery telemetry cache (updated by board)
    std::atomic<int> bat_pct_{85};
    std::atomic<bool> bat_chg_{false};

    // PSRAM MJPEG Live Video (double-buffered)
    lv_obj_t* video_backdrop_   = nullptr;
    lv_obj_t* video_canvas_     = nullptr;
    uint16_t* video_buf_[2]     = {nullptr, nullptr};
    int video_active_buf_       = 0;
    int video_w_                = 0;
    int video_h_                = 0;
    std::atomic<bool> video_active_{false};

    static inline lv_value_precise_t P(float v) {
        return static_cast<lv_value_precise_t>(lroundf(v));
    }

    static const char* VnWeekday(int wday) {
        static const char* kDays[] = {"CN", "T2", "T3", "T4", "T5", "T6", "T7"};
        return (wday >= 0 && wday < 7) ? kDays[wday] : "--";
    }

    static int GetWifiBars() {
        auto& wf = WifiStation::GetInstance();
        if (!wf.IsConnected()) return 0;
        int rssi = wf.GetRssi();
        if (rssi >= -55) return 4;
        if (rssi >= -67) return 3;
        if (rssi >= -78) return 2;
        return 1;
    }

    void SetHudChromeHiddenLocked(bool hidden) {
        lv_obj_t* elems[] = {
            hud_top_bar_, hud_footer_bar_,
            reticle_tl_, reticle_tr_, reticle_bl_, reticle_br_
        };
        for (auto* el : elems) {
            if (el && lv_obj_is_valid(el)) {
                lv_obj_set_hidden(el, hidden);
            }
        }
    }

    void ApplyReticleColor(lv_color_t col) {
        lv_obj_t* corners[4] = {reticle_tl_, reticle_tr_, reticle_bl_, reticle_br_};
        for (auto* c : corners) {
            if (c && lv_obj_is_valid(c)) {
                lv_obj_set_style_border_color(c, col, 0);
            }
        }
        if (hud_status_dot_ && lv_obj_is_valid(hud_status_dot_)) {
            lv_obj_set_style_bg_color(hud_status_dot_, col, 0);
        }
        if (hud_top_bar_ && lv_obj_is_valid(hud_top_bar_)) {
            lv_obj_set_style_border_color(hud_top_bar_, col, 0);
        }
    }

    void SetupCyberHud() {
        DisplayLockGuard lock(this);
        lv_obj_t* scr = lv_screen_active();
        lv_obj_set_style_bg_color(scr, lv_color_hex(0x060A13), 0);
        lv_obj_set_style_bg_opa(scr, LV_OPA_COVER, 0);

        // Hide default narrow status bar so our custom glass bar owns top 30px
        if (status_bar_) {
            lv_obj_set_hidden(status_bar_, true);
        }
        if (container_) {
            lv_obj_set_style_bg_color(container_, lv_color_hex(0x060A13), 0);
            lv_obj_set_style_bg_opa(container_, LV_OPA_COVER, 0);
            lv_obj_set_style_pad_all(container_, 0, 0);
        }
        if (content_) {
            lv_obj_set_style_bg_opa(content_, LV_OPA_TRANSP, 0);
            lv_obj_set_style_pad_top(content_, 34, 0);
            lv_obj_set_style_pad_bottom(content_, 32, 0);
            lv_obj_set_style_pad_left(content_, 10, 0);
            lv_obj_set_style_pad_right(content_, 10, 0);
        }
        if (chat_message_label_) {
            lv_obj_set_width(chat_message_label_, DISPLAY_WIDTH - 32);
            lv_obj_set_style_text_align(chat_message_label_, LV_TEXT_ALIGN_CENTER, 0);
            lv_obj_set_style_text_color(chat_message_label_, lv_color_hex(0xE2E8F0), 0);
            lv_obj_set_style_bg_color(chat_message_label_, lv_color_hex(0x0F172A), 0);
            lv_obj_set_style_bg_opa(chat_message_label_, LV_OPA_80, 0);
            lv_obj_set_style_radius(chat_message_label_, 10, 0);
            lv_obj_set_style_pad_hor(chat_message_label_, 10, 0);
            lv_obj_set_style_pad_ver(chat_message_label_, 6, 0);
            lv_obj_set_style_border_width(chat_message_label_, 1, 0);
            lv_obj_set_style_border_color(chat_message_label_, lv_color_hex(0x1E293B), 0);
        }

        // 4 Cyber Corner Brackets framing the center stage
        auto make_corner = [&](int x, int y, lv_border_side_t side) {
            lv_obj_t* c = lv_obj_create(scr);
            lv_obj_remove_style_all(c);
            lv_obj_set_size(c, 16, 16);
            lv_obj_set_pos(c, x, y);
            lv_obj_set_style_border_width(c, 2, 0);
            lv_obj_set_style_border_color(c, lv_color_hex(0x00E5FF), 0);
            lv_obj_set_style_border_side(c, side, 0);
            lv_obj_set_style_border_opa(c, LV_OPA_70, 0);
            lv_obj_set_clickable(c, false);
            return c;
        };
        reticle_tl_ = make_corner(8, 36, static_cast<lv_border_side_t>(LV_BORDER_SIDE_TOP | LV_BORDER_SIDE_LEFT));
        reticle_tr_ = make_corner(DISPLAY_WIDTH - 24, 36, static_cast<lv_border_side_t>(LV_BORDER_SIDE_TOP | LV_BORDER_SIDE_RIGHT));
        reticle_bl_ = make_corner(8, DISPLAY_HEIGHT - 50, static_cast<lv_border_side_t>(LV_BORDER_SIDE_BOTTOM | LV_BORDER_SIDE_LEFT));
        reticle_br_ = make_corner(DISPLAY_WIDTH - 24, DISPLAY_HEIGHT - 50, static_cast<lv_border_side_t>(LV_BORDER_SIDE_BOTTOM | LV_BORDER_SIDE_RIGHT));

        // Top Glass Telemetry Bar (284x30)
        hud_top_bar_ = lv_obj_create(scr);
        lv_obj_remove_style_all(hud_top_bar_);
        lv_obj_set_size(hud_top_bar_, DISPLAY_WIDTH, 30);
        lv_obj_set_pos(hud_top_bar_, 0, 0);
        lv_obj_set_style_bg_color(hud_top_bar_, lv_color_hex(0x0A1020), 0);
        lv_obj_set_style_bg_opa(hud_top_bar_, LV_OPA_90, 0);
        lv_obj_set_style_border_width(hud_top_bar_, 1, 0);
        lv_obj_set_style_border_side(hud_top_bar_, LV_BORDER_SIDE_BOTTOM, 0);
        lv_obj_set_style_border_color(hud_top_bar_, lv_color_hex(0x00E5FF), 0);
        lv_obj_set_style_border_opa(hud_top_bar_, LV_OPA_50, 0);

        // Status Dot + Label
        hud_status_dot_ = lv_obj_create(hud_top_bar_);
        lv_obj_remove_style_all(hud_status_dot_);
        lv_obj_set_size(hud_status_dot_, 8, 8);
        lv_obj_set_pos(hud_status_dot_, 10, 11);
        lv_obj_set_style_radius(hud_status_dot_, LV_RADIUS_CIRCLE, 0);
        lv_obj_set_style_bg_color(hud_status_dot_, lv_color_hex(0x00E5FF), 0);
        lv_obj_set_style_bg_opa(hud_status_dot_, LV_OPA_COVER, 0);

        // Subtle breathing pulse on status dot so the robot feels alive
        lv_anim_t pulse;
        lv_anim_init(&pulse);
        lv_anim_set_var(&pulse, hud_status_dot_);
        lv_anim_set_values(&pulse, LV_OPA_30, LV_OPA_COVER);
        lv_anim_set_duration(&pulse, 1100);
        lv_anim_set_reverse_duration(&pulse, 1100);
        lv_anim_set_repeat_count(&pulse, LV_ANIM_REPEAT_INFINITE);
        lv_anim_set_exec_cb(&pulse, [](void* obj, int32_t v) {
            lv_obj_set_style_bg_opa(static_cast<lv_obj_t*>(obj), static_cast<lv_opa_t>(v), 0);
        });
        lv_anim_start(&pulse);

        hud_status_lbl_ = lv_label_create(hud_top_bar_);
        lv_label_set_text(hud_status_lbl_, "Sẵn sàng");
        lv_obj_set_pos(hud_status_lbl_, 23, 6);
        lv_obj_set_width(hud_status_lbl_, 130);
        lv_label_set_long_mode(hud_status_lbl_, LV_LABEL_LONG_CLIP);
        lv_obj_set_style_text_color(hud_status_lbl_, lv_color_hex(0xF1F5F9), 0);
        lv_obj_set_style_text_font(hud_status_lbl_, &lv_font_montserrat_14, 0);

        // Wi-Fi Signal Indicator
        hud_wifi_lbl_ = lv_label_create(hud_top_bar_);
        lv_label_set_text(hud_wifi_lbl_, "W--");
        lv_obj_set_pos(hud_wifi_lbl_, 158, 7);
        lv_obj_set_style_text_color(hud_wifi_lbl_, lv_color_hex(0x38BDF8), 0);
        lv_obj_set_style_text_font(hud_wifi_lbl_, &lv_font_montserrat_14, 0);

        // Real Battery Gauge + Percentage
        hud_bat_shell_ = lv_obj_create(hud_top_bar_);
        lv_obj_remove_style_all(hud_bat_shell_);
        lv_obj_set_size(hud_bat_shell_, 26, 12);
        lv_obj_set_pos(hud_bat_shell_, 200, 9);
        lv_obj_set_style_radius(hud_bat_shell_, 3, 0);
        lv_obj_set_style_border_width(hud_bat_shell_, 1, 0);
        lv_obj_set_style_border_color(hud_bat_shell_, lv_color_hex(0x64748B), 0);
        lv_obj_set_style_bg_color(hud_bat_shell_, lv_color_hex(0x0F172A), 0);
        lv_obj_set_style_bg_opa(hud_bat_shell_, LV_OPA_COVER, 0);

        hud_bat_fill_ = lv_obj_create(hud_bat_shell_);
        lv_obj_remove_style_all(hud_bat_fill_);
        lv_obj_set_size(hud_bat_fill_, 18, 8);
        lv_obj_set_pos(hud_bat_fill_, 1, 1);
        lv_obj_set_style_radius(hud_bat_fill_, 2, 0);
        lv_obj_set_style_bg_color(hud_bat_fill_, lv_color_hex(0x22C55E), 0);
        lv_obj_set_style_bg_opa(hud_bat_fill_, LV_OPA_COVER, 0);

        hud_bat_pct_ = lv_label_create(hud_top_bar_);
        lv_label_set_text(hud_bat_pct_, "85%");
        lv_obj_set_pos(hud_bat_pct_, 230, 7);
        lv_obj_set_style_text_color(hud_bat_pct_, lv_color_hex(0xCBD5E1), 0);
        lv_obj_set_style_text_font(hud_bat_pct_, &lv_font_montserrat_14, 0);

        // Bottom Ambient Footer (284x28)
        hud_footer_bar_ = lv_obj_create(scr);
        lv_obj_remove_style_all(hud_footer_bar_);
        lv_obj_set_size(hud_footer_bar_, DISPLAY_WIDTH, 28);
        lv_obj_set_pos(hud_footer_bar_, 0, DISPLAY_HEIGHT - 28);
        lv_obj_set_style_bg_color(hud_footer_bar_, lv_color_hex(0x0A1020), 0);
        lv_obj_set_style_bg_opa(hud_footer_bar_, LV_OPA_80, 0);
        lv_obj_set_style_border_width(hud_footer_bar_, 1, 0);
        lv_obj_set_style_border_side(hud_footer_bar_, LV_BORDER_SIDE_TOP, 0);
        lv_obj_set_style_border_color(hud_footer_bar_, lv_color_hex(0x1E293B), 0);

        hud_clock_lbl_ = lv_label_create(hud_footer_bar_);
        lv_label_set_text(hud_clock_lbl_, "--:--");
        lv_obj_set_pos(hud_clock_lbl_, 12, 6);
        lv_obj_set_style_text_color(hud_clock_lbl_, lv_color_hex(0x38BDF8), 0);
        lv_obj_set_style_text_font(hud_clock_lbl_, &lv_font_montserrat_14, 0);

        hud_hint_lbl_ = lv_label_create(hud_footer_bar_);
        lv_label_set_text(hud_hint_lbl_, "HI LILY  |  2-MIC");
        lv_obj_set_pos(hud_hint_lbl_, 152, 6);
        lv_obj_set_style_text_color(hud_hint_lbl_, lv_color_hex(0x64748B), 0);
        lv_obj_set_style_text_font(hud_hint_lbl_, &lv_font_montserrat_14, 0);

        // 1 Hz HUD telemetry refresher
        hud_timer_ = lv_timer_create([](lv_timer_t* t) {
            auto* self = static_cast<CyberDeskDisplay*>(lv_timer_get_user_data(t));
            self->UpdateHudTelemetry();
        }, 1000, this);
    }

    void UpdateHudTelemetry() {
        if (video_active_.load()) return;
        time_t now = time(nullptr);
        struct tm ti;
        localtime_r(&now, &ti);
        if (hud_clock_lbl_ && lv_obj_is_valid(hud_clock_lbl_)) {
            if (ti.tm_year >= 120) {
                char tb[16];
                snprintf(tb, sizeof(tb), "%02d:%02d  %s", ti.tm_hour, ti.tm_min, VnWeekday(ti.tm_wday));
                lv_label_set_text(hud_clock_lbl_, tb);
            }
        }
        int bars = GetWifiBars();
        if (hud_wifi_lbl_ && lv_obj_is_valid(hud_wifi_lbl_)) {
            static const char* kSig[] = {"OFF", "W1", "W2", "W3", "W4"};
            lv_label_set_text(hud_wifi_lbl_, kSig[bars]);
            lv_obj_set_style_text_color(hud_wifi_lbl_,
                bars == 0 ? lv_color_hex(0xEF4444) : lv_color_hex(0x38BDF8), 0);
        }
        int pct = bat_pct_.load();
        bool chg = bat_chg_.load();
        if (hud_bat_shell_ && lv_obj_is_valid(hud_bat_shell_)) {
            lv_color_t border_col = chg ? lv_color_hex(0x00E5FF)
                                  : (pct <= 20 ? lv_color_hex(0xEF4444) : lv_color_hex(0x64748B));
            lv_obj_set_style_border_color(hud_bat_shell_, border_col, 0);
        }
        if (hud_bat_fill_ && lv_obj_is_valid(hud_bat_fill_)) {
            int fw = (pct * 22) / 100;
            if (fw < 2) fw = 2;
            lv_obj_set_width(hud_bat_fill_, fw);
            lv_color_t bc = chg ? lv_color_hex(0x38BDF8)
                          : (pct <= 20 ? lv_color_hex(0xEF4444)
                          : (pct <= 50 ? lv_color_hex(0xF59E0B) : lv_color_hex(0x22C55E)));
            lv_obj_set_style_bg_color(hud_bat_fill_, bc, 0);
        }
        if (hud_bat_pct_ && lv_obj_is_valid(hud_bat_pct_)) {
            char pb[12];
            snprintf(pb, sizeof(pb), "%s%d%%", chg ? "+" : "", pct);
            lv_label_set_text(hud_bat_pct_, pb);
            lv_color_t txt_col = chg ? lv_color_hex(0x38BDF8)
                               : (pct <= 20 ? lv_color_hex(0xEF4444) : lv_color_hex(0xCBD5E1));
            lv_obj_set_style_text_color(hud_bat_pct_, txt_col, 0);
        }
    }

    // ─────────────────────────────────────────────────────────────────────────
    // Watch Face Builders (284x240 Widescreen)
    // ─────────────────────────────────────────────────────────────────────────
    void DestroyWatchFaceLocked() {
        if (wf_timer_) {
            lv_timer_delete(wf_timer_);
            wf_timer_ = nullptr;
        }
        if (wf_root_ && lv_obj_is_valid(wf_root_)) {
            lv_obj_delete(wf_root_);
        }
        wf_root_ = nullptr;
        an_hr_line_ = an_min_line_ = an_sec_line_ = nullptr;
        an_day_lbl_ = an_date_lbl_ = an_bat_lbl_ = an_wifi_lbl_ = an_sec_lbl_ = nullptr;
        dg_hh_lbl_ = dg_mm_lbl_ = dg_sec_lbl_ = dg_date_lbl_ = dg_meta_lbl_ = dg_sec_bar_ = nullptr;
        rd_sweep_ = rd_blip1_ = rd_blip2_ = rd_time_lbl_ = rd_bat_lbl_ = rd_date_lbl_ = nullptr;
        as_sat_ = as_time_lbl_ = as_sec_lbl_ = as_date_lbl_ = as_bat_lbl_ = nullptr;
    }

    void BuildAnalogCockpit(lv_obj_t* root) {
        lv_obj_set_style_bg_color(root, lv_color_hex(0x050811), 0);
        // Left: 176x176 Chronograph Dial centered at (96, 120)
        const int cx = 96, cy = 120, r = 82;
        lv_obj_t* ring = lv_obj_create(root);
        lv_obj_remove_style_all(ring);
        lv_obj_set_size(ring, r * 2, r * 2);
        lv_obj_set_pos(ring, cx - r, cy - r);
        lv_obj_set_style_radius(ring, LV_RADIUS_CIRCLE, 0);
        lv_obj_set_style_bg_color(ring, lv_color_hex(0x0B1220), 0);
        lv_obj_set_style_bg_opa(ring, LV_OPA_COVER, 0);
        lv_obj_set_style_border_width(ring, 2, 0);
        lv_obj_set_style_border_color(ring, lv_color_hex(0x00E5FF), 0);

        // 12 Hour Markers
        for (int i = 0; i < 12; ++i) {
            float rad = (i * 30.0f - 90.0f) * 3.1415926f / 180.0f;
            bool major = (i % 3 == 0);
            int sz = major ? 6 : 3;
            int px = static_cast<int>(lroundf(cx + cosf(rad) * (r - 11))) - sz / 2;
            int py = static_cast<int>(lroundf(cy + sinf(rad) * (r - 11))) - sz / 2;
            lv_obj_t* dot = lv_obj_create(root);
            lv_obj_remove_style_all(dot);
            lv_obj_set_size(dot, sz, sz);
            lv_obj_set_pos(dot, px, py);
            lv_obj_set_style_radius(dot, LV_RADIUS_CIRCLE, 0);
            lv_obj_set_style_bg_color(dot, major ? lv_color_hex(0x00E5FF) : lv_color_hex(0x64748B), 0);
            lv_obj_set_style_bg_opa(dot, LV_OPA_COVER, 0);
        }

        // Hands
        an_hr_line_ = lv_line_create(root);
        lv_obj_set_style_line_width(an_hr_line_, 5, 0);
        lv_obj_set_style_line_color(an_hr_line_, lv_color_hex(0xF8FAFC), 0);
        lv_obj_set_style_line_rounded(an_hr_line_, true, 0);

        an_min_line_ = lv_line_create(root);
        lv_obj_set_style_line_width(an_min_line_, 3, 0);
        lv_obj_set_style_line_color(an_min_line_, lv_color_hex(0x38BDF8), 0);
        lv_obj_set_style_line_rounded(an_min_line_, true, 0);

        an_sec_line_ = lv_line_create(root);
        lv_obj_set_style_line_width(an_sec_line_, 2, 0);
        lv_obj_set_style_line_color(an_sec_line_, lv_color_hex(0xF43F5E), 0);
        lv_obj_set_style_line_rounded(an_sec_line_, true, 0);

        lv_obj_t* hub = lv_obj_create(root);
        lv_obj_remove_style_all(hub);
        lv_obj_set_size(hub, 10, 10);
        lv_obj_set_pos(hub, cx - 5, cy - 5);
        lv_obj_set_style_radius(hub, LV_RADIUS_CIRCLE, 0);
        lv_obj_set_style_bg_color(hub, lv_color_hex(0xF43F5E), 0);
        lv_obj_set_style_bg_opa(hub, LV_OPA_COVER, 0);

        // Right: Cockpit Telemetry Stack (x=188..276)
        lv_obj_t* card = lv_obj_create(root);
        lv_obj_remove_style_all(card);
        lv_obj_set_size(card, 88, 176);
        lv_obj_set_pos(card, 188, 32);
        lv_obj_set_style_radius(card, 12, 0);
        lv_obj_set_style_bg_color(card, lv_color_hex(0x0D1526), 0);
        lv_obj_set_style_bg_opa(card, LV_OPA_COVER, 0);
        lv_obj_set_style_border_width(card, 1, 0);
        lv_obj_set_style_border_color(card, lv_color_hex(0x1E3A5F), 0);

        an_day_lbl_ = lv_label_create(card);
        lv_obj_set_pos(an_day_lbl_, 10, 14);
        lv_obj_set_style_text_color(an_day_lbl_, lv_color_hex(0x00E5FF), 0);
        lv_obj_set_style_text_font(an_day_lbl_, &lv_font_montserrat_20, 0);

        an_date_lbl_ = lv_label_create(card);
        lv_obj_set_pos(an_date_lbl_, 10, 44);
        lv_obj_set_style_text_color(an_date_lbl_, lv_color_hex(0xE2E8F0), 0);
        lv_obj_set_style_text_font(an_date_lbl_, &lv_font_montserrat_14, 0);

        an_sec_lbl_ = lv_label_create(card);
        lv_obj_set_pos(an_sec_lbl_, 10, 76);
        lv_obj_set_style_text_color(an_sec_lbl_, lv_color_hex(0xF43F5E), 0);
        lv_obj_set_style_text_font(an_sec_lbl_, &lv_font_montserrat_20, 0);

        an_bat_lbl_ = lv_label_create(card);
        lv_obj_set_pos(an_bat_lbl_, 10, 118);
        lv_obj_set_style_text_color(an_bat_lbl_, lv_color_hex(0x22C55E), 0);
        lv_obj_set_style_text_font(an_bat_lbl_, &lv_font_montserrat_14, 0);

        an_wifi_lbl_ = lv_label_create(card);
        lv_obj_set_pos(an_wifi_lbl_, 10, 144);
        lv_obj_set_style_text_color(an_wifi_lbl_, lv_color_hex(0x38BDF8), 0);
        lv_obj_set_style_text_font(an_wifi_lbl_, &lv_font_montserrat_14, 0);
    }

    void BuildDigitalCyber(lv_obj_t* root) {
        lv_obj_set_style_bg_color(root, lv_color_hex(0x040711), 0);
        // Neon top accent bar
        lv_obj_t* bar = lv_obj_create(root);
        lv_obj_remove_style_all(bar);
        lv_obj_set_size(bar, 252, 3);
        lv_obj_set_pos(bar, 16, 18);
        lv_obj_set_style_bg_color(bar, lv_color_hex(0x00E5FF), 0);
        lv_obj_set_style_bg_opa(bar, LV_OPA_COVER, 0);

        dg_meta_lbl_ = lv_label_create(root);
        lv_obj_set_pos(dg_meta_lbl_, 16, 28);
        lv_obj_set_style_text_color(dg_meta_lbl_, lv_color_hex(0x94A3B8), 0);
        lv_obj_set_style_text_font(dg_meta_lbl_, &lv_font_montserrat_14, 0);

        // Giant Split-Tone HH : MM
        dg_hh_lbl_ = lv_label_create(root);
        lv_obj_set_pos(dg_hh_lbl_, 18, 66);
        lv_obj_set_style_text_color(dg_hh_lbl_, lv_color_hex(0x00E5FF), 0);
        lv_obj_set_style_text_font(dg_hh_lbl_, &lv_font_montserrat_48, 0);

        dg_mm_lbl_ = lv_label_create(root);
        lv_obj_set_pos(dg_mm_lbl_, 126, 66);
        lv_obj_set_style_text_color(dg_mm_lbl_, lv_color_hex(0xF8FAFC), 0);
        lv_obj_set_style_text_font(dg_mm_lbl_, &lv_font_montserrat_48, 0);

        dg_sec_lbl_ = lv_label_create(root);
        lv_obj_set_pos(dg_sec_lbl_, 226, 86);
        lv_obj_set_style_text_color(dg_sec_lbl_, lv_color_hex(0xF43F5E), 0);
        lv_obj_set_style_text_font(dg_sec_lbl_, &lv_font_montserrat_20, 0);

        // Animated Seconds Progress Bar
        lv_obj_t* track = lv_obj_create(root);
        lv_obj_remove_style_all(track);
        lv_obj_set_size(track, 252, 8);
        lv_obj_set_pos(track, 16, 148);
        lv_obj_set_style_radius(track, 4, 0);
        lv_obj_set_style_bg_color(track, lv_color_hex(0x1E293B), 0);
        lv_obj_set_style_bg_opa(track, LV_OPA_COVER, 0);

        dg_sec_bar_ = lv_obj_create(track);
        lv_obj_remove_style_all(dg_sec_bar_);
        lv_obj_set_size(dg_sec_bar_, 12, 8);
        lv_obj_set_pos(dg_sec_bar_, 0, 0);
        lv_obj_set_style_radius(dg_sec_bar_, 4, 0);
        lv_obj_set_style_bg_color(dg_sec_bar_, lv_color_hex(0x00E5FF), 0);
        lv_obj_set_style_bg_opa(dg_sec_bar_, LV_OPA_COVER, 0);

        dg_date_lbl_ = lv_label_create(root);
        lv_obj_set_pos(dg_date_lbl_, 16, 178);
        lv_obj_set_style_text_color(dg_date_lbl_, lv_color_hex(0xCBD5E1), 0);
        lv_obj_set_style_text_font(dg_date_lbl_, &lv_font_montserrat_20, 0);
    }

    void BuildDeskVfd(lv_obj_t* root) {
        lv_obj_set_style_bg_color(root, lv_color_hex(0x0D0905), 0);
        lv_obj_t* frame = lv_obj_create(root);
        lv_obj_remove_style_all(frame);
        lv_obj_set_size(frame, 260, 216);
        lv_obj_set_pos(frame, 12, 12);
        lv_obj_set_style_radius(frame, 14, 0);
        lv_obj_set_style_bg_color(frame, lv_color_hex(0x171008), 0);
        lv_obj_set_style_bg_opa(frame, LV_OPA_COVER, 0);
        lv_obj_set_style_border_width(frame, 2, 0);
        lv_obj_set_style_border_color(frame, lv_color_hex(0xF59E0B), 0);

        dg_meta_lbl_ = lv_label_create(frame);
        lv_obj_set_pos(dg_meta_lbl_, 14, 14);
        lv_obj_set_style_text_color(dg_meta_lbl_, lv_color_hex(0xD97706), 0);
        lv_obj_set_style_text_font(dg_meta_lbl_, &lv_font_montserrat_14, 0);

        dg_hh_lbl_ = lv_label_create(frame);
        lv_obj_set_pos(dg_hh_lbl_, 18, 56);
        lv_obj_set_style_text_color(dg_hh_lbl_, lv_color_hex(0xFBBF24), 0);
        lv_obj_set_style_text_font(dg_hh_lbl_, &lv_font_montserrat_48, 0);

        dg_mm_lbl_ = lv_label_create(frame);
        lv_obj_set_pos(dg_mm_lbl_, 126, 56);
        lv_obj_set_style_text_color(dg_mm_lbl_, lv_color_hex(0xFDE68A), 0);
        lv_obj_set_style_text_font(dg_mm_lbl_, &lv_font_montserrat_48, 0);

        dg_sec_lbl_ = lv_label_create(frame);
        lv_obj_set_pos(dg_sec_lbl_, 214, 76);
        lv_obj_set_style_text_color(dg_sec_lbl_, lv_color_hex(0xFB923C), 0);
        lv_obj_set_style_text_font(dg_sec_lbl_, &lv_font_montserrat_20, 0);

        lv_obj_t* track = lv_obj_create(frame);
        lv_obj_remove_style_all(track);
        lv_obj_set_size(track, 232, 6);
        lv_obj_set_pos(track, 14, 134);
        lv_obj_set_style_bg_color(track, lv_color_hex(0x2D1F0D), 0);
        lv_obj_set_style_bg_opa(track, LV_OPA_COVER, 0);

        dg_sec_bar_ = lv_obj_create(track);
        lv_obj_remove_style_all(dg_sec_bar_);
        lv_obj_set_size(dg_sec_bar_, 10, 6);
        lv_obj_set_pos(dg_sec_bar_, 0, 0);
        lv_obj_set_style_bg_color(dg_sec_bar_, lv_color_hex(0xF59E0B), 0);
        lv_obj_set_style_bg_opa(dg_sec_bar_, LV_OPA_COVER, 0);

        dg_date_lbl_ = lv_label_create(frame);
        lv_obj_set_pos(dg_date_lbl_, 14, 162);
        lv_obj_set_style_text_color(dg_date_lbl_, lv_color_hex(0xFCD34D), 0);
        lv_obj_set_style_text_font(dg_date_lbl_, &lv_font_montserrat_20, 0);
    }

    void BuildMinimalSwiss(lv_obj_t* root) {
        lv_obj_set_style_bg_color(root, lv_color_hex(0x050507), 0);
        // Swiss Red Vertical Divider
        lv_obj_t* div = lv_obj_create(root);
        lv_obj_remove_style_all(div);
        lv_obj_set_size(div, 3, 140);
        lv_obj_set_pos(div, 140, 40);
        lv_obj_set_style_bg_color(div, lv_color_hex(0xEF4444), 0);
        lv_obj_set_style_bg_opa(div, LV_OPA_COVER, 0);

        dg_hh_lbl_ = lv_label_create(root);
        lv_obj_set_pos(dg_hh_lbl_, 42, 74);
        lv_obj_set_style_text_color(dg_hh_lbl_, lv_color_hex(0xFFFFFF), 0);
        lv_obj_set_style_text_font(dg_hh_lbl_, &lv_font_montserrat_48, 0);

        dg_mm_lbl_ = lv_label_create(root);
        lv_obj_set_pos(dg_mm_lbl_, 162, 74);
        lv_obj_set_style_text_color(dg_mm_lbl_, lv_color_hex(0xEF4444), 0);
        lv_obj_set_style_text_font(dg_mm_lbl_, &lv_font_montserrat_48, 0);

        dg_date_lbl_ = lv_label_create(root);
        lv_obj_set_pos(dg_date_lbl_, 18, 198);
        lv_obj_set_style_text_color(dg_date_lbl_, lv_color_hex(0x9CA3AF), 0);
        lv_obj_set_style_text_font(dg_date_lbl_, &lv_font_montserrat_14, 0);

        dg_meta_lbl_ = lv_label_create(root);
        lv_obj_set_pos(dg_meta_lbl_, 192, 198);
        lv_obj_set_style_text_color(dg_meta_lbl_, lv_color_hex(0x6B7280), 0);
        lv_obj_set_style_text_font(dg_meta_lbl_, &lv_font_montserrat_14, 0);
    }

    void BuildRadarSonar(lv_obj_t* root) {
        lv_obj_set_style_bg_color(root, lv_color_hex(0x020C06), 0);
        const int cx = 96, cy = 120;
        const int radii[3] = {80, 54, 28};
        for (int r : radii) {
            lv_obj_t* c = lv_obj_create(root);
            lv_obj_remove_style_all(c);
            lv_obj_set_size(c, r * 2, r * 2);
            lv_obj_set_pos(c, cx - r, cy - r);
            lv_obj_set_style_radius(c, LV_RADIUS_CIRCLE, 0);
            lv_obj_set_style_border_width(c, 1, 0);
            lv_obj_set_style_border_color(c, lv_color_hex(0x14532D), 0);
        }
        // Crosshairs
        lv_obj_t* hline = lv_obj_create(root);
        lv_obj_remove_style_all(hline);
        lv_obj_set_size(hline, 160, 1);
        lv_obj_set_pos(hline, cx - 80, cy);
        lv_obj_set_style_bg_color(hline, lv_color_hex(0x14532D), 0);
        lv_obj_set_style_bg_opa(hline, LV_OPA_COVER, 0);

        lv_obj_t* vline = lv_obj_create(root);
        lv_obj_remove_style_all(vline);
        lv_obj_set_size(vline, 1, 160);
        lv_obj_set_pos(vline, cx, cy - 80);
        lv_obj_set_style_bg_color(vline, lv_color_hex(0x14532D), 0);
        lv_obj_set_style_bg_opa(vline, LV_OPA_COVER, 0);

        rd_sweep_ = lv_line_create(root);
        lv_obj_set_style_line_width(rd_sweep_, 2, 0);
        lv_obj_set_style_line_color(rd_sweep_, lv_color_hex(0x22C55E), 0);

        rd_blip1_ = lv_obj_create(root);
        lv_obj_remove_style_all(rd_blip1_);
        lv_obj_set_size(rd_blip1_, 6, 6);
        lv_obj_set_pos(rd_blip1_, cx + 32, cy - 28);
        lv_obj_set_style_radius(rd_blip1_, LV_RADIUS_CIRCLE, 0);
        lv_obj_set_style_bg_color(rd_blip1_, lv_color_hex(0x4ADE80), 0);
        lv_obj_set_style_bg_opa(rd_blip1_, LV_OPA_COVER, 0);

        rd_blip2_ = lv_obj_create(root);
        lv_obj_remove_style_all(rd_blip2_);
        lv_obj_set_size(rd_blip2_, 5, 5);
        lv_obj_set_pos(rd_blip2_, cx - 44, cy + 22);
        lv_obj_set_style_radius(rd_blip2_, LV_RADIUS_CIRCLE, 0);
        lv_obj_set_style_bg_color(rd_blip2_, lv_color_hex(0x86EFAC), 0);
        lv_obj_set_style_bg_opa(rd_blip2_, LV_OPA_COVER, 0);

        // Right Tactical Readout
        lv_obj_t* hdr = lv_label_create(root);
        lv_label_set_text(hdr, "SONAR HUD");
        lv_obj_set_pos(hdr, 188, 36);
        lv_obj_set_style_text_color(hdr, lv_color_hex(0x16A34A), 0);
        lv_obj_set_style_text_font(hdr, &lv_font_montserrat_14, 0);

        rd_time_lbl_ = lv_label_create(root);
        lv_obj_set_pos(rd_time_lbl_, 188, 68);
        lv_obj_set_style_text_color(rd_time_lbl_, lv_color_hex(0x4ADE80), 0);
        lv_obj_set_style_text_font(rd_time_lbl_, &lv_font_montserrat_28, 0);

        rd_date_lbl_ = lv_label_create(root);
        lv_obj_set_pos(rd_date_lbl_, 188, 118);
        lv_obj_set_style_text_color(rd_date_lbl_, lv_color_hex(0x86EFAC), 0);
        lv_obj_set_style_text_font(rd_date_lbl_, &lv_font_montserrat_14, 0);

        rd_bat_lbl_ = lv_label_create(root);
        lv_obj_set_pos(rd_bat_lbl_, 188, 154);
        lv_obj_set_style_text_color(rd_bat_lbl_, lv_color_hex(0x22C55E), 0);
        lv_obj_set_style_text_font(rd_bat_lbl_, &lv_font_montserrat_14, 0);
    }

    void BuildAstroOrbital(lv_obj_t* root) {
        lv_obj_set_style_bg_color(root, lv_color_hex(0x040614), 0);
        // Starfield dots
        static const int16_t kStars[][2] = {
            {20, 22}, {62, 18}, {140, 30}, {210, 18}, {264, 42},
            {28, 196}, {118, 212}, {244, 198}, {176, 224}, {48, 92}
        };
        for (auto& st : kStars) {
            lv_obj_t* s = lv_obj_create(root);
            lv_obj_remove_style_all(s);
            lv_obj_set_size(s, 3, 3);
            lv_obj_set_pos(s, st[0], st[1]);
            lv_obj_set_style_radius(s, LV_RADIUS_CIRCLE, 0);
            lv_obj_set_style_bg_color(s, lv_color_hex(0x94A3B8), 0);
            lv_obj_set_style_bg_opa(s, LV_OPA_70, 0);
        }
        // Left: Orbit Ring + Planet + Orbiting Satellite
        const int cx = 86, cy = 120;
        lv_obj_t* orbit = lv_obj_create(root);
        lv_obj_remove_style_all(orbit);
        lv_obj_set_size(orbit, 128, 128);
        lv_obj_set_pos(orbit, cx - 64, cy - 64);
        lv_obj_set_style_radius(orbit, LV_RADIUS_CIRCLE, 0);
        lv_obj_set_style_border_width(orbit, 1, 0);
        lv_obj_set_style_border_color(orbit, lv_color_hex(0x4C1D95), 0);

        lv_obj_t* planet = lv_obj_create(root);
        lv_obj_remove_style_all(planet);
        lv_obj_set_size(planet, 56, 56);
        lv_obj_set_pos(planet, cx - 28, cy - 28);
        lv_obj_set_style_radius(planet, LV_RADIUS_CIRCLE, 0);
        lv_obj_set_style_bg_color(planet, lv_color_hex(0x6366F1), 0);
        lv_obj_set_style_bg_opa(planet, LV_OPA_COVER, 0);
        lv_obj_set_style_border_width(planet, 3, 0);
        lv_obj_set_style_border_color(planet, lv_color_hex(0x38BDF8), 0);

        as_sat_ = lv_obj_create(root);
        lv_obj_remove_style_all(as_sat_);
        lv_obj_set_size(as_sat_, 12, 12);
        lv_obj_set_pos(as_sat_, cx + 58, cy - 6);
        lv_obj_set_style_radius(as_sat_, LV_RADIUS_CIRCLE, 0);
        lv_obj_set_style_bg_color(as_sat_, lv_color_hex(0xF472B6), 0);
        lv_obj_set_style_bg_opa(as_sat_, LV_OPA_COVER, 0);

        // Right: Mission Clock
        lv_obj_t* tag = lv_label_create(root);
        lv_label_set_text(tag, "ORBITAL DECK");
        lv_obj_set_pos(tag, 166, 40);
        lv_obj_set_style_text_color(tag, lv_color_hex(0xA78BFA), 0);
        lv_obj_set_style_text_font(tag, &lv_font_montserrat_14, 0);

        as_time_lbl_ = lv_label_create(root);
        lv_obj_set_pos(as_time_lbl_, 166, 72);
        lv_obj_set_style_text_color(as_time_lbl_, lv_color_hex(0xF8FAFC), 0);
        lv_obj_set_style_text_font(as_time_lbl_, &lv_font_montserrat_28, 0);

        as_sec_lbl_ = lv_label_create(root);
        lv_obj_set_pos(as_sec_lbl_, 166, 112);
        lv_obj_set_style_text_color(as_sec_lbl_, lv_color_hex(0x38BDF8), 0);
        lv_obj_set_style_text_font(as_sec_lbl_, &lv_font_montserrat_14, 0);

        as_date_lbl_ = lv_label_create(root);
        lv_obj_set_pos(as_date_lbl_, 166, 146);
        lv_obj_set_style_text_color(as_date_lbl_, lv_color_hex(0xCBD5E1), 0);
        lv_obj_set_style_text_font(as_date_lbl_, &lv_font_montserrat_14, 0);

        as_bat_lbl_ = lv_label_create(root);
        lv_obj_set_pos(as_bat_lbl_, 166, 174);
        lv_obj_set_style_text_color(as_bat_lbl_, lv_color_hex(0x22C55E), 0);
        lv_obj_set_style_text_font(as_bat_lbl_, &lv_font_montserrat_14, 0);
    }

    void UpdateWatchFaceTick() {
        if (!wf_root_ || !lv_obj_is_valid(wf_root_) || video_active_.load()) return;

        time_t now = time(nullptr);
        struct tm ti;
        localtime_r(&now, &ti);
        int hh = ti.tm_hour, mm = ti.tm_min, ss = ti.tm_sec;
        int pct = bat_pct_.load();
        bool chg = bat_chg_.load();
        int bars = GetWifiBars();

        char date_buf[48];
        if (ti.tm_year >= 120) {
            snprintf(date_buf, sizeof(date_buf), "%s %02d/%02d/%04d",
                     VnWeekday(ti.tm_wday), ti.tm_mday, ti.tm_mon + 1, ti.tm_year + 1900);
        } else {
            snprintf(date_buf, sizeof(date_buf), "Đang đồng bộ giờ...");
        }

        const int cur_wf = wf_style_.load();
        if (cur_wf == kWfAnalog) {
            const float cx = 96.0f, cy = 120.0f;
            float hr_rad  = (((hh % 12) * 30.0f + mm * 0.5f) - 90.0f) * 3.1415926f / 180.0f;
            float min_rad = ((mm * 6.0f + ss * 0.1f) - 90.0f) * 3.1415926f / 180.0f;
            float sec_rad = (ss * 6.0f - 90.0f) * 3.1415926f / 180.0f;

            an_hr_pts_[0] = {P(cx), P(cy)};
            an_hr_pts_[1] = {P(cx + cosf(hr_rad) * 44.0f), P(cy + sinf(hr_rad) * 44.0f)};
            lv_line_set_points(an_hr_line_, an_hr_pts_, 2);

            an_min_pts_[0] = {P(cx), P(cy)};
            an_min_pts_[1] = {P(cx + cosf(min_rad) * 62.0f), P(cy + sinf(min_rad) * 62.0f)};
            lv_line_set_points(an_min_line_, an_min_pts_, 2);

            an_sec_pts_[0] = {P(cx), P(cy)};
            an_sec_pts_[1] = {P(cx + cosf(sec_rad) * 70.0f), P(cy + sinf(sec_rad) * 70.0f)};
            lv_line_set_points(an_sec_line_, an_sec_pts_, 2);

            lv_label_set_text(an_day_lbl_, VnWeekday(ti.tm_wday));
            char sd[20];
            snprintf(sd, sizeof(sd), "%02d/%02d", ti.tm_mday, ti.tm_mon + 1);
            lv_label_set_text(an_date_lbl_, sd);
            char sb[16];
            snprintf(sb, sizeof(sb), ":%02d", ss);
            lv_label_set_text(an_sec_lbl_, sb);
            snprintf(sb, sizeof(sb), "BAT %s%d%%", chg ? "+" : "", pct);
            lv_label_set_text(an_bat_lbl_, sb);
            snprintf(sb, sizeof(sb), "WIFI %d/4", bars);
            lv_label_set_text(an_wifi_lbl_, sb);
        } else if (cur_wf == kWfDigital || cur_wf == kWfDesk || cur_wf == kWfMinimal) {
            char hb[8], mb[8], sb[12], meta[40];
            snprintf(hb, sizeof(hb), "%02d", hh);
            snprintf(mb, sizeof(mb), "%02d", mm);
            snprintf(sb, sizeof(sb), ":%02d", ss);
            lv_label_set_text(dg_hh_lbl_, hb);
            lv_label_set_text(dg_mm_lbl_, mb);
            if (dg_sec_lbl_) lv_label_set_text(dg_sec_lbl_, sb);
            if (dg_date_lbl_) lv_label_set_text(dg_date_lbl_, date_buf);
            if (dg_meta_lbl_) {
                if (cur_wf == kWfMinimal) {
                    snprintf(meta, sizeof(meta), "%s%d%%  W%d", chg ? "+" : "", pct, bars);
                } else {
                    snprintf(meta, sizeof(meta), "DOMEE DECK   |   BAT %s%d%%   W%d", chg ? "+" : "", pct, bars);
                }
                lv_label_set_text(dg_meta_lbl_, meta);
            }
            if (dg_sec_bar_) {
                int max_w = (cur_wf == kWfDesk) ? 232 : 252;
                int bw = (ss * max_w) / 59;
                if (bw < 6) bw = 6;
                lv_obj_set_width(dg_sec_bar_, bw);
            }
        } else if (cur_wf == kWfRadar) {
            rd_angle_ = (rd_angle_ + 18) % 360;
            float rad = (rd_angle_ - 90.0f) * 3.1415926f / 180.0f;
            rd_pts_[0] = {P(96.0f), P(120.0f)};
            rd_pts_[1] = {P(96.0f + cosf(rad) * 78.0f), P(120.0f + sinf(rad) * 78.0f)};
            lv_line_set_points(rd_sweep_, rd_pts_, 2);

            char tb[16], bb[24];
            snprintf(tb, sizeof(tb), "%02d:%02d", hh, mm);
            lv_label_set_text(rd_time_lbl_, tb);
            snprintf(bb, sizeof(bb), "%s %02d/%02d", VnWeekday(ti.tm_wday), ti.tm_mday, ti.tm_mon + 1);
            lv_label_set_text(rd_date_lbl_, bb);
            snprintf(bb, sizeof(bb), "PWR %s%d%%", chg ? "+" : "", pct);
            lv_label_set_text(rd_bat_lbl_, bb);
        } else if (cur_wf == kWfAstro) {
            as_angle_ = (as_angle_ + 12) % 360;
            float rad = as_angle_ * 3.1415926f / 180.0f;
            int sx = static_cast<int>(lroundf(86.0f + cosf(rad) * 64.0f)) - 6;
            int sy = static_cast<int>(lroundf(120.0f + sinf(rad) * 64.0f)) - 6;
            lv_obj_set_pos(as_sat_, sx, sy);

            char tb[16], sb[24], bb[24];
            snprintf(tb, sizeof(tb), "%02d:%02d", hh, mm);
            lv_label_set_text(as_time_lbl_, tb);
            snprintf(sb, sizeof(sb), "SEC :%02d", ss);
            lv_label_set_text(as_sec_lbl_, sb);
            snprintf(bb, sizeof(bb), "%s %02d/%02d", VnWeekday(ti.tm_wday), ti.tm_mday, ti.tm_mon + 1);
            lv_label_set_text(as_date_lbl_, bb);
            snprintf(bb, sizeof(bb), "CELL %s%d%%", chg ? "+" : "", pct);
            lv_label_set_text(as_bat_lbl_, bb);
        }
    }

public:
    CyberDeskDisplay(esp_lcd_panel_io_handle_t io, esp_lcd_panel_handle_t panel,
                     int width, int height, int offset_x, int offset_y,
                     bool mirror_x, bool mirror_y, bool swap_xy)
        : SpiLcdDisplay(io, panel, width, height, offset_x, offset_y, mirror_x, mirror_y, swap_xy) {
        SetupCyberHud();
    }

    void UpdateBatteryTelemetry(int pct, bool charging) {
        bat_pct_.store(pct);
        bat_chg_.store(charging);
    }

    bool IsLiveVideoActive() const override {
        return video_active_.load();
    }

    void SetStatus(const char* status) override {
        SpiLcdDisplay::SetStatus(status);
        DisplayLockGuard lock(this);
        if (hud_status_lbl_ && lv_obj_is_valid(hud_status_lbl_) && status) {
            lv_label_set_text(hud_status_lbl_, status);
            std::string st(status);
            if (st.find("nghe") != std::string::npos || st.find("Listening") != std::string::npos) {
                ApplyReticleColor(lv_color_hex(0x22C55E)); // Emerald Listening
            } else if (st.find("nói") != std::string::npos || st.find("Speaking") != std::string::npos) {
                ApplyReticleColor(lv_color_hex(0xA855F7)); // Violet Speaking
            } else if (st.find("kết nối") != std::string::npos || st.find("Connecting") != std::string::npos) {
                ApplyReticleColor(lv_color_hex(0xF59E0B)); // Amber Connecting
            } else {
                ApplyReticleColor(lv_color_hex(0x00E5FF)); // Cyan Idle
            }
        }
    }

    void SetMediaOverlayActive(bool active) override {
        SpiLcdDisplay::SetMediaOverlayActive(active);
        DisplayLockGuard lock(this);
        cyber_media_active_ = active;
        SetHudChromeHiddenLocked(cyber_media_active_ || wf_root_ != nullptr);
        if (wf_root_ && lv_obj_is_valid(wf_root_)) {
            lv_obj_set_hidden(wf_root_, cyber_media_active_);
        }
    }

    using SpiLcdDisplay::ShowNotification;
    void ShowNotification(const char* notification, int duration_ms = 3000) override {
        if (!notification) return;
        DisplayLockGuard lock(this);
        if (!notif_pill_ || !lv_obj_is_valid(notif_pill_)) {
            notif_pill_ = lv_obj_create(lv_layer_top());
            lv_obj_remove_style_all(notif_pill_);
            lv_obj_set_size(notif_pill_, LV_SIZE_CONTENT, LV_SIZE_CONTENT);
            lv_obj_set_style_max_width(notif_pill_, DISPLAY_WIDTH - 24, 0);
            lv_obj_set_style_bg_color(notif_pill_, lv_color_hex(0x0F172A), 0);
            lv_obj_set_style_bg_opa(notif_pill_, LV_OPA_90, 0);
            lv_obj_set_style_radius(notif_pill_, 12, 0);
            lv_obj_set_style_border_width(notif_pill_, 1, 0);
            lv_obj_set_style_border_color(notif_pill_, lv_color_hex(0x00E5FF), 0);
            lv_obj_set_style_pad_hor(notif_pill_, 12, 0);
            lv_obj_set_style_pad_ver(notif_pill_, 6, 0);
            lv_obj_set_clickable(notif_pill_, false);
            lv_obj_set_scrollable(notif_pill_, false);
            lv_obj_align(notif_pill_, LV_ALIGN_TOP_MID, 0, 34);

            notif_lbl_ = lv_label_create(notif_pill_);
            lv_obj_set_style_text_color(notif_lbl_, lv_color_hex(0xF8FAFC), 0);
            lv_obj_set_style_text_font(notif_lbl_, &lv_font_montserrat_14, 0);
            lv_obj_set_style_text_align(notif_lbl_, LV_TEXT_ALIGN_CENTER, 0);
        }
        lv_label_set_text(notif_lbl_, notification);
        lv_obj_set_hidden(notif_pill_, false);
        lv_obj_move_foreground(notif_pill_);

        if (notif_timer_) {
            lv_timer_delete(notif_timer_);
            notif_timer_ = nullptr;
        }
        uint32_t ms = (duration_ms > 200) ? static_cast<uint32_t>(duration_ms) : 2000;
        notif_timer_ = lv_timer_create([](lv_timer_t* t) {
            auto* self = static_cast<CyberDeskDisplay*>(lv_timer_get_user_data(t));
            if (self->notif_pill_ && lv_obj_is_valid(self->notif_pill_)) {
                lv_obj_set_hidden(self->notif_pill_, true);
            }
            self->notif_timer_ = nullptr;
        }, ms, this);
        lv_timer_set_repeat_count(notif_timer_, 1);
    }

    void SetWatchFace(const std::string& style) {
        DisplayLockGuard lock(this);
        DestroyWatchFaceLocked();
        WfStyle parsed = ParseWfStyle(style);
        wf_style_.store(parsed);
        if (parsed == kWfOff) {
            SetHudChromeHiddenLocked(cyber_media_active_);
            return;
        }
        wf_root_ = lv_obj_create(lv_screen_active());
        lv_obj_remove_style_all(wf_root_);
        lv_obj_set_size(wf_root_, DISPLAY_WIDTH, DISPLAY_HEIGHT);
        lv_obj_set_pos(wf_root_, 0, 0);
        lv_obj_set_style_bg_opa(wf_root_, LV_OPA_COVER, 0);
        lv_obj_set_scrollable(wf_root_, false);
        SetHudChromeHiddenLocked(true);

        uint32_t period_ms = 1000;
        switch (parsed) {
            case kWfAnalog:  BuildAnalogCockpit(wf_root_); break;
            case kWfDigital: BuildDigitalCyber(wf_root_);  break;
            case kWfDesk:    BuildDeskVfd(wf_root_);       break;
            case kWfMinimal: BuildMinimalSwiss(wf_root_);  break;
            case kWfRadar:   BuildRadarSonar(wf_root_);    period_ms = 120; break;
            case kWfAstro:   BuildAstroOrbital(wf_root_);  period_ms = 140; break;
            default:         BuildDigitalCyber(wf_root_);  break;
        }

        lv_obj_move_foreground(wf_root_);
        if (cyber_media_active_) {
            lv_obj_set_hidden(wf_root_, true);
        }
        UpdateWatchFaceTick();
        wf_timer_ = lv_timer_create([](lv_timer_t* t) {
            auto* self = static_cast<CyberDeskDisplay*>(lv_timer_get_user_data(t));
            self->UpdateWatchFaceTick();
        }, period_ms, this);
    }

    const char* GetDisplayMode() const override {
        return (wf_style_.load() == kWfOff) ? "face" : "clock";
    }

    bool SetDisplayMode(const char* mode) override {
        if (!mode) return false;
        std::string m(mode);
        if (m == "clock") {
            int cur = wf_style_.load();
            SetWatchFace(cur == kWfOff ? "digital" : WfStyleToName(cur));
            return true;
        }
        SetWatchFace("off");
        return true;
    }

    const char* GetClockStyle() const override {
        return WfStyleToName(wf_style_.load());
    }

    bool SetClockStyle(const char* style) override {
        if (!style) return false;
        SetWatchFace(std::string(style));
        return true;
    }

    void CycleWatchFace() {
        int next = (wf_style_.load() + 1) % 7;
        SetWatchFace(WfStyleToName(next));
    }

    void ShowJpegFrame(const uint8_t* jpeg_data, size_t jpeg_len, uint8_t* work_buf, size_t work_len) {
        const size_t frame_bytes = DISPLAY_WIDTH * DISPLAY_HEIGHT * sizeof(uint16_t);
        for (int i = 0; i < 2; ++i) {
            if (!video_buf_[i]) {
                video_buf_[i] = static_cast<uint16_t*>(
                    heap_caps_malloc(frame_bytes, MALLOC_CAP_SPIRAM | MALLOC_CAP_8BIT));
                if (!video_buf_[i]) return;
            }
        }
        const int next_buf = 1 - video_active_buf_;
        esp_jpeg_image_cfg_t jcfg = {};
        jcfg.indata = const_cast<uint8_t*>(jpeg_data);
        jcfg.indata_size = jpeg_len;
        jcfg.outbuf = reinterpret_cast<uint8_t*>(video_buf_[next_buf]);
        jcfg.outbuf_size = frame_bytes;
        jcfg.out_format = JPEG_IMAGE_FORMAT_RGB565;
        jcfg.out_scale = JPEG_IMAGE_SCALE_0;
        jcfg.flags.swap_color_bytes = 0;
        jcfg.advanced.working_buffer = work_buf;
        jcfg.advanced.working_buffer_size = work_len;

        esp_jpeg_image_output_t out_img = {};
        if (esp_jpeg_decode(&jcfg, &out_img) != ESP_OK) return;
        if (out_img.width <= 0 || out_img.height <= 0 ||
            out_img.width > DISPLAY_WIDTH || out_img.height > DISPLAY_HEIGHT) {
            return;
        }

        if (lvgl_port_lock(100)) {
            if (!video_backdrop_ || !lv_obj_is_valid(video_backdrop_)) {
                video_backdrop_ = lv_obj_create(lv_layer_top());
                lv_obj_remove_style_all(video_backdrop_);
                lv_obj_set_size(video_backdrop_, DISPLAY_WIDTH, DISPLAY_HEIGHT);
                lv_obj_set_pos(video_backdrop_, 0, 0);
                lv_obj_set_style_bg_color(video_backdrop_, lv_color_black(), 0);
                lv_obj_set_style_bg_opa(video_backdrop_, LV_OPA_COVER, 0);
                lv_obj_set_clickable(video_backdrop_, false);
            }
            if (!video_canvas_ || !lv_obj_is_valid(video_canvas_) ||
                video_w_ != out_img.width || video_h_ != out_img.height) {
                if (video_canvas_ && lv_obj_is_valid(video_canvas_)) {
                    lv_obj_delete(video_canvas_);
                }
                video_canvas_ = lv_canvas_create(video_backdrop_);
                lv_obj_set_size(video_canvas_, out_img.width, out_img.height);
                lv_obj_center(video_canvas_);
                lv_obj_set_clickable(video_canvas_, false);
                video_w_ = out_img.width;
                video_h_ = out_img.height;
            }
            lv_canvas_set_buffer(video_canvas_, video_buf_[next_buf],
                                 out_img.width, out_img.height, LV_COLOR_FORMAT_RGB565);
            video_active_buf_ = next_buf;
            video_active_.store(true);
            lv_obj_invalidate(video_canvas_);
            lvgl_port_unlock();
        }
    }

    void StopVideo() {
        video_active_.store(false);
        DisplayLockGuard lock(this);
        if (video_backdrop_ && lv_obj_is_valid(video_backdrop_)) {
            lv_obj_delete(video_backdrop_);
        }
        video_backdrop_ = nullptr;
        video_canvas_ = nullptr;
        video_w_ = video_h_ = 0;
    }
};

// =============================================================================
// DomeeOstb2st Board Class
// =============================================================================
class DomeeOstb2st : public WifiBoard {
private:
    i2c_master_bus_handle_t codec_i2c_bus_ = nullptr;
    adc_oneshot_unit_handle_t adc_handle_  = nullptr;
    Button boot_button_;
    Button volume_up_button_;
    Button volume_down_button_;
    CyberDeskDisplay* display_             = nullptr;
    esp_timer_handle_t bat_timer_          = nullptr;
    static constexpr int kBatSamples       = 5;
    int bat_raw_ring_[kBatSamples]         = {};
    int bat_raw_count_                     = 0;
    int bat_raw_idx_                       = 0;
    std::atomic<int> last_battery_pct_{85};
    std::atomic<bool> last_charging_{false};
    bool battery_adc_ok_                   = false;

    int PushBatteryRawSample(int raw) {
        bat_raw_ring_[bat_raw_idx_] = raw;
        bat_raw_idx_ = (bat_raw_idx_ + 1) % kBatSamples;
        if (bat_raw_count_ < kBatSamples) {
            ++bat_raw_count_;
        }
        int sum = 0;
        for (int i = 0; i < bat_raw_count_; ++i) {
            sum += bat_raw_ring_[i];
        }
        int avg_raw = sum / bat_raw_count_;
        // LiPo divider typical 12-bit range: ~2050 (3.3V) to ~2620 (4.2V)
        int pct = ((avg_raw - 2050) * 100) / (2620 - 2050);
        if (pct < 0) pct = 0;
        if (pct > 100) pct = 100;
        last_battery_pct_.store(pct);
        return pct;
    }

    // Single-owner ADC2 background sampler (runs only in esp_timer task)
    void PollBatteryFromTimer() {
        bool chg = (gpio_get_level(BATTERY_CHARGE_GPIO) == 0);
        last_charging_.store(chg);
        if (battery_adc_ok_ && adc_handle_) {
            int raw = 0;
            // Ignore errors when Wi-Fi holds ADC2; smooth valid readings over 5 samples
            if (adc_oneshot_read(adc_handle_, BATTERY_ADC_CHANNEL, &raw) == ESP_OK && raw > 500) {
                PushBatteryRawSample(raw);
            }
        }
        if (display_) {
            display_->UpdateBatteryTelemetry(last_battery_pct_.load(), chg);
        }
    }

    void StartBatteryPollTimer() {
        esp_timer_create_args_t t_args = {};
        t_args.callback = [](void* arg) {
            static_cast<DomeeOstb2st*>(arg)->PollBatteryFromTimer();
        };
        t_args.arg = this;
        t_args.name = "bat_poll";
        if (esp_timer_create(&t_args, &bat_timer_) == ESP_OK) {
            esp_timer_start_periodic(bat_timer_, 15ULL * 1000000ULL);
        }
    }

    static gpio_num_t PrepareBootGpio() {
        rtc_gpio_deinit(BOOT_BUTTON_GPIO);
        return BOOT_BUTTON_GPIO;
    }

    void InitializeBattery() {
        gpio_config_t pin = {};
        pin.pin_bit_mask = (1ULL << BATTERY_CHARGE_GPIO);
        pin.mode = GPIO_MODE_INPUT;
        pin.pull_up_en = GPIO_PULLUP_ENABLE;
        pin.pull_down_en = GPIO_PULLDOWN_DISABLE;
        pin.intr_type = GPIO_INTR_DISABLE;
        gpio_config(&pin);

        adc_oneshot_unit_init_cfg_t init_cfg = {};
        init_cfg.unit_id = BATTERY_ADC_UNIT;
        esp_err_t err = adc_oneshot_new_unit(&init_cfg, &adc_handle_);
        if (err == ESP_OK) {
            adc_oneshot_chan_cfg_t ch_cfg = {};
            ch_cfg.atten = ADC_ATTEN_DB_12;
            ch_cfg.bitwidth = ADC_BITWIDTH_12;
            err = adc_oneshot_config_channel(adc_handle_, BATTERY_ADC_CHANNEL, &ch_cfg);
            if (err == ESP_OK) {
                battery_adc_ok_ = true;
                int raw = 0;
                bool init_chg = (gpio_get_level(BATTERY_CHARGE_GPIO) == 0);
                last_charging_.store(init_chg);
                if (adc_oneshot_read(adc_handle_, BATTERY_ADC_CHANNEL, &raw) == ESP_OK && raw > 500) {
                    int pct = PushBatteryRawSample(raw);
                    ESP_LOGI(TAG, "Initial Battery ADC raw=%d -> %d%%, charging=%d",
                             raw, pct, init_chg);
                }
            } else {
                adc_oneshot_del_unit(adc_handle_);
                adc_handle_ = nullptr;
            }
        }
        if (!battery_adc_ok_) {
            ESP_LOGW(TAG, "Battery ADC2 unavailable (%s); using cached estimate", esp_err_to_name(err));
        }
    }

    void InitializeCodecI2c() {
        i2c_master_bus_config_t cfg = {};
        cfg.i2c_port = I2C_NUM_1;
        cfg.sda_io_num = AUDIO_CODEC_I2C_SDA_PIN;
        cfg.scl_io_num = AUDIO_CODEC_I2C_SCL_PIN;
        cfg.clk_source = I2C_CLK_SRC_DEFAULT;
        cfg.glitch_ignore_cnt = 7;
        cfg.flags.enable_internal_pullup = 1;
        ESP_ERROR_CHECK(i2c_new_master_bus(&cfg, &codec_i2c_bus_));
        ESP_ERROR_CHECK(i2c_master_probe(codec_i2c_bus_, AUDIO_CODEC_ES7210_ADDR >> 1, 100));
        ESP_ERROR_CHECK(i2c_master_probe(codec_i2c_bus_, AUDIO_CODEC_ES8311_ADDR >> 1, 100));
        ESP_LOGI(TAG, "ES7210 + ES8311 detected on I2C1 (SDA=%d, SCL=%d)",
                 AUDIO_CODEC_I2C_SDA_PIN, AUDIO_CODEC_I2C_SCL_PIN);
    }

    void InitializeDisplay() {
        spi_bus_config_t spi = {};
        spi.mosi_io_num = DISPLAY_SPI_MOSI_PIN;
        spi.miso_io_num = GPIO_NUM_NC;
        spi.sclk_io_num = DISPLAY_SPI_SCLK_PIN;
        spi.quadwp_io_num = GPIO_NUM_NC;
        spi.quadhd_io_num = GPIO_NUM_NC;
        spi.max_transfer_sz = DISPLAY_WIDTH * 40 * sizeof(uint16_t);
        ESP_ERROR_CHECK(spi_bus_initialize(DISPLAY_SPI_HOST, &spi, SPI_DMA_CH_AUTO));

        esp_lcd_panel_io_handle_t panel_io = nullptr;
        esp_lcd_panel_io_spi_config_t io = {};
        io.cs_gpio_num = DISPLAY_SPI_CS_PIN;
        io.dc_gpio_num = DISPLAY_SPI_DC_PIN;
        io.spi_mode = 0;
        io.pclk_hz = DISPLAY_SPI_SCLK_HZ;
        io.trans_queue_depth = 10;
        io.lcd_cmd_bits = 8;
        io.lcd_param_bits = 8;
        ESP_ERROR_CHECK(esp_lcd_new_panel_io_spi(
            static_cast<esp_lcd_spi_bus_handle_t>(DISPLAY_SPI_HOST), &io, &panel_io));

        nv3023_vendor_config_t vendor = {
            .init_cmds = kNv3023InitCmds,
            .init_cmds_size = sizeof(kNv3023InitCmds) / sizeof(nv3023_lcd_init_cmd_t),
        };
        esp_lcd_panel_dev_config_t panel_cfg = {};
        panel_cfg.reset_gpio_num = DISPLAY_SPI_RESET_PIN;
        panel_cfg.rgb_ele_order = LCD_RGB_ELEMENT_ORDER_BGR;
        panel_cfg.bits_per_pixel = 16;
        panel_cfg.vendor_config = &vendor;

        esp_lcd_panel_handle_t panel = nullptr;
        ESP_ERROR_CHECK(esp_lcd_new_panel_nv3023(panel_io, &panel_cfg, &panel));
        ESP_ERROR_CHECK(esp_lcd_panel_reset(panel));
        ESP_ERROR_CHECK(esp_lcd_panel_init(panel));
        ESP_ERROR_CHECK(esp_lcd_panel_swap_xy(panel, DISPLAY_SWAP_XY));
        ESP_ERROR_CHECK(esp_lcd_panel_mirror(panel, DISPLAY_MIRROR_X, DISPLAY_MIRROR_Y));
        ESP_ERROR_CHECK(esp_lcd_panel_invert_color(panel, DISPLAY_INVERT_COLOR));
        ESP_ERROR_CHECK(esp_lcd_panel_disp_on_off(panel, true));

        display_ = new CyberDeskDisplay(
            panel_io, panel,
            DISPLAY_WIDTH, DISPLAY_HEIGHT,
            DISPLAY_OFFSET_X, DISPLAY_OFFSET_Y,
            DISPLAY_MIRROR_X, DISPLAY_MIRROR_Y, DISPLAY_SWAP_XY);
        display_->UpdateBatteryTelemetry(last_battery_pct_.load(), last_charging_.load());
    }

    void InitializeButtons() {
        boot_button_.OnClick([this]() {
            auto& app = Application::GetInstance();
            if (app.GetDeviceState() == kDeviceStateStarting && !WifiStation::GetInstance().IsConnected()) {
                ResetWifiConfiguration();
            }
            app.ToggleChatState();
        });
        boot_button_.OnDoubleClick([this]() {
            if (display_) display_->CycleWatchFace();
        });
        boot_button_.OnLongPress([this]() {
            ResetWifiConfiguration();
        });

        volume_up_button_.OnClick([this]() {
            auto codec = GetAudioCodec();
            int vol = codec->output_volume() + 10;
            if (vol > 100) vol = 100;
            codec->SetOutputVolume(vol);
            if (display_) display_->ShowNotification("Âm lượng: " + std::to_string(vol) + "%");
        });
        volume_down_button_.OnClick([this]() {
            auto codec = GetAudioCodec();
            int vol = codec->output_volume() - 10;
            if (vol < 0) vol = 0;
            codec->SetOutputVolume(vol);
            if (display_) display_->ShowNotification("Âm lượng: " + std::to_string(vol) + "%");
        });
    }

    void StartVideoReceiver() {
        xTaskCreatePinnedToCore([](void* arg) {
            auto* disp = static_cast<CyberDeskDisplay*>(arg);
            constexpr size_t kMaxJpeg = 48 * 1024;
            constexpr size_t kWorkBuf = 8 * 1024;
            uint8_t* jpeg_buf = static_cast<uint8_t*>(
                heap_caps_malloc(kMaxJpeg, MALLOC_CAP_SPIRAM | MALLOC_CAP_8BIT));
            uint8_t* work_buf = static_cast<uint8_t*>(
                heap_caps_malloc(kWorkBuf, MALLOC_CAP_SPIRAM | MALLOC_CAP_8BIT));
            if (!jpeg_buf || !work_buf) {
                ESP_LOGE(TAG, "PSRAM alloc failed for MJPEG video receiver");
                if (jpeg_buf) heap_caps_free(jpeg_buf);
                if (work_buf) heap_caps_free(work_buf);
                vTaskDelete(nullptr);
                return;
            }

            int srv = socket(AF_INET, SOCK_STREAM, IPPROTO_IP);
            if (srv < 0) {
                heap_caps_free(jpeg_buf);
                heap_caps_free(work_buf);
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
                heap_caps_free(jpeg_buf);
                heap_caps_free(work_buf);
                vTaskDelete(nullptr);
                return;
            }
            ESP_LOGI(TAG, "Domee 284x240 MJPEG TCP receiver listening on :8891");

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
                        disp->StopVideo();
                        break;
                    }
                    if (memcmp(hdr, "JPEG", 4) != 0) break;
                    if (!recv_exact(cli, hdr + 4, 4)) break;
                    uint32_t jlen = static_cast<uint32_t>(hdr[4]) |
                                    (static_cast<uint32_t>(hdr[5]) << 8) |
                                    (static_cast<uint32_t>(hdr[6]) << 16) |
                                    (static_cast<uint32_t>(hdr[7]) << 24);
                    if (jlen == 0 || jlen > kMaxJpeg) break;
                    if (!recv_exact(cli, jpeg_buf, jlen)) break;
                    disp->ShowJpegFrame(jpeg_buf, jlen, work_buf, kWorkBuf);
                }
                disp->StopVideo();
                close(cli);
            }
        }, "mjpeg_rx", 8192, display_, 3, nullptr, 1);
    }

public:
    DomeeOstb2st()
        : boot_button_(PrepareBootGpio(), false, 1500, 350, false),
          volume_up_button_(VOLUME_UP_BUTTON_GPIO),
          volume_down_button_(VOLUME_DOWN_BUTTON_GPIO) {
        InitializeBattery();
        InitializeCodecI2c();
        InitializeDisplay();
        InitializeButtons();
        StartBatteryPollTimer();
        GetBacklight()->RestoreBrightness();
    }

    virtual void StartNetwork() override {
        WifiBoard::StartNetwork();
        StartVideoReceiver();
    }

    virtual Led* GetLed() override {
        static SingleLed led(BUILTIN_LED_GPIO);
        return &led;
    }

    virtual AudioCodec* GetAudioCodec() override {
        static BoxAudioCodec audio_codec(
            codec_i2c_bus_,
            AUDIO_INPUT_SAMPLE_RATE,
            AUDIO_OUTPUT_SAMPLE_RATE,
            AUDIO_I2S_GPIO_MCLK,
            AUDIO_I2S_GPIO_BCLK,
            AUDIO_I2S_GPIO_WS,
            AUDIO_I2S_GPIO_DOUT,
            AUDIO_I2S_GPIO_DIN,
            AUDIO_CODEC_PA_PIN,
            AUDIO_CODEC_ES8311_ADDR,
            AUDIO_CODEC_ES7210_ADDR,
            AUDIO_INPUT_REFERENCE);
        return &audio_codec;
    }

    virtual Display* GetDisplay() override {
        return display_;
    }

    virtual Backlight* GetBacklight() override {
        static PwmBacklight backlight(DISPLAY_BACKLIGHT_PIN, DISPLAY_BACKLIGHT_OUTPUT_INVERT);
        return &backlight;
    }

    virtual bool GetBatteryLevel(int& level, bool& charging, bool& discharging) override {
        level = last_battery_pct_.load();
        charging = last_charging_.load();
        discharging = !charging;
        return true;
    }
};

DECLARE_BOARD(DomeeOstb2st);
