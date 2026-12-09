#include "wifi_board.h"
#include "codecs/box_audio_codec.h"
#include "display/lcd_display.h"
#include "lvgl_theme.h"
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

LV_FONT_DECLARE(font_vn_16);
LV_FONT_DECLARE(font_vn_20);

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
// CyberDeskDisplay — Braun / Teenage Engineering Tactile Instrument HUD (284x240)
//   • Left Stage Card (188x224) + Right Instrument Strip (72x224)
//   • 100% Vietnamese-Safe Theme Font + Hardware Vector Wi-Fi & Battery Gauges
//   • 6 Showcase Widescreen Watch Faces (analog, digital, desk, minimal, radar, astro)
//   • Full-Screen PSRAM MJPEG Color YouTube Video Receiver (TCP :8891)
// =============================================================================
class CyberDeskDisplay : public SpiLcdDisplay {
private:
    struct WifiBarsWidget {
        lv_obj_t* bars[4] = {nullptr, nullptr, nullptr, nullptr};
        void Create(lv_obj_t* parent, int x, int y) {
            static const int kH[4] = {4, 7, 10, 13};
            for (int i = 0; i < 4; ++i) {
                lv_obj_t* b = lv_obj_create(parent);
                lv_obj_remove_style_all(b);
                lv_obj_set_size(b, 4, kH[i]);
                lv_obj_set_pos(b, x + i * 6, y + (13 - kH[i]));
                lv_obj_set_style_radius(b, 1, 0);
                lv_obj_set_style_bg_color(b, lv_color_hex(0x2A2F3A), 0);
                lv_obj_set_style_bg_opa(b, LV_OPA_COVER, 0);
                bars[i] = b;
            }
        }
        void Update(int level, lv_color_t active_col = lv_color_hex(0xF3F2EE),
                    lv_color_t dim_col = lv_color_hex(0x2A2F3A)) {
            lv_color_t col = (level == 0) ? lv_color_hex(0xEF4444) : active_col;
            for (int i = 0; i < 4; ++i) {
                if (!bars[i] || !lv_obj_is_valid(bars[i])) continue;
                lv_obj_set_style_bg_color(bars[i], (i < level) ? col : dim_col, 0);
            }
        }
        void Clear() {
            for (int i = 0; i < 4; ++i) bars[i] = nullptr;
        }
    };

    struct BatteryGaugeWidget {
        lv_obj_t* shell = nullptr;
        lv_obj_t* fill  = nullptr;
        lv_obj_t* nub   = nullptr;
        lv_obj_t* bolt  = nullptr;
        int max_fill_w  = 30;
        bool anim_on    = false;
        int last_base_w = -1;
        void Create(lv_obj_t* parent, int x, int y, int w = 36, int h = 14) {
            max_fill_w = w - 6;
            anim_on = false;
            last_base_w = -1;
            shell = lv_obj_create(parent);
            lv_obj_remove_style_all(shell);
            lv_obj_set_size(shell, w, h);
            lv_obj_set_pos(shell, x, y);
            lv_obj_set_style_radius(shell, 3, 0);
            lv_obj_set_style_border_width(shell, 1, 0);
            lv_obj_set_style_border_color(shell, lv_color_hex(0x525866), 0);
            lv_obj_set_style_bg_color(shell, lv_color_hex(0x121316), 0);
            lv_obj_set_style_bg_opa(shell, LV_OPA_COVER, 0);

            fill = lv_obj_create(shell);
            lv_obj_remove_style_all(fill);
            lv_obj_set_size(fill, max_fill_w, h - 6);
            lv_obj_set_pos(fill, 2, 2);
            lv_obj_set_style_radius(fill, 1, 0);
            lv_obj_set_style_bg_color(fill, lv_color_hex(0x22C55E), 0);
            lv_obj_set_style_bg_opa(fill, LV_OPA_COVER, 0);

            // Bright charging indicator dot inside shell (hidden unless charging)
            bolt = lv_obj_create(shell);
            lv_obj_remove_style_all(bolt);
            lv_obj_set_size(bolt, 6, 6);
            lv_obj_center(bolt);
            lv_obj_set_style_radius(bolt, LV_RADIUS_CIRCLE, 0);
            lv_obj_set_style_bg_color(bolt, lv_color_hex(0xFDE047), 0);
            lv_obj_set_style_bg_opa(bolt, LV_OPA_COVER, 0);
            lv_obj_set_flag(bolt, LV_OBJ_FLAG_HIDDEN, true);

            nub = lv_obj_create(parent);
            lv_obj_remove_style_all(nub);
            lv_obj_set_size(nub, 3, 6);
            lv_obj_set_pos(nub, x + w, y + (h - 6) / 2);
            lv_obj_set_style_radius(nub, 1, 0);
            lv_obj_set_style_bg_color(nub, lv_color_hex(0x525866), 0);
            lv_obj_set_style_bg_opa(nub, LV_OPA_COVER, 0);
        }
        void Update(int pct, bool chg) {
            if (!shell || !lv_obj_is_valid(shell)) return;
            lv_color_t border_col = chg ? lv_color_hex(0x22D3EE)
                                  : (pct <= 20 ? lv_color_hex(0xEF4444) : lv_color_hex(0x525866));
            lv_obj_set_style_border_color(shell, border_col, 0);
            if (nub && lv_obj_is_valid(nub)) {
                lv_obj_set_style_bg_color(nub, border_col, 0);
            }
            if (bolt && lv_obj_is_valid(bolt)) {
                lv_obj_set_flag(bolt, LV_OBJ_FLAG_HIDDEN, !chg);
            }
            if (fill && lv_obj_is_valid(fill)) {
                int fw = (pct * max_fill_w) / 100;
                if (fw < 2) fw = 2;
                if (fw > max_fill_w) fw = max_fill_w;
                lv_color_t fc = chg ? lv_color_hex(0x22C55E)
                              : (pct <= 20 ? lv_color_hex(0xEF4444)
                              : (pct <= 50 ? lv_color_hex(0xF59E0B) : lv_color_hex(0x22C55E)));
                lv_obj_set_style_bg_color(fill, fc, 0);
                if (chg) {
                    if (!anim_on || abs(fw - last_base_w) >= 2) {
                        lv_anim_delete(fill, nullptr);
                        int start_w = std::min(fw, std::max(2, max_fill_w - 4));
                        lv_anim_t a;
                        lv_anim_init(&a);
                        lv_anim_set_var(&a, fill);
                        lv_anim_set_values(&a, start_w, max_fill_w);
                        lv_anim_set_duration(&a, 1100);
                        lv_anim_set_playback_duration(&a, 300);
                        lv_anim_set_repeat_count(&a, LV_ANIM_REPEAT_INFINITE);
                        lv_anim_set_exec_cb(&a, [](void* var, int32_t v) {
                            lv_obj_set_width(static_cast<lv_obj_t*>(var), v);
                        });
                        lv_anim_start(&a);
                        anim_on = true;
                        last_base_w = fw;
                    }
                } else {
                    if (anim_on) {
                        lv_anim_delete(fill, nullptr);
                        anim_on = false;
                    }
                    lv_obj_set_width(fill, fw);
                    last_base_w = fw;
                }
            }
        }
        void Clear() {
            if (fill && lv_obj_is_valid(fill)) lv_anim_delete(fill, nullptr);
            shell = fill = nub = bolt = nullptr;
            anim_on = false;
            last_base_w = -1;
        }
    };

    const lv_font_t* GetTextFont() const {
        return &font_vn_16;
    }

    // Living Expressive Robot Face inside Braun Left Stage (168x132)
    lv_obj_t* face_box_           = nullptr;
    lv_obj_t* face_eye_l_         = nullptr;
    lv_obj_t* face_eye_r_         = nullptr;
    lv_obj_t* face_glint_l_       = nullptr;
    lv_obj_t* face_glint_r_       = nullptr;
    lv_obj_t* face_top_lid_l_     = nullptr;
    lv_obj_t* face_top_lid_r_     = nullptr;
    lv_obj_t* face_bot_lid_l_     = nullptr;
    lv_obj_t* face_bot_lid_r_     = nullptr;
    lv_obj_t* face_blush_l_       = nullptr;
    lv_obj_t* face_blush_r_       = nullptr;
    lv_obj_t* face_mouth_bars_[5] = {nullptr, nullptr, nullptr, nullptr, nullptr};
    lv_timer_t* face_timer_       = nullptr;
    int face_eye_h_               = 58;
    int face_gaze_step_           = 0;
    bool face_speaking_           = false;
    bool face_listening_          = false;
    bool face_happy_              = false;

    // Braun / TE HUD Chrome Elements
    lv_obj_t* hud_left_hdr_     = nullptr;
    lv_obj_t* hud_status_dot_   = nullptr;
    lv_obj_t* hud_status_lbl_   = nullptr;
    lv_obj_t* hud_right_strip_  = nullptr;
    lv_obj_t* hud_hh_lbl_       = nullptr;
    lv_obj_t* hud_mm_lbl_       = nullptr;
    lv_obj_t* hud_date_lbl_     = nullptr;
    lv_obj_t* hud_led_bar_      = nullptr;
    lv_obj_t* hud_state_code_   = nullptr;
    WifiBarsWidget hud_wifi_bars_;
    BatteryGaugeWidget hud_bat_gauge_;
    lv_obj_t* hud_bat_pct_      = nullptr;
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

    // Shared Watch Face Hardware Widgets
    WifiBarsWidget wf_wifi_bars_;
    BatteryGaugeWidget wf_bat_gauge_;

    // Analog (Pilot Chronograph)
    lv_point_precise_t an_tick_pts_[12][2] = {};
    lv_obj_t* an_hr_line_       = nullptr;
    lv_obj_t* an_min_line_      = nullptr;
    lv_obj_t* an_sec_line_      = nullptr;
    lv_point_precise_t an_hr_pts_[2]  = {};
    lv_point_precise_t an_min_pts_[2] = {};
    lv_point_precise_t an_sec_pts_[2] = {};
    lv_obj_t* an_day_lbl_       = nullptr;
    lv_obj_t* an_date_lbl_      = nullptr;
    lv_obj_t* an_bat_lbl_       = nullptr;
    lv_obj_t* an_sec_lbl_       = nullptr;

    // Digital (Braun Split-Flap) / Desk (VFD) / Minimal (Swiss Railway)
    lv_obj_t* dg_hh_lbl_        = nullptr;
    lv_obj_t* dg_mm_lbl_        = nullptr;
    lv_obj_t* dg_sec_lbl_       = nullptr;
    lv_obj_t* dg_date_lbl_      = nullptr;
    lv_obj_t* dg_meta_lbl_      = nullptr;
    lv_obj_t* dg_sec_bar_       = nullptr;
    lv_obj_t* dg_colon_top_     = nullptr;
    lv_obj_t* dg_colon_bot_     = nullptr;
    lv_obj_t* vfd_d_[4]         = {nullptr, nullptr, nullptr, nullptr};
    lv_obj_t* vfd_vu_[12]       = {};
    lv_obj_t* min_sec_dot_      = nullptr;

    // Radar (Tactical Phosphor Sonar)
    lv_obj_t* rd_sweeps_[5]     = {};
    lv_point_precise_t rd_sweep_pts_[5][2] = {};
    lv_obj_t* rd_blip1_         = nullptr;
    lv_obj_t* rd_blip2_         = nullptr;
    int rd_blip_opa_[2]         = {80, 80};
    lv_obj_t* rd_hdg_lbl_       = nullptr;
    lv_obj_t* rd_time_lbl_      = nullptr;
    lv_obj_t* rd_sec_lbl_       = nullptr;
    lv_obj_t* rd_bat_lbl_       = nullptr;
    lv_obj_t* rd_date_lbl_      = nullptr;
    int rd_angle_               = 0;

    // Astro (Orbital Mission Control)
    lv_obj_t* as_sat_           = nullptr;
    lv_obj_t* as_trail_[3]      = {nullptr, nullptr, nullptr};
    lv_obj_t* as_moon_          = nullptr;
    lv_point_precise_t as_ring_pts_[2] = {};
    lv_obj_t* as_time_lbl_      = nullptr;
    lv_obj_t* as_sec_lbl_       = nullptr;
    lv_obj_t* as_date_lbl_      = nullptr;
    lv_obj_t* as_bat_lbl_       = nullptr;
    int as_angle_               = 0;
    int as_moon_angle_          = 120;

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
        lv_obj_t* elems[] = { hud_left_hdr_, hud_right_strip_ };
        for (auto* el : elems) {
            if (el && lv_obj_is_valid(el)) {
                lv_obj_set_flag(el, LV_OBJ_FLAG_HIDDEN, hidden);
            }
        }
    }

    void ApplyStateAccent(lv_color_t col, const char* code) {
        if (hud_status_dot_ && lv_obj_is_valid(hud_status_dot_)) {
            lv_obj_set_style_bg_color(hud_status_dot_, col, 0);
        }
        if (hud_led_bar_ && lv_obj_is_valid(hud_led_bar_)) {
            lv_obj_set_style_bg_color(hud_led_bar_, col, 0);
        }
        if (hud_state_code_ && lv_obj_is_valid(hud_state_code_) && code) {
            lv_label_set_text(hud_state_code_, code);
            lv_obj_set_style_text_color(hud_state_code_, col, 0);
        }
    }

    void SetupCyberHud() {
        DisplayLockGuard lock(this);
        lv_obj_t* scr = lv_screen_active();
        lv_obj_set_style_bg_color(scr, lv_color_hex(0x121316), 0);
        lv_obj_set_style_bg_opa(scr, LV_OPA_COVER, 0);

        // Hide default status bar so Braun HUD + MusicVisualizer own full 284x240
        if (status_bar_) {
            lv_obj_set_flag(status_bar_, LV_OBJ_FLAG_HIDDEN, true);
        }
        if (container_) {
            lv_obj_set_style_bg_color(container_, lv_color_hex(0x121316), 0);
            lv_obj_set_style_bg_opa(container_, LV_OPA_COVER, 0);
            lv_obj_set_style_pad_all(container_, 0, 0);
            lv_obj_set_style_border_width(container_, 0, 0);
        }

        // Left Stage Card (x=8..196, w=188, y=8..232, h=224, radius=14, bg=#1C1E24)
        if (content_) {
            lv_obj_set_flag(content_, LV_OBJ_FLAG_FLOATING, true);
            lv_obj_set_pos(content_, 8, 8);
            lv_obj_set_size(content_, 188, 224);
            lv_obj_set_style_radius(content_, 14, 0);
            lv_obj_set_style_bg_color(content_, lv_color_hex(0x1C1E24), 0);
            lv_obj_set_style_bg_opa(content_, LV_OPA_COVER, 0);
            lv_obj_set_style_border_width(content_, 1, 0);
            lv_obj_set_style_border_color(content_, lv_color_hex(0x262A34), 0);
            lv_obj_set_style_pad_top(content_, 36, 0);
            lv_obj_set_style_pad_bottom(content_, 10, 0);
            lv_obj_set_style_pad_left(content_, 8, 0);
            lv_obj_set_style_pad_right(content_, 8, 0);
            lv_obj_set_flex_flow(content_, LV_FLEX_FLOW_COLUMN);
            lv_obj_set_flex_align(content_, LV_FLEX_ALIGN_CENTER, LV_FLEX_ALIGN_CENTER, LV_FLEX_ALIGN_SPACE_EVENLY);
        }
        if (emoji_box_) {
            lv_obj_set_flag(emoji_box_, LV_OBJ_FLAG_HIDDEN, true);  // Replaced by living animated Robot Face
        }

        // Living Expressive Robot Face inside Left Stage (168x132, dynamic eyelids + moving pupils + blush + 5-bar mouth)
        if (content_) {
            face_box_ = lv_obj_create(content_);
            lv_obj_remove_style_all(face_box_);
            lv_obj_set_size(face_box_, 168, 126);
            lv_obj_set_style_bg_opa(face_box_, LV_OPA_TRANSP, 0);
            lv_obj_set_flag(face_box_, LV_OBJ_FLAG_CLICKABLE, false);
            lv_obj_set_flag(face_box_, LV_OBJ_FLAG_SCROLLABLE, false);
            lv_obj_move_to_index(face_box_, 0);  // Always sit above chat_message_label_

            auto make_eye = [&](int x, lv_obj_t** glint_out, lv_obj_t** top_lid_out, lv_obj_t** bot_lid_out) {
                lv_obj_t* eye = lv_obj_create(face_box_);
                lv_obj_remove_style_all(eye);
                lv_obj_set_size(eye, 50, 58);
                lv_obj_set_pos(eye, x, 14);
                lv_obj_set_style_radius(eye, 18, 0);
                lv_obj_set_style_bg_color(eye, lv_color_hex(0xF3F2EE), 0);
                lv_obj_set_style_bg_opa(eye, LV_OPA_COVER, 0);
                lv_obj_set_style_clip_corner(eye, true, 0);

                // Moving pupil + twin specular catchlights
                lv_obj_t* pupil = lv_obj_create(eye);
                lv_obj_remove_style_all(pupil);
                lv_obj_set_size(pupil, 22, 26);
                lv_obj_set_pos(pupil, 14, 16);
                lv_obj_set_style_radius(pupil, 10, 0);
                lv_obj_set_style_bg_color(pupil, lv_color_hex(0x161820), 0);
                lv_obj_set_style_bg_opa(pupil, LV_OPA_COVER, 0);

                lv_obj_t* c1 = lv_obj_create(pupil);
                lv_obj_remove_style_all(c1);
                lv_obj_set_size(c1, 8, 8);
                lv_obj_set_pos(c1, 4, 4);
                lv_obj_set_style_radius(c1, LV_RADIUS_CIRCLE, 0);
                lv_obj_set_style_bg_color(c1, lv_color_hex(0xFFFFFF), 0);
                lv_obj_set_style_bg_opa(c1, LV_OPA_COVER, 0);

                lv_obj_t* c2 = lv_obj_create(pupil);
                lv_obj_remove_style_all(c2);
                lv_obj_set_size(c2, 4, 4);
                lv_obj_set_pos(c2, 14, 15);
                lv_obj_set_style_radius(c2, LV_RADIUS_CIRCLE, 0);
                lv_obj_set_style_bg_color(c2, lv_color_hex(0xFFFFFF), 0);
                lv_obj_set_style_bg_opa(c2, LV_OPA_70, 0);
                *glint_out = pupil;

                // Upper eyelid mask (slides down for blink / sleepy / sad / angry)
                lv_obj_t* tlid = lv_obj_create(eye);
                lv_obj_remove_style_all(tlid);
                lv_obj_set_size(tlid, 54, 0);
                lv_obj_set_pos(tlid, -2, 0);
                lv_obj_set_style_bg_color(tlid, lv_color_hex(0x1C1E24), 0);
                lv_obj_set_style_bg_opa(tlid, LV_OPA_COVER, 0);
                *top_lid_out = tlid;

                // Lower curved eyelid mask (slides up for happy smiling ^ ^ eyes!)
                lv_obj_t* blid = lv_obj_create(eye);
                lv_obj_remove_style_all(blid);
                lv_obj_set_size(blid, 54, 34);
                lv_obj_set_pos(blid, -2, 58);
                lv_obj_set_style_radius(blid, 24, 0);
                lv_obj_set_style_bg_color(blid, lv_color_hex(0x1C1E24), 0);
                lv_obj_set_style_bg_opa(blid, LV_OPA_COVER, 0);
                *bot_lid_out = blid;
                return eye;
            };
            face_eye_l_ = make_eye(18, &face_glint_l_, &face_top_lid_l_, &face_bot_lid_l_);
            face_eye_r_ = make_eye(100, &face_glint_r_, &face_top_lid_r_, &face_bot_lid_r_);

            // Soft rosy cheek blush pills (shown when happy / charging)
            auto make_blush = [&](int x) {
                lv_obj_t* b = lv_obj_create(face_box_);
                lv_obj_remove_style_all(b);
                lv_obj_set_size(b, 18, 8);
                lv_obj_set_pos(b, x, 78);
                lv_obj_set_style_radius(b, 4, 0);
                lv_obj_set_style_bg_color(b, lv_color_hex(0xFB7185), 0);
                lv_obj_set_style_bg_opa(b, LV_OPA_60, 0);
                lv_obj_set_flag(b, LV_OBJ_FLAG_HIDDEN, true);
                return b;
            };
            face_blush_l_ = make_blush(12);
            face_blush_r_ = make_blush(138);

            // 5-Bar Expressive Voice Equalizer Mouth (centered at x=54..114, y=98)
            static const int kIdleH[5] = {5, 8, 10, 8, 5};
            for (int i = 0; i < 5; ++i) {
                lv_obj_t* mb = lv_obj_create(face_box_);
                lv_obj_remove_style_all(mb);
                lv_obj_set_size(mb, 8, kIdleH[i]);
                lv_obj_set_pos(mb, 54 + i * 13, 102 - kIdleH[i] / 2);
                lv_obj_set_style_radius(mb, 4, 0);
                lv_obj_set_style_bg_color(mb, lv_color_hex(0xFF4D00), 0);
                lv_obj_set_style_bg_opa(mb, LV_OPA_90, 0);
                face_mouth_bars_[i] = mb;
            }

            // 220ms organic micro-behavior tick (blinks, double-blinks, clock-glance, voice wave)
            face_timer_ = lv_timer_create([](lv_timer_t* t) {
                auto* self = static_cast<CyberDeskDisplay*>(lv_timer_get_user_data(t));
                self->UpdateRobotFaceTick();
            }, 220, this);
        }

        if (chat_message_label_) {
            lv_obj_set_width(chat_message_label_, 172);
            lv_obj_set_style_max_height(chat_message_label_, 68, 0);
            lv_label_set_long_mode(chat_message_label_, LV_LABEL_LONG_DOT);
            lv_obj_set_style_text_font(chat_message_label_, GetTextFont(), 0);
            lv_obj_set_style_text_align(chat_message_label_, LV_TEXT_ALIGN_CENTER, 0);
            lv_obj_set_style_text_color(chat_message_label_, lv_color_hex(0xF3F2EE), 0);
            lv_obj_set_style_bg_color(chat_message_label_, lv_color_hex(0x14161B), 0);
            lv_obj_set_style_bg_opa(chat_message_label_, LV_OPA_COVER, 0);
            lv_obj_set_style_radius(chat_message_label_, 8, 0);
            lv_obj_set_style_pad_hor(chat_message_label_, 8, 0);
            lv_obj_set_style_pad_ver(chat_message_label_, 5, 0);
            lv_obj_set_style_border_width(chat_message_label_, 1, 0);
            lv_obj_set_style_border_color(chat_message_label_, lv_color_hex(0x2A2F3A), 0);
            lv_obj_set_flag(chat_message_label_, LV_OBJ_FLAG_HIDDEN, true);  // ZERO empty dark box at idle
        }

        // Top Header inside Left Stage (overlay at x=8, y=8, w=188, h=34)
        hud_left_hdr_ = lv_obj_create(scr);
        lv_obj_remove_style_all(hud_left_hdr_);
        lv_obj_set_pos(hud_left_hdr_, 8, 8);
        lv_obj_set_size(hud_left_hdr_, 188, 34);
        lv_obj_set_style_bg_opa(hud_left_hdr_, LV_OPA_TRANSP, 0);
        lv_obj_set_flag(hud_left_hdr_, LV_OBJ_FLAG_CLICKABLE, false);
        lv_obj_set_flag(hud_left_hdr_, LV_OBJ_FLAG_SCROLLABLE, false);

        hud_status_dot_ = lv_obj_create(hud_left_hdr_);
        lv_obj_remove_style_all(hud_status_dot_);
        lv_obj_set_size(hud_status_dot_, 8, 8);
        lv_obj_set_pos(hud_status_dot_, 12, 13);
        lv_obj_set_style_radius(hud_status_dot_, LV_RADIUS_CIRCLE, 0);
        lv_obj_set_style_bg_color(hud_status_dot_, lv_color_hex(0xFF4D00), 0);
        lv_obj_set_style_bg_opa(hud_status_dot_, LV_OPA_COVER, 0);

        hud_status_lbl_ = lv_label_create(hud_left_hdr_);
        lv_label_set_text(hud_status_lbl_, "Sẵn sàng");
        lv_obj_set_pos(hud_status_lbl_, 26, 6);
        lv_obj_set_width(hud_status_lbl_, 154);
        lv_label_set_long_mode(hud_status_lbl_, LV_LABEL_LONG_SCROLL_CIRCULAR);
        lv_obj_set_style_text_color(hud_status_lbl_, lv_color_hex(0xF3F2EE), 0);
        lv_obj_set_style_text_font(hud_status_lbl_, GetTextFont(), 0);

        // Right Instrument Strip (x=204..276, w=72, y=8..232, h=224, radius=14, bg=#181A20)
        hud_right_strip_ = lv_obj_create(scr);
        lv_obj_remove_style_all(hud_right_strip_);
        lv_obj_set_pos(hud_right_strip_, 204, 8);
        lv_obj_set_size(hud_right_strip_, 72, 224);
        lv_obj_set_style_radius(hud_right_strip_, 14, 0);
        lv_obj_set_style_bg_color(hud_right_strip_, lv_color_hex(0x181A20), 0);
        lv_obj_set_style_bg_opa(hud_right_strip_, LV_OPA_COVER, 0);
        lv_obj_set_style_border_width(hud_right_strip_, 1, 0);
        lv_obj_set_style_border_color(hud_right_strip_, lv_color_hex(0x262A34), 0);
        lv_obj_set_flag(hud_right_strip_, LV_OBJ_FLAG_CLICKABLE, false);
        lv_obj_set_flag(hud_right_strip_, LV_OBJ_FLAG_SCROLLABLE, false);

        // Stacked HH over MM (montserrat_28: Paper White HH, Signal Orange MM)
        hud_hh_lbl_ = lv_label_create(hud_right_strip_);
        lv_label_set_text(hud_hh_lbl_, "--");
        lv_obj_set_pos(hud_hh_lbl_, 0, 8);
        lv_obj_set_width(hud_hh_lbl_, 70);
        lv_obj_set_style_text_align(hud_hh_lbl_, LV_TEXT_ALIGN_CENTER, 0);
        lv_obj_set_style_text_color(hud_hh_lbl_, lv_color_hex(0xF3F2EE), 0);
        lv_obj_set_style_text_font(hud_hh_lbl_, &lv_font_montserrat_28, 0);

        hud_mm_lbl_ = lv_label_create(hud_right_strip_);
        lv_label_set_text(hud_mm_lbl_, "--");
        lv_obj_set_pos(hud_mm_lbl_, 0, 42);
        lv_obj_set_width(hud_mm_lbl_, 70);
        lv_obj_set_style_text_align(hud_mm_lbl_, LV_TEXT_ALIGN_CENTER, 0);
        lv_obj_set_style_text_color(hud_mm_lbl_, lv_color_hex(0xFF4D00), 0);
        lv_obj_set_style_text_font(hud_mm_lbl_, &lv_font_montserrat_28, 0);

        hud_date_lbl_ = lv_label_create(hud_right_strip_);
        lv_label_set_text(hud_date_lbl_, "-- --/--");
        lv_obj_set_pos(hud_date_lbl_, 0, 74);
        lv_obj_set_width(hud_date_lbl_, 70);
        lv_obj_set_style_text_align(hud_date_lbl_, LV_TEXT_ALIGN_CENTER, 0);
        lv_obj_set_style_text_color(hud_date_lbl_, lv_color_hex(0x8E95A3), 0);
        lv_obj_set_style_text_font(hud_date_lbl_, &lv_font_montserrat_14, 0);

        // Subtle horizontal dividers
        auto make_div = [&](int y) {
            lv_obj_t* d = lv_obj_create(hud_right_strip_);
            lv_obj_remove_style_all(d);
            lv_obj_set_size(d, 48, 1);
            lv_obj_set_pos(d, 11, y);
            lv_obj_set_style_bg_color(d, lv_color_hex(0x262A34), 0);
            lv_obj_set_style_bg_opa(d, LV_OPA_COVER, 0);
        };
        make_div(96);
        make_div(142);

        // Middle: Tactile Status LED Bar (44x6, breathing) + ASCII state code
        hud_led_bar_ = lv_obj_create(hud_right_strip_);
        lv_obj_remove_style_all(hud_led_bar_);
        lv_obj_set_size(hud_led_bar_, 44, 6);
        lv_obj_set_pos(hud_led_bar_, 13, 106);
        lv_obj_set_style_radius(hud_led_bar_, 3, 0);
        lv_obj_set_style_bg_color(hud_led_bar_, lv_color_hex(0xFF4D00), 0);
        lv_obj_set_style_bg_opa(hud_led_bar_, LV_OPA_COVER, 0);

        lv_anim_t pulse;
        lv_anim_init(&pulse);
        lv_anim_set_var(&pulse, hud_led_bar_);
        lv_anim_set_values(&pulse, LV_OPA_40, LV_OPA_COVER);
        lv_anim_set_duration(&pulse, 1200);
        lv_anim_set_reverse_duration(&pulse, 1200);
        lv_anim_set_repeat_count(&pulse, LV_ANIM_REPEAT_INFINITE);
        lv_anim_set_exec_cb(&pulse, [](void* obj, int32_t v) {
            lv_obj_set_style_bg_opa(static_cast<lv_obj_t*>(obj), static_cast<lv_opa_t>(v), 0);
        });
        lv_anim_start(&pulse);

        hud_state_code_ = lv_label_create(hud_right_strip_);
        lv_label_set_text(hud_state_code_, "IDLE");
        lv_obj_set_pos(hud_state_code_, 0, 118);
        lv_obj_set_width(hud_state_code_, 70);
        lv_obj_set_style_text_align(hud_state_code_, LV_TEXT_ALIGN_CENTER, 0);
        lv_obj_set_style_text_color(hud_state_code_, lv_color_hex(0xFF4D00), 0);
        lv_obj_set_style_text_font(hud_state_code_, &lv_font_montserrat_14, 0);

        // Bottom: Real 4-bar Vector Wi-Fi + Battery Gauge with Nub + %
        hud_wifi_bars_.Create(hud_right_strip_, 24, 152);
        hud_bat_gauge_.Create(hud_right_strip_, 16, 175, 36, 14);

        hud_bat_pct_ = lv_label_create(hud_right_strip_);
        lv_label_set_text(hud_bat_pct_, "85%");
        lv_obj_set_pos(hud_bat_pct_, 0, 196);
        lv_obj_set_width(hud_bat_pct_, 70);
        lv_obj_set_style_text_align(hud_bat_pct_, LV_TEXT_ALIGN_CENTER, 0);
        lv_obj_set_style_text_color(hud_bat_pct_, lv_color_hex(0xF3F2EE), 0);
        lv_obj_set_style_text_font(hud_bat_pct_, &lv_font_montserrat_14, 0);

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
        if (ti.tm_year >= 120) {
            char b[32];
            if (hud_hh_lbl_ && lv_obj_is_valid(hud_hh_lbl_)) {
                snprintf(b, sizeof(b), "%02d", ti.tm_hour);
                lv_label_set_text(hud_hh_lbl_, b);
            }
            if (hud_mm_lbl_ && lv_obj_is_valid(hud_mm_lbl_)) {
                snprintf(b, sizeof(b), "%02d", ti.tm_min);
                lv_label_set_text(hud_mm_lbl_, b);
            }
            if (hud_date_lbl_ && lv_obj_is_valid(hud_date_lbl_)) {
                snprintf(b, sizeof(b), "%s %02d/%02d", VnWeekday(ti.tm_wday), ti.tm_mday, ti.tm_mon + 1);
                lv_label_set_text(hud_date_lbl_, b);
            }
        }
        int bars = GetWifiBars();
        hud_wifi_bars_.Update(bars, bars >= 3 ? lv_color_hex(0x22C55E) : lv_color_hex(0xF3F2EE));

        int pct = bat_pct_.load();
        bool chg = bat_chg_.load();
        hud_bat_gauge_.Update(pct, chg);
        if (hud_bat_pct_ && lv_obj_is_valid(hud_bat_pct_)) {
            char pb[12];
            snprintf(pb, sizeof(pb), "%s%d%%", chg ? "+" : "", pct);
            lv_label_set_text(hud_bat_pct_, pb);
            lv_color_t txt_col = chg ? lv_color_hex(0x22C55E)
                               : (pct <= 20 ? lv_color_hex(0xEF4444) : lv_color_hex(0xF3F2EE));
            lv_obj_set_style_text_color(hud_bat_pct_, txt_col, 0);
        }
    }

    // ─────────────────────────────────────────────────────────────────────────
    // Watch Face Builders (284x240 Widescreen Showcase)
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
        wf_wifi_bars_.Clear();
        wf_bat_gauge_.Clear();
        an_hr_line_ = an_min_line_ = an_sec_line_ = nullptr;
        an_day_lbl_ = an_date_lbl_ = an_bat_lbl_ = an_sec_lbl_ = nullptr;
        dg_hh_lbl_ = dg_mm_lbl_ = dg_sec_lbl_ = dg_date_lbl_ = dg_meta_lbl_ = dg_sec_bar_ = nullptr;
        dg_colon_top_ = dg_colon_bot_ = min_sec_dot_ = nullptr;
        for (int i = 0; i < 4; ++i) vfd_d_[i] = nullptr;
        for (int i = 0; i < 12; ++i) vfd_vu_[i] = nullptr;
        for (int i = 0; i < 5; ++i) rd_sweeps_[i] = nullptr;
        rd_blip1_ = rd_blip2_ = rd_hdg_lbl_ = rd_time_lbl_ = rd_sec_lbl_ = rd_bat_lbl_ = rd_date_lbl_ = nullptr;
        as_sat_ = as_moon_ = as_time_lbl_ = as_sec_lbl_ = as_date_lbl_ = as_bat_lbl_ = nullptr;
        for (int i = 0; i < 3; ++i) as_trail_[i] = nullptr;
    }

    void BuildAnalogCockpit(lv_obj_t* root) {
        lv_obj_set_style_bg_color(root, lv_color_hex(0x121316), 0);
        // Pilot Chronograph Dial: r=94 centered at (104, 120)
        const int cx = 104, cy = 120, r = 94;

        // Outer metallic bezel
        lv_obj_t* outer = lv_obj_create(root);
        lv_obj_remove_style_all(outer);
        lv_obj_set_size(outer, r * 2, r * 2);
        lv_obj_set_pos(outer, cx - r, cy - r);
        lv_obj_set_style_radius(outer, LV_RADIUS_CIRCLE, 0);
        lv_obj_set_style_bg_color(outer, lv_color_hex(0x181A20), 0);
        lv_obj_set_style_bg_opa(outer, LV_OPA_COVER, 0);
        lv_obj_set_style_border_width(outer, 2, 0);
        lv_obj_set_style_border_color(outer, lv_color_hex(0x474E5D), 0);

        // Inner chapter ring
        const int ir = r - 5;
        lv_obj_t* inner = lv_obj_create(root);
        lv_obj_remove_style_all(inner);
        lv_obj_set_size(inner, ir * 2, ir * 2);
        lv_obj_set_pos(inner, cx - ir, cy - ir);
        lv_obj_set_style_radius(inner, LV_RADIUS_CIRCLE, 0);
        lv_obj_set_style_bg_color(inner, lv_color_hex(0x14161B), 0);
        lv_obj_set_style_bg_opa(inner, LV_OPA_COVER, 0);
        lv_obj_set_style_border_width(inner, 1, 0);
        lv_obj_set_style_border_color(inner, lv_color_hex(0x282D38), 0);

        // 60 Ticks: 12 radial hour ticks + 48 minute dots
        for (int i = 0; i < 60; ++i) {
            float rad = (i * 6.0f - 90.0f) * 3.1415926f / 180.0f;
            if (i % 5 == 0) {
                int h_idx = i / 5;
                bool cardinal = (h_idx % 3 == 0);
                float r_out = static_cast<float>(r - 8);
                float r_in  = static_cast<float>(cardinal ? (r - 18) : (r - 15));
                an_tick_pts_[h_idx][0] = {P(cx + cosf(rad) * r_in),  P(cy + sinf(rad) * r_in)};
                an_tick_pts_[h_idx][1] = {P(cx + cosf(rad) * r_out), P(cy + sinf(rad) * r_out)};
                lv_obj_t* tk = lv_line_create(root);
                lv_line_set_points(tk, an_tick_pts_[h_idx], 2);
                lv_obj_set_style_line_width(tk, cardinal ? 3 : 2, 0);
                lv_obj_set_style_line_color(tk, cardinal ? lv_color_hex(0xF3F2EE) : lv_color_hex(0x8E95A3), 0);
                lv_obj_set_style_line_rounded(tk, true, 0);
            } else {
                int px = static_cast<int>(lroundf(cx + cosf(rad) * (r - 11))) - 1;
                int py = static_cast<int>(lroundf(cy + sinf(rad) * (r - 11))) - 1;
                lv_obj_t* dot = lv_obj_create(root);
                lv_obj_remove_style_all(dot);
                lv_obj_set_size(dot, 2, 2);
                lv_obj_set_pos(dot, px, py);
                lv_obj_set_style_bg_color(dot, lv_color_hex(0x474E5D), 0);
                lv_obj_set_style_bg_opa(dot, LV_OPA_COVER, 0);
            }
        }

        // 12 / 3 / 6 / 9 Numerals
        auto make_num = [&](const char* txt, int x, int y) {
            lv_obj_t* l = lv_label_create(root);
            lv_label_set_text(l, txt);
            lv_obj_set_style_text_font(l, &lv_font_montserrat_14, 0);
            lv_obj_set_style_text_color(l, lv_color_hex(0xF3F2EE), 0);
            lv_obj_set_pos(l, x, y);
        };
        make_num("12", cx - 8, cy - 72);
        make_num("3",  cx + 62, cy - 8);
        make_num("6",  cx - 4,  cy + 58);
        make_num("9",  cx - 70, cy - 8);

        // Hands (Hour, Minute, Signal Orange Second with counterweight)
        an_hr_line_ = lv_line_create(root);
        lv_obj_set_style_line_width(an_hr_line_, 5, 0);
        lv_obj_set_style_line_color(an_hr_line_, lv_color_hex(0xF3F2EE), 0);
        lv_obj_set_style_line_rounded(an_hr_line_, true, 0);

        an_min_line_ = lv_line_create(root);
        lv_obj_set_style_line_width(an_min_line_, 3, 0);
        lv_obj_set_style_line_color(an_min_line_, lv_color_hex(0xCBD5E1), 0);
        lv_obj_set_style_line_rounded(an_min_line_, true, 0);

        an_sec_line_ = lv_line_create(root);
        lv_obj_set_style_line_width(an_sec_line_, 2, 0);
        lv_obj_set_style_line_color(an_sec_line_, lv_color_hex(0xFF4D00), 0);
        lv_obj_set_style_line_rounded(an_sec_line_, true, 0);

        lv_obj_t* hub = lv_obj_create(root);
        lv_obj_remove_style_all(hub);
        lv_obj_set_size(hub, 10, 10);
        lv_obj_set_pos(hub, cx - 5, cy - 5);
        lv_obj_set_style_radius(hub, LV_RADIUS_CIRCLE, 0);
        lv_obj_set_style_bg_color(hub, lv_color_hex(0xFF4D00), 0);
        lv_obj_set_style_bg_opa(hub, LV_OPA_COVER, 0);

        lv_obj_t* pin = lv_obj_create(hub);
        lv_obj_remove_style_all(pin);
        lv_obj_set_size(pin, 4, 4);
        lv_obj_center(pin);
        lv_obj_set_style_radius(pin, LV_RADIUS_CIRCLE, 0);
        lv_obj_set_style_bg_color(pin, lv_color_hex(0x121316), 0);
        lv_obj_set_style_bg_opa(pin, LV_OPA_COVER, 0);

        // Right Telemetry Stack (x=206..278, w=72, y=26..214, h=188)
        lv_obj_t* card = lv_obj_create(root);
        lv_obj_remove_style_all(card);
        lv_obj_set_size(card, 72, 188);
        lv_obj_set_pos(card, 206, 26);
        lv_obj_set_style_radius(card, 12, 0);
        lv_obj_set_style_bg_color(card, lv_color_hex(0x181A20), 0);
        lv_obj_set_style_bg_opa(card, LV_OPA_COVER, 0);
        lv_obj_set_style_border_width(card, 1, 0);
        lv_obj_set_style_border_color(card, lv_color_hex(0x262A34), 0);

        // Boxed date badge (T4 / 09/12)
        lv_obj_t* dbox = lv_obj_create(card);
        lv_obj_remove_style_all(dbox);
        lv_obj_set_size(dbox, 58, 48);
        lv_obj_set_pos(dbox, 6, 10);
        lv_obj_set_style_radius(dbox, 8, 0);
        lv_obj_set_style_bg_color(dbox, lv_color_hex(0x121316), 0);
        lv_obj_set_style_bg_opa(dbox, LV_OPA_COVER, 0);
        lv_obj_set_style_border_width(dbox, 1, 0);
        lv_obj_set_style_border_color(dbox, lv_color_hex(0x2A2F3A), 0);

        an_day_lbl_ = lv_label_create(dbox);
        lv_obj_set_pos(an_day_lbl_, 0, 4);
        lv_obj_set_width(an_day_lbl_, 56);
        lv_obj_set_style_text_align(an_day_lbl_, LV_TEXT_ALIGN_CENTER, 0);
        lv_obj_set_style_text_color(an_day_lbl_, lv_color_hex(0xFF4D00), 0);
        lv_obj_set_style_text_font(an_day_lbl_, &lv_font_montserrat_20, 0);

        an_date_lbl_ = lv_label_create(dbox);
        lv_obj_set_pos(an_date_lbl_, 0, 27);
        lv_obj_set_width(an_date_lbl_, 56);
        lv_obj_set_style_text_align(an_date_lbl_, LV_TEXT_ALIGN_CENTER, 0);
        lv_obj_set_style_text_color(an_date_lbl_, lv_color_hex(0xF3F2EE), 0);
        lv_obj_set_style_text_font(an_date_lbl_, &lv_font_montserrat_14, 0);

        an_sec_lbl_ = lv_label_create(card);
        lv_obj_set_pos(an_sec_lbl_, 0, 68);
        lv_obj_set_width(an_sec_lbl_, 70);
        lv_obj_set_style_text_align(an_sec_lbl_, LV_TEXT_ALIGN_CENTER, 0);
        lv_obj_set_style_text_color(an_sec_lbl_, lv_color_hex(0x8E95A3), 0);
        lv_obj_set_style_text_font(an_sec_lbl_, &lv_font_montserrat_20, 0);

        wf_wifi_bars_.Create(card, 24, 106);
        wf_bat_gauge_.Create(card, 16, 132, 36, 14);

        an_bat_lbl_ = lv_label_create(card);
        lv_obj_set_pos(an_bat_lbl_, 0, 154);
        lv_obj_set_width(an_bat_lbl_, 70);
        lv_obj_set_style_text_align(an_bat_lbl_, LV_TEXT_ALIGN_CENTER, 0);
        lv_obj_set_style_text_color(an_bat_lbl_, lv_color_hex(0xF3F2EE), 0);
        lv_obj_set_style_text_font(an_bat_lbl_, &lv_font_montserrat_14, 0);
    }

    void BuildDigitalCyber(lv_obj_t* root) {
        // Braun Split-Flap
        lv_obj_set_style_bg_color(root, lv_color_hex(0x121316), 0);

        // Top telemetry bar
        lv_obj_t* tag = lv_label_create(root);
        lv_label_set_text(tag, "BRAUN // 03");
        lv_obj_set_pos(tag, 14, 15);
        lv_obj_set_style_text_color(tag, lv_color_hex(0x8E95A3), 0);
        lv_obj_set_style_text_font(tag, &lv_font_montserrat_14, 0);

        wf_wifi_bars_.Create(root, 156, 16);
        wf_bat_gauge_.Create(root, 186, 15, 36, 14);

        dg_meta_lbl_ = lv_label_create(root);
        lv_obj_set_pos(dg_meta_lbl_, 226, 15);
        lv_obj_set_width(dg_meta_lbl_, 44);
        lv_obj_set_style_text_align(dg_meta_lbl_, LV_TEXT_ALIGN_RIGHT, 0);
        lv_obj_set_style_text_color(dg_meta_lbl_, lv_color_hex(0xF3F2EE), 0);
        lv_obj_set_style_text_font(dg_meta_lbl_, &lv_font_montserrat_14, 0);

        // Left & Right Split-Flap Cards
        auto make_flap = [&](int x) {
            lv_obj_t* f = lv_obj_create(root);
            lv_obj_remove_style_all(f);
            lv_obj_set_size(f, 96, 78);
            lv_obj_set_pos(f, x, 54);
            lv_obj_set_style_radius(f, 10, 0);
            lv_obj_set_style_bg_color(f, lv_color_hex(0x1C1E24), 0);
            lv_obj_set_style_bg_opa(f, LV_OPA_COVER, 0);
            lv_obj_set_style_border_width(f, 1, 0);
            lv_obj_set_style_border_color(f, lv_color_hex(0x2A2F3A), 0);

            lv_obj_t* split = lv_obj_create(f);
            lv_obj_remove_style_all(split);
            lv_obj_set_size(split, 94, 1);
            lv_obj_set_pos(split, 0, 38);
            lv_obj_set_style_bg_color(split, lv_color_hex(0x121316), 0);
            lv_obj_set_style_bg_opa(split, LV_OPA_80, 0);
            return f;
        };

        lv_obj_t* flap_h = make_flap(14);
        dg_hh_lbl_ = lv_label_create(flap_h);
        lv_obj_set_style_text_color(dg_hh_lbl_, lv_color_hex(0xF3F2EE), 0);
        lv_obj_set_style_text_font(dg_hh_lbl_, &lv_font_montserrat_48, 0);
        lv_obj_center(dg_hh_lbl_);

        // Pulsing 2-dot Signal Orange Colon
        auto make_dot = [&](int y) {
            lv_obj_t* d = lv_obj_create(root);
            lv_obj_remove_style_all(d);
            lv_obj_set_size(d, 6, 6);
            lv_obj_set_pos(d, 116, y);
            lv_obj_set_style_radius(d, LV_RADIUS_CIRCLE, 0);
            lv_obj_set_style_bg_color(d, lv_color_hex(0xFF4D00), 0);
            lv_obj_set_style_bg_opa(d, LV_OPA_COVER, 0);
            return d;
        };
        dg_colon_top_ = make_dot(78);
        dg_colon_bot_ = make_dot(102);

        lv_obj_t* flap_m = make_flap(128);
        dg_mm_lbl_ = lv_label_create(flap_m);
        lv_obj_set_style_text_color(dg_mm_lbl_, lv_color_hex(0xF3F2EE), 0);
        lv_obj_set_style_text_font(dg_mm_lbl_, &lv_font_montserrat_48, 0);
        lv_obj_center(dg_mm_lbl_);

        // Baseline-aligned :SS badge pill
        lv_obj_t* sbox = lv_obj_create(root);
        lv_obj_remove_style_all(sbox);
        lv_obj_set_size(sbox, 40, 34);
        lv_obj_set_pos(sbox, 230, 98);
        lv_obj_set_style_radius(sbox, 8, 0);
        lv_obj_set_style_bg_color(sbox, lv_color_hex(0x1C1E24), 0);
        lv_obj_set_style_bg_opa(sbox, LV_OPA_COVER, 0);
        lv_obj_set_style_border_width(sbox, 1, 0);
        lv_obj_set_style_border_color(sbox, lv_color_hex(0xFF4D00), 0);

        dg_sec_lbl_ = lv_label_create(sbox);
        lv_obj_set_style_text_color(dg_sec_lbl_, lv_color_hex(0xFF4D00), 0);
        lv_obj_set_style_text_font(dg_sec_lbl_, &lv_font_montserrat_20, 0);
        lv_obj_center(dg_sec_lbl_);

        // Sleek 60s progress bar
        lv_obj_t* track = lv_obj_create(root);
        lv_obj_remove_style_all(track);
        lv_obj_set_size(track, 256, 5);
        lv_obj_set_pos(track, 14, 152);
        lv_obj_set_style_radius(track, 3, 0);
        lv_obj_set_style_bg_color(track, lv_color_hex(0x232730), 0);
        lv_obj_set_style_bg_opa(track, LV_OPA_COVER, 0);

        dg_sec_bar_ = lv_obj_create(track);
        lv_obj_remove_style_all(dg_sec_bar_);
        lv_obj_set_size(dg_sec_bar_, 12, 5);
        lv_obj_set_pos(dg_sec_bar_, 0, 0);
        lv_obj_set_style_radius(dg_sec_bar_, 3, 0);
        lv_obj_set_style_bg_color(dg_sec_bar_, lv_color_hex(0xFF4D00), 0);
        lv_obj_set_style_bg_opa(dg_sec_bar_, LV_OPA_COVER, 0);

        // Centered Vietnamese-safe date
        dg_date_lbl_ = lv_label_create(root);
        lv_obj_set_pos(dg_date_lbl_, 14, 178);
        lv_obj_set_width(dg_date_lbl_, 256);
        lv_obj_set_style_text_align(dg_date_lbl_, LV_TEXT_ALIGN_CENTER, 0);
        lv_obj_set_style_text_color(dg_date_lbl_, lv_color_hex(0xCBD5E1), 0);
        lv_obj_set_style_text_font(dg_date_lbl_, GetTextFont(), 0);
    }

    void BuildDeskVfd(lv_obj_t* root) {
        // True Retro VFD Tube Chamber (264x220 at 10,10)
        lv_obj_set_style_bg_color(root, lv_color_hex(0x090705), 0);
        lv_obj_t* frame = lv_obj_create(root);
        lv_obj_remove_style_all(frame);
        lv_obj_set_size(frame, 264, 220);
        lv_obj_set_pos(frame, 10, 10);
        lv_obj_set_style_radius(frame, 14, 0);
        lv_obj_set_style_bg_color(frame, lv_color_hex(0x140E07), 0);
        lv_obj_set_style_bg_opa(frame, LV_OPA_COVER, 0);
        lv_obj_set_style_border_width(frame, 2, 0);
        lv_obj_set_style_border_color(frame, lv_color_hex(0xB45309), 0);

        // Top row: 24H LED dot + VFD tag + compact Wi-Fi & Battery inside frame
        lv_obj_t* led24 = lv_obj_create(frame);
        lv_obj_remove_style_all(led24);
        lv_obj_set_size(led24, 6, 6);
        lv_obj_set_pos(led24, 12, 16);
        lv_obj_set_style_radius(led24, LV_RADIUS_CIRCLE, 0);
        lv_obj_set_style_bg_color(led24, lv_color_hex(0xF59E0B), 0);
        lv_obj_set_style_bg_opa(led24, LV_OPA_COVER, 0);

        lv_obj_t* hdr = lv_label_create(frame);
        lv_label_set_text(hdr, "VFD-03  24H");
        lv_obj_set_pos(hdr, 22, 11);
        lv_obj_set_style_text_color(hdr, lv_color_hex(0xD97706), 0);
        lv_obj_set_style_text_font(hdr, &lv_font_montserrat_14, 0);

        wf_wifi_bars_.Create(frame, 168, 12);

        dg_meta_lbl_ = lv_label_create(frame);
        lv_obj_set_pos(dg_meta_lbl_, 196, 11);
        lv_obj_set_width(dg_meta_lbl_, 54);
        lv_obj_set_style_text_align(dg_meta_lbl_, LV_TEXT_ALIGN_RIGHT, 0);
        lv_obj_set_style_text_color(dg_meta_lbl_, lv_color_hex(0xFBBF24), 0);
        lv_obj_set_style_text_font(dg_meta_lbl_, &lv_font_montserrat_14, 0);

        // 4 Distinct Glowing Digit Housings [H][H] : [M][M]
        static const int kDigitX[4] = {10, 58, 114, 162};
        for (int i = 0; i < 4; ++i) {
            lv_obj_t* tube = lv_obj_create(frame);
            lv_obj_remove_style_all(tube);
            lv_obj_set_size(tube, 44, 74);
            lv_obj_set_pos(tube, kDigitX[i], 46);
            lv_obj_set_style_radius(tube, 6, 0);
            lv_obj_set_style_bg_color(tube, lv_color_hex(0x1F1509), 0);
            lv_obj_set_style_bg_opa(tube, LV_OPA_COVER, 0);
            lv_obj_set_style_border_width(tube, 1, 0);
            lv_obj_set_style_border_color(tube, lv_color_hex(0x92400E), 0);

            vfd_d_[i] = lv_label_create(tube);
            lv_obj_set_style_text_font(vfd_d_[i], &lv_font_montserrat_48, 0);
            lv_obj_set_style_text_color(vfd_d_[i], i < 2 ? lv_color_hex(0xFDE68A) : lv_color_hex(0xFBBF24), 0);
            lv_obj_center(vfd_d_[i]);
        }

        // VFD Colon dots
        auto make_vdot = [&](int y) {
            lv_obj_t* d = lv_obj_create(frame);
            lv_obj_remove_style_all(d);
            lv_obj_set_size(d, 4, 4);
            lv_obj_set_pos(d, 106, y);
            lv_obj_set_style_radius(d, LV_RADIUS_CIRCLE, 0);
            lv_obj_set_style_bg_color(d, lv_color_hex(0xF59E0B), 0);
            lv_obj_set_style_bg_opa(d, LV_OPA_COVER, 0);
            return d;
        };
        dg_colon_top_ = make_vdot(70);
        dg_colon_bot_ = make_vdot(92);

        // Mini [SS] tube (x=212, w=40 -> 252 inside 264 chamber)
        lv_obj_t* stube = lv_obj_create(frame);
        lv_obj_remove_style_all(stube);
        lv_obj_set_size(stube, 40, 42);
        lv_obj_set_pos(stube, 212, 78);
        lv_obj_set_style_radius(stube, 6, 0);
        lv_obj_set_style_bg_color(stube, lv_color_hex(0x1F1509), 0);
        lv_obj_set_style_bg_opa(stube, LV_OPA_COVER, 0);
        lv_obj_set_style_border_width(stube, 1, 0);
        lv_obj_set_style_border_color(stube, lv_color_hex(0x78350F), 0);

        dg_sec_lbl_ = lv_label_create(stube);
        lv_obj_set_style_text_color(dg_sec_lbl_, lv_color_hex(0xFB923C), 0);
        lv_obj_set_style_text_font(dg_sec_lbl_, &lv_font_montserrat_20, 0);
        lv_obj_center(dg_sec_lbl_);

        // Bottom 12-segment VU Seconds Strip
        for (int i = 0; i < 12; ++i) {
            lv_obj_t* seg = lv_obj_create(frame);
            lv_obj_remove_style_all(seg);
            lv_obj_set_size(seg, 16, 8);
            lv_obj_set_pos(seg, 12 + i * 20, 138);
            lv_obj_set_style_radius(seg, 2, 0);
            lv_obj_set_style_bg_color(seg, lv_color_hex(0x2A1C0A), 0);
            lv_obj_set_style_bg_opa(seg, LV_OPA_COVER, 0);
            vfd_vu_[i] = seg;
        }

        // Vietnamese-safe Date inside chamber
        dg_date_lbl_ = lv_label_create(frame);
        lv_obj_set_pos(dg_date_lbl_, 10, 166);
        lv_obj_set_width(dg_date_lbl_, 240);
        lv_obj_set_style_text_align(dg_date_lbl_, LV_TEXT_ALIGN_CENTER, 0);
        lv_obj_set_style_text_color(dg_date_lbl_, lv_color_hex(0xFCD34D), 0);
        lv_obj_set_style_text_font(dg_date_lbl_, GetTextFont(), 0);
    }

    void BuildMinimalSwiss(lv_obj_t* root) {
        // True Swiss Railway
        lv_obj_set_style_bg_color(root, lv_color_hex(0x08090B), 0);

        // Right-aligned HH (x=10..130)
        dg_hh_lbl_ = lv_label_create(root);
        lv_obj_set_pos(dg_hh_lbl_, 10, 64);
        lv_obj_set_width(dg_hh_lbl_, 120);
        lv_obj_set_style_text_align(dg_hh_lbl_, LV_TEXT_ALIGN_RIGHT, 0);
        lv_obj_set_style_text_color(dg_hh_lbl_, lv_color_hex(0xF3F2EE), 0);
        lv_obj_set_style_text_font(dg_hh_lbl_, &lv_font_montserrat_48, 0);

        // Centered 3px Swiss Red Vertical Bar (x=141)
        lv_obj_t* div = lv_obj_create(root);
        lv_obj_remove_style_all(div);
        lv_obj_set_size(div, 3, 112);
        lv_obj_set_pos(div, 141, 40);
        lv_obj_set_style_bg_color(div, lv_color_hex(0xEF4444), 0);
        lv_obj_set_style_bg_opa(div, LV_OPA_COVER, 0);

        // Left-aligned MM (x=152..274)
        dg_mm_lbl_ = lv_label_create(root);
        lv_obj_set_pos(dg_mm_lbl_, 152, 64);
        lv_obj_set_width(dg_mm_lbl_, 122);
        lv_obj_set_style_text_align(dg_mm_lbl_, LV_TEXT_ALIGN_LEFT, 0);
        lv_obj_set_style_text_color(dg_mm_lbl_, lv_color_hex(0xEF4444), 0);
        lv_obj_set_style_text_font(dg_mm_lbl_, &lv_font_montserrat_48, 0);

        // 1px Horizontal Hairline at y=182 + Gliding Red Seconds Dot
        lv_obj_t* hairline = lv_obj_create(root);
        lv_obj_remove_style_all(hairline);
        lv_obj_set_size(hairline, 252, 1);
        lv_obj_set_pos(hairline, 16, 182);
        lv_obj_set_style_bg_color(hairline, lv_color_hex(0x2A2F3A), 0);
        lv_obj_set_style_bg_opa(hairline, LV_OPA_COVER, 0);

        min_sec_dot_ = lv_obj_create(root);
        lv_obj_remove_style_all(min_sec_dot_);
        lv_obj_set_size(min_sec_dot_, 9, 9);
        lv_obj_set_pos(min_sec_dot_, 16, 178);
        lv_obj_set_style_radius(min_sec_dot_, LV_RADIUS_CIRCLE, 0);
        lv_obj_set_style_bg_color(min_sec_dot_, lv_color_hex(0xEF4444), 0);
        lv_obj_set_style_bg_opa(min_sec_dot_, LV_OPA_COVER, 0);

        // Clean Left Date (Vietnamese-safe) & Right-Aligned %
        dg_date_lbl_ = lv_label_create(root);
        lv_obj_set_pos(dg_date_lbl_, 16, 198);
        lv_obj_set_width(dg_date_lbl_, 168);
        lv_obj_set_style_text_color(dg_date_lbl_, lv_color_hex(0x9CA3AF), 0);
        lv_obj_set_style_text_font(dg_date_lbl_, GetTextFont(), 0);

        dg_meta_lbl_ = lv_label_create(root);
        lv_obj_set_pos(dg_meta_lbl_, 180, 202);
        lv_obj_set_width(dg_meta_lbl_, 88);
        lv_obj_set_style_text_align(dg_meta_lbl_, LV_TEXT_ALIGN_RIGHT, 0);
        lv_obj_set_style_text_color(dg_meta_lbl_, lv_color_hex(0x6B7280), 0);
        lv_obj_set_style_text_font(dg_meta_lbl_, &lv_font_montserrat_14, 0);
    }

    void BuildRadarSonar(lv_obj_t* root) {
        // Tactical Phosphor Sonar
        lv_obj_set_style_bg_color(root, lv_color_hex(0x020A05), 0);
        const int cx = 96, cy = 120;
        const int radii[3] = {82, 54, 28};
        for (int r : radii) {
            lv_obj_t* c = lv_obj_create(root);
            lv_obj_remove_style_all(c);
            lv_obj_set_size(c, r * 2, r * 2);
            lv_obj_set_pos(c, cx - r, cy - r);
            lv_obj_set_style_radius(c, LV_RADIUS_CIRCLE, 0);
            lv_obj_set_style_border_width(c, 1, 0);
            lv_obj_set_style_border_color(c, lv_color_hex(0x14532D), 0);
        }
        lv_obj_t* hline = lv_obj_create(root);
        lv_obj_remove_style_all(hline);
        lv_obj_set_size(hline, 164, 1);
        lv_obj_set_pos(hline, cx - 82, cy);
        lv_obj_set_style_bg_color(hline, lv_color_hex(0x0F3D20), 0);
        lv_obj_set_style_bg_opa(hline, LV_OPA_COVER, 0);

        lv_obj_t* vline = lv_obj_create(root);
        lv_obj_remove_style_all(vline);
        lv_obj_set_size(vline, 1, 164);
        lv_obj_set_pos(vline, cx, cy - 82);
        lv_obj_set_style_bg_color(vline, lv_color_hex(0x0F3D20), 0);
        lv_obj_set_style_bg_opa(vline, LV_OPA_COVER, 0);

        // 5-line Fading Phosphor Sweep Fan
        static const lv_opa_t kFanOpa[5] = {255, 160, 100, 50, 20};
        for (int i = 0; i < 5; ++i) {
            rd_sweeps_[i] = lv_line_create(root);
            lv_obj_set_style_line_width(rd_sweeps_[i], i == 0 ? 2 : 2, 0);
            lv_obj_set_style_line_color(rd_sweeps_[i], i == 0 ? lv_color_hex(0x4ADE80) : lv_color_hex(0x22C55E), 0);
            lv_obj_set_style_line_opa(rd_sweeps_[i], kFanOpa[i], 0);
        }

        // 2 Target Blips (42 deg r=46, 218 deg r=52) that flare when sweep passes
        auto place_blip = [&](float deg, float dist, int sz) {
            float rad = (deg - 90.0f) * 3.1415926f / 180.0f;
            lv_obj_t* b = lv_obj_create(root);
            lv_obj_remove_style_all(b);
            lv_obj_set_size(b, sz, sz);
            lv_obj_set_pos(b, static_cast<int>(lroundf(cx + cosf(rad) * dist)) - sz / 2,
                              static_cast<int>(lroundf(cy + sinf(rad) * dist)) - sz / 2);
            lv_obj_set_style_radius(b, LV_RADIUS_CIRCLE, 0);
            lv_obj_set_style_bg_color(b, lv_color_hex(0x86EFAC), 0);
            lv_obj_set_style_bg_opa(b, LV_OPA_30, 0);
            return b;
        };
        rd_blip1_ = place_blip(42.0f, 46.0f, 7);
        rd_blip2_ = place_blip(218.0f, 52.0f, 6);
        rd_blip_opa_[0] = 60;
        rd_blip_opa_[1] = 60;

        // Right Tactical Panel (x=188..278, w=90, y=16..224, h=208)
        lv_obj_t* panel = lv_obj_create(root);
        lv_obj_remove_style_all(panel);
        lv_obj_set_size(panel, 90, 208);
        lv_obj_set_pos(panel, 188, 16);
        lv_obj_set_style_radius(panel, 10, 0);
        lv_obj_set_style_bg_color(panel, lv_color_hex(0x05160B), 0);
        lv_obj_set_style_bg_opa(panel, LV_OPA_COVER, 0);
        lv_obj_set_style_border_width(panel, 1, 0);
        lv_obj_set_style_border_color(panel, lv_color_hex(0x14532D), 0);

        lv_obj_t* hdr = lv_label_create(panel);
        lv_label_set_text(hdr, "SONAR");
        lv_obj_set_pos(hdr, 8, 8);
        lv_obj_set_style_text_color(hdr, lv_color_hex(0x16A34A), 0);
        lv_obj_set_style_text_font(hdr, &lv_font_montserrat_14, 0);

        rd_hdg_lbl_ = lv_label_create(panel);
        lv_obj_set_pos(rd_hdg_lbl_, 8, 28);
        lv_obj_set_style_text_color(rd_hdg_lbl_, lv_color_hex(0x4ADE80), 0);
        lv_obj_set_style_text_font(rd_hdg_lbl_, &lv_font_montserrat_14, 0);

        rd_time_lbl_ = lv_label_create(panel);
        lv_obj_set_pos(rd_time_lbl_, 8, 56);
        lv_obj_set_style_text_color(rd_time_lbl_, lv_color_hex(0x86EFAC), 0);
        lv_obj_set_style_text_font(rd_time_lbl_, &lv_font_montserrat_28, 0);

        rd_sec_lbl_ = lv_label_create(panel);
        lv_obj_set_pos(rd_sec_lbl_, 8, 90);
        lv_obj_set_style_text_color(rd_sec_lbl_, lv_color_hex(0x22C55E), 0);
        lv_obj_set_style_text_font(rd_sec_lbl_, &lv_font_montserrat_20, 0);

        rd_date_lbl_ = lv_label_create(panel);
        lv_obj_set_pos(rd_date_lbl_, 8, 124);
        lv_obj_set_style_text_color(rd_date_lbl_, lv_color_hex(0x4ADE80), 0);
        lv_obj_set_style_text_font(rd_date_lbl_, &lv_font_montserrat_14, 0);

        wf_bat_gauge_.Create(panel, 8, 154, 36, 14);

        rd_bat_lbl_ = lv_label_create(panel);
        lv_obj_set_pos(rd_bat_lbl_, 8, 176);
        lv_obj_set_style_text_color(rd_bat_lbl_, lv_color_hex(0x22C55E), 0);
        lv_obj_set_style_text_font(rd_bat_lbl_, &lv_font_montserrat_14, 0);
    }

    void BuildAstroOrbital(lv_obj_t* root) {
        // Orbital Mission Control
        lv_obj_set_style_bg_color(root, lv_color_hex(0x040612), 0);

        // Multi-size starfield (2px and 3px)
        static const int16_t kStars[][3] = {
            {16, 20, 3}, {58, 16, 2}, {132, 24, 3}, {148, 56, 2}, {22, 74, 2},
            {18, 198, 3}, {116, 214, 2}, {146, 196, 3}, {44, 156, 2}, {92, 18, 2},
            {70, 224, 3}, {12, 134, 2}
        };
        for (auto& st : kStars) {
            lv_obj_t* s = lv_obj_create(root);
            lv_obj_remove_style_all(s);
            lv_obj_set_size(s, st[2], st[2]);
            lv_obj_set_pos(s, st[0], st[1]);
            lv_obj_set_style_radius(s, LV_RADIUS_CIRCLE, 0);
            lv_obj_set_style_bg_color(s, st[2] == 3 ? lv_color_hex(0xE2E8F0) : lv_color_hex(0x94A3B8), 0);
            lv_obj_set_style_bg_opa(s, st[2] == 3 ? LV_OPA_80 : LV_OPA_50, 0);
        }

        // Left: 2 Concentric Orbits + Layered Planet
        const int cx = 82, cy = 120;
        auto make_orbit = [&](int rad, uint32_t hex) {
            lv_obj_t* o = lv_obj_create(root);
            lv_obj_remove_style_all(o);
            lv_obj_set_size(o, rad * 2, rad * 2);
            lv_obj_set_pos(o, cx - rad, cy - rad);
            lv_obj_set_style_radius(o, LV_RADIUS_CIRCLE, 0);
            lv_obj_set_style_border_width(o, 1, 0);
            lv_obj_set_style_border_color(o, lv_color_hex(hex), 0);
        };
        make_orbit(68, 0x312E81);
        make_orbit(42, 0x4C1D95);

        // Outer Planet Halo Ring
        lv_obj_t* halo = lv_obj_create(root);
        lv_obj_remove_style_all(halo);
        lv_obj_set_size(halo, 52, 52);
        lv_obj_set_pos(halo, cx - 26, cy - 26);
        lv_obj_set_style_radius(halo, LV_RADIUS_CIRCLE, 0);
        lv_obj_set_style_border_width(halo, 1, 0);
        lv_obj_set_style_border_color(halo, lv_color_hex(0x38BDF8), 0);
        lv_obj_set_style_border_opa(halo, LV_OPA_50, 0);

        // Planet Body
        lv_obj_t* planet = lv_obj_create(root);
        lv_obj_remove_style_all(planet);
        lv_obj_set_size(planet, 40, 40);
        lv_obj_set_pos(planet, cx - 20, cy - 20);
        lv_obj_set_style_radius(planet, LV_RADIUS_CIRCLE, 0);
        lv_obj_set_style_bg_color(planet, lv_color_hex(0x4F46E5), 0);
        lv_obj_set_style_bg_opa(planet, LV_OPA_COVER, 0);
        lv_obj_set_style_border_width(planet, 2, 0);
        lv_obj_set_style_border_color(planet, lv_color_hex(0x38BDF8), 0);

        // Tilted Equatorial Ring across Planet
        as_ring_pts_[0] = {P(cx - 28.0f), P(cy + 10.0f)};
        as_ring_pts_[1] = {P(cx + 28.0f), P(cy - 10.0f)};
        lv_obj_t* eq_ring = lv_line_create(root);
        lv_line_set_points(eq_ring, as_ring_pts_, 2);
        lv_obj_set_style_line_width(eq_ring, 2, 0);
        lv_obj_set_style_line_color(eq_ring, lv_color_hex(0xA5B4FC), 0);
        lv_obj_set_style_line_rounded(eq_ring, true, 0);

        // Inner Fast Moon
        as_moon_ = lv_obj_create(root);
        lv_obj_remove_style_all(as_moon_);
        lv_obj_set_size(as_moon_, 7, 7);
        lv_obj_set_style_radius(as_moon_, LV_RADIUS_CIRCLE, 0);
        lv_obj_set_style_bg_color(as_moon_, lv_color_hex(0x38BDF8), 0);
        lv_obj_set_style_bg_opa(as_moon_, LV_OPA_COVER, 0);

        // Outer Satellite 3-dot Fading Trail
        static const int kTrailSz[3] = {7, 5, 4};
        static const lv_opa_t kTrailOpa[3] = {160, 100, 50};
        for (int i = 0; i < 3; ++i) {
            as_trail_[i] = lv_obj_create(root);
            lv_obj_remove_style_all(as_trail_[i]);
            lv_obj_set_size(as_trail_[i], kTrailSz[i], kTrailSz[i]);
            lv_obj_set_style_radius(as_trail_[i], LV_RADIUS_CIRCLE, 0);
            lv_obj_set_style_bg_color(as_trail_[i], lv_color_hex(0xF472B6), 0);
            lv_obj_set_style_bg_opa(as_trail_[i], kTrailOpa[i], 0);
        }

        // Outer Satellite
        as_sat_ = lv_obj_create(root);
        lv_obj_remove_style_all(as_sat_);
        lv_obj_set_size(as_sat_, 10, 10);
        lv_obj_set_style_radius(as_sat_, LV_RADIUS_CIRCLE, 0);
        lv_obj_set_style_bg_color(as_sat_, lv_color_hex(0xF472B6), 0);
        lv_obj_set_style_bg_opa(as_sat_, LV_OPA_COVER, 0);

        // Right Framed Mission Control Card (x=164..276, w=112, y=20..220, h=200)
        lv_obj_t* card = lv_obj_create(root);
        lv_obj_remove_style_all(card);
        lv_obj_set_size(card, 112, 200);
        lv_obj_set_pos(card, 164, 20);
        lv_obj_set_style_radius(card, 12, 0);
        lv_obj_set_style_bg_color(card, lv_color_hex(0x0B1024), 0);
        lv_obj_set_style_bg_opa(card, LV_OPA_COVER, 0);
        lv_obj_set_style_border_width(card, 1, 0);
        lv_obj_set_style_border_color(card, lv_color_hex(0x312E81), 0);

        lv_obj_t* tag = lv_label_create(card);
        lv_label_set_text(tag, "MET");
        lv_obj_set_pos(tag, 10, 12);
        lv_obj_set_style_text_color(tag, lv_color_hex(0xA78BFA), 0);
        lv_obj_set_style_text_font(tag, &lv_font_montserrat_14, 0);

        as_time_lbl_ = lv_label_create(card);
        lv_obj_set_pos(as_time_lbl_, 10, 36);
        lv_obj_set_style_text_color(as_time_lbl_, lv_color_hex(0xF8FAFC), 0);
        lv_obj_set_style_text_font(as_time_lbl_, &lv_font_montserrat_28, 0);

        as_sec_lbl_ = lv_label_create(card);
        lv_obj_set_pos(as_sec_lbl_, 10, 74);
        lv_obj_set_style_text_color(as_sec_lbl_, lv_color_hex(0x38BDF8), 0);
        lv_obj_set_style_text_font(as_sec_lbl_, &lv_font_montserrat_20, 0);

        as_date_lbl_ = lv_label_create(card);
        lv_obj_set_pos(as_date_lbl_, 10, 108);
        lv_obj_set_style_text_color(as_date_lbl_, lv_color_hex(0xCBD5E1), 0);
        lv_obj_set_style_text_font(as_date_lbl_, &lv_font_montserrat_14, 0);

        as_bat_lbl_ = lv_label_create(card);
        lv_obj_set_pos(as_bat_lbl_, 10, 138);
        lv_obj_set_style_text_color(as_bat_lbl_, lv_color_hex(0x22C55E), 0);
        lv_obj_set_style_text_font(as_bat_lbl_, &lv_font_montserrat_14, 0);

        wf_bat_gauge_.Create(card, 10, 164, 36, 14);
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
            const float cx = 104.0f, cy = 120.0f;
            float hr_rad  = (((hh % 12) * 30.0f + mm * 0.5f) - 90.0f) * 3.1415926f / 180.0f;
            float min_rad = ((mm * 6.0f + ss * 0.1f) - 90.0f) * 3.1415926f / 180.0f;
            float sec_rad = (ss * 6.0f - 90.0f) * 3.1415926f / 180.0f;

            an_hr_pts_[0] = {P(cx), P(cy)};
            an_hr_pts_[1] = {P(cx + cosf(hr_rad) * 48.0f), P(cy + sinf(hr_rad) * 48.0f)};
            lv_line_set_points(an_hr_line_, an_hr_pts_, 2);

            an_min_pts_[0] = {P(cx), P(cy)};
            an_min_pts_[1] = {P(cx + cosf(min_rad) * 68.0f), P(cy + sinf(min_rad) * 68.0f)};
            lv_line_set_points(an_min_line_, an_min_pts_, 2);

            // Counterweight tail (-18px) to tip (+76px)
            an_sec_pts_[0] = {P(cx - cosf(sec_rad) * 18.0f), P(cy - sinf(sec_rad) * 18.0f)};
            an_sec_pts_[1] = {P(cx + cosf(sec_rad) * 76.0f), P(cy + sinf(sec_rad) * 76.0f)};
            lv_line_set_points(an_sec_line_, an_sec_pts_, 2);

            lv_label_set_text(an_day_lbl_, ti.tm_year >= 120 ? VnWeekday(ti.tm_wday) : "--");
            char sd[32];
            if (ti.tm_year >= 120) snprintf(sd, sizeof(sd), "%02d/%02d", ti.tm_mday, ti.tm_mon + 1);
            else snprintf(sd, sizeof(sd), "--/--");
            lv_label_set_text(an_date_lbl_, sd);

            char sb[32];
            snprintf(sb, sizeof(sb), ":%02d", ss);
            lv_label_set_text(an_sec_lbl_, sb);

            wf_wifi_bars_.Update(bars, bars >= 3 ? lv_color_hex(0x22C55E) : lv_color_hex(0xF3F2EE));
            wf_bat_gauge_.Update(pct, chg);
            snprintf(sb, sizeof(sb), "%s%d%%", chg ? "+" : "", pct);
            lv_label_set_text(an_bat_lbl_, sb);
        } else if (cur_wf == kWfDigital) {
            char hb[8], mb[8], sb[12], pb[12];
            snprintf(hb, sizeof(hb), "%02d", hh);
            snprintf(mb, sizeof(mb), "%02d", mm);
            snprintf(sb, sizeof(sb), "%02d", ss);
            lv_label_set_text(dg_hh_lbl_, hb);
            lv_label_set_text(dg_mm_lbl_, mb);
            lv_label_set_text(dg_sec_lbl_, sb);
            lv_label_set_text(dg_date_lbl_, date_buf);

            lv_opa_t copa = (ss % 2 == 0) ? LV_OPA_COVER : LV_OPA_30;
            if (dg_colon_top_) lv_obj_set_style_bg_opa(dg_colon_top_, copa, 0);
            if (dg_colon_bot_) lv_obj_set_style_bg_opa(dg_colon_bot_, copa, 0);

            wf_wifi_bars_.Update(bars, bars >= 3 ? lv_color_hex(0x22C55E) : lv_color_hex(0xF3F2EE));
            wf_bat_gauge_.Update(pct, chg);
            snprintf(pb, sizeof(pb), "%s%d%%", chg ? "+" : "", pct);
            lv_label_set_text(dg_meta_lbl_, pb);

            if (dg_sec_bar_) {
                int bw = (ss * 256) / 59;
                if (bw < 6) bw = 6;
                lv_obj_set_width(dg_sec_bar_, bw);
            }
        } else if (cur_wf == kWfDesk) {
            char d0[2] = {static_cast<char>('0' + (hh / 10)), '\0'};
            char d1[2] = {static_cast<char>('0' + (hh % 10)), '\0'};
            char d2[2] = {static_cast<char>('0' + (mm / 10)), '\0'};
            char d3[2] = {static_cast<char>('0' + (mm % 10)), '\0'};
            if (vfd_d_[0]) lv_label_set_text(vfd_d_[0], d0);
            if (vfd_d_[1]) lv_label_set_text(vfd_d_[1], d1);
            if (vfd_d_[2]) lv_label_set_text(vfd_d_[2], d2);
            if (vfd_d_[3]) lv_label_set_text(vfd_d_[3], d3);

            char sb[12], pb[16];
            snprintf(sb, sizeof(sb), "%02d", ss);
            if (dg_sec_lbl_) lv_label_set_text(dg_sec_lbl_, sb);

            lv_opa_t copa = (ss % 2 == 0) ? LV_OPA_COVER : LV_OPA_30;
            if (dg_colon_top_) lv_obj_set_style_bg_opa(dg_colon_top_, copa, 0);
            if (dg_colon_bot_) lv_obj_set_style_bg_opa(dg_colon_bot_, copa, 0);

            wf_wifi_bars_.Update(bars, lv_color_hex(0xF59E0B), lv_color_hex(0x2A1C0A));
            snprintf(pb, sizeof(pb), "%s%d%%", chg ? "+" : "", pct);
            if (dg_meta_lbl_) lv_label_set_text(dg_meta_lbl_, pb);

            int active_segs = (ss * 12) / 60 + 1;
            for (int i = 0; i < 12; ++i) {
                if (!vfd_vu_[i]) continue;
                bool lit = (i < active_segs);
                lv_color_t sc = lit ? (i >= 10 ? lv_color_hex(0xFDE68A) : lv_color_hex(0xF59E0B))
                                    : lv_color_hex(0x2A1C0A);
                lv_obj_set_style_bg_color(vfd_vu_[i], sc, 0);
            }
            if (dg_date_lbl_) lv_label_set_text(dg_date_lbl_, date_buf);
        } else if (cur_wf == kWfMinimal) {
            char hb[8], mb[8], pb[16];
            snprintf(hb, sizeof(hb), "%02d", hh);
            snprintf(mb, sizeof(mb), "%02d", mm);
            lv_label_set_text(dg_hh_lbl_, hb);
            lv_label_set_text(dg_mm_lbl_, mb);
            lv_label_set_text(dg_date_lbl_, date_buf);
            snprintf(pb, sizeof(pb), "%s%d%%", chg ? "+" : "", pct);
            lv_label_set_text(dg_meta_lbl_, pb);
            if (min_sec_dot_) {
                int dx = 16 + (ss * 243) / 59;
                lv_obj_set_pos(min_sec_dot_, dx, 178);
            }
        } else if (cur_wf == kWfRadar) {
            rd_angle_ = (rd_angle_ + 6) % 360;
            for (int i = 0; i < 5; ++i) {
                float deg = static_cast<float>((rd_angle_ - i * 8 + 360) % 360);
                float rad = (deg - 90.0f) * 3.1415926f / 180.0f;
                rd_sweep_pts_[i][0] = {P(96.0f), P(120.0f)};
                rd_sweep_pts_[i][1] = {P(96.0f + cosf(rad) * 80.0f), P(120.0f + sinf(rad) * 80.0f)};
                if (rd_sweeps_[i]) lv_line_set_points(rd_sweeps_[i], rd_sweep_pts_[i], 2);
            }

            // Blip flare when sweep passes within +/-20 deg
            static const int kBlipAz[2] = {42, 218};
            lv_obj_t* blips[2] = {rd_blip1_, rd_blip2_};
            for (int i = 0; i < 2; ++i) {
                int diff = std::abs(rd_angle_ - kBlipAz[i]);
                if (diff > 180) diff = 360 - diff;
                if (diff <= 20) {
                    rd_blip_opa_[i] = 255;
                } else if (rd_blip_opa_[i] > 50) {
                    rd_blip_opa_[i] -= 10;
                    if (rd_blip_opa_[i] < 50) rd_blip_opa_[i] = 50;
                }
                if (blips[i]) {
                    lv_obj_set_style_bg_opa(blips[i], static_cast<lv_opa_t>(rd_blip_opa_[i]), 0);
                    lv_obj_set_style_bg_color(blips[i],
                        rd_blip_opa_[i] > 180 ? lv_color_hex(0xDCFCE7) : lv_color_hex(0x4ADE80), 0);
                }
            }

            char tb[32];
            snprintf(tb, sizeof(tb), "HDG %03d", rd_angle_);
            if (rd_hdg_lbl_) lv_label_set_text(rd_hdg_lbl_, tb);
            snprintf(tb, sizeof(tb), "%02d:%02d", hh, mm);
            if (rd_time_lbl_) lv_label_set_text(rd_time_lbl_, tb);
            snprintf(tb, sizeof(tb), ":%02d", ss);
            if (rd_sec_lbl_) lv_label_set_text(rd_sec_lbl_, tb);
            if (ti.tm_year >= 120) snprintf(tb, sizeof(tb), "%s %02d/%02d", VnWeekday(ti.tm_wday), ti.tm_mday, ti.tm_mon + 1);
            else snprintf(tb, sizeof(tb), "SYNC...");
            if (rd_date_lbl_) lv_label_set_text(rd_date_lbl_, tb);
            wf_bat_gauge_.Update(pct, chg);
            snprintf(tb, sizeof(tb), "PWR %s%d%%", chg ? "+" : "", pct);
            if (rd_bat_lbl_) lv_label_set_text(rd_bat_lbl_, tb);
        } else if (cur_wf == kWfAstro) {
            as_angle_ = (as_angle_ + 4) % 360;
            as_moon_angle_ = (as_moon_angle_ + 10) % 360;
            const float cx = 82.0f, cy = 120.0f;

            // Inner fast moon
            float mrad = as_moon_angle_ * 3.1415926f / 180.0f;
            if (as_moon_) {
                lv_obj_set_pos(as_moon_, static_cast<int>(lroundf(cx + cosf(mrad) * 42.0f)) - 3,
                                         static_cast<int>(lroundf(cy + sinf(mrad) * 42.0f)) - 3);
            }
            // Outer satellite + 3-dot fading trail
            float srad = as_angle_ * 3.1415926f / 180.0f;
            if (as_sat_) {
                lv_obj_set_pos(as_sat_, static_cast<int>(lroundf(cx + cosf(srad) * 68.0f)) - 5,
                                        static_cast<int>(lroundf(cy + sinf(srad) * 68.0f)) - 5);
            }
            static const int kHalfSz[3] = {3, 2, 2};
            for (int i = 0; i < 3; ++i) {
                float trad = static_cast<float>((as_angle_ - (i + 1) * 10 + 360) % 360) * 3.1415926f / 180.0f;
                if (as_trail_[i]) {
                    lv_obj_set_pos(as_trail_[i],
                                   static_cast<int>(lroundf(cx + cosf(trad) * 68.0f)) - kHalfSz[i],
                                   static_cast<int>(lroundf(cy + sinf(trad) * 68.0f)) - kHalfSz[i]);
                }
            }

            char tb[32];
            snprintf(tb, sizeof(tb), "%02d:%02d", hh, mm);
            if (as_time_lbl_) lv_label_set_text(as_time_lbl_, tb);
            snprintf(tb, sizeof(tb), ":%02d", ss);
            if (as_sec_lbl_) lv_label_set_text(as_sec_lbl_, tb);
            if (ti.tm_year >= 120) snprintf(tb, sizeof(tb), "%s %02d/%02d", VnWeekday(ti.tm_wday), ti.tm_mday, ti.tm_mon + 1);
            else snprintf(tb, sizeof(tb), "SYNC...");
            if (as_date_lbl_) lv_label_set_text(as_date_lbl_, tb);
            snprintf(tb, sizeof(tb), "PWR %s%d%%", chg ? "+" : "", pct);
            if (as_bat_lbl_) lv_label_set_text(as_bat_lbl_, tb);
            wf_bat_gauge_.Update(pct, chg);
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

    void SetChatMessage(const char* role, const char* content) override {
        SpiLcdDisplay::SetChatMessage(role, content);
        DisplayLockGuard lock(this);
        if (chat_message_label_ && lv_obj_is_valid(chat_message_label_)) {
            bool empty = (content == nullptr || content[0] == '\0');
            lv_obj_set_flag(chat_message_label_, LV_OBJ_FLAG_HIDDEN, empty);
        }
    }

    void TriggerBlinkLocked() {
        auto blink_lid = [](lv_obj_t* lid) {
            if (!lid || !lv_obj_is_valid(lid)) return;
            lv_anim_t a;
            lv_anim_init(&a);
            lv_anim_set_var(&a, lid);
            lv_anim_set_values(&a, 0, 58);
            lv_anim_set_duration(&a, 85);
            lv_anim_set_playback_duration(&a, 105);
            lv_anim_set_exec_cb(&a, [](void* var, int32_t v) {
                lv_obj_set_height(static_cast<lv_obj_t*>(var), v);
            });
            lv_anim_start(&a);
        };
        blink_lid(face_top_lid_l_);
        blink_lid(face_top_lid_r_);
    }

    void UpdateRobotFaceTick() {
        if (video_active_.load() || cyber_media_active_ || wf_root_ != nullptr) return;
        if (!face_eye_l_ || !face_eye_r_ || !lv_obj_is_valid(face_eye_l_)) return;

        face_gaze_step_ = (face_gaze_step_ + 1) % 48;

        // Organic single blink (step 14) + occasional double-blink (steps 34 & 36)
        if (!face_happy_ && (face_gaze_step_ == 14 || face_gaze_step_ == 34 || face_gaze_step_ == 36)) {
            TriggerBlinkLocked();
        }

        // Organic pupil gaze tracking (glances right toward Braun clock, left, up, then center)
        int px = 14, py = 16;
        if (!face_listening_ && !face_speaking_) {
            if (face_gaze_step_ >= 20 && face_gaze_step_ <= 27) {
                px = 22; py = 13;  // Curious glance right toward the clock
            } else if (face_gaze_step_ >= 4 && face_gaze_step_ <= 9) {
                px = 6;  py = 16;  // Gentle glance left
            } else if (face_gaze_step_ >= 40 && face_gaze_step_ <= 43) {
                px = 14; py = 10;  // Look slightly up
            }
        }
        if (face_glint_l_ && lv_obj_is_valid(face_glint_l_)) lv_obj_set_pos(face_glint_l_, px, py);
        if (face_glint_r_ && lv_obj_is_valid(face_glint_r_)) lv_obj_set_pos(face_glint_r_, px, py);

        // Show subtle rosy blush when happy OR charging
        bool show_blush = face_happy_ || bat_chg_.load();
        if (face_blush_l_ && lv_obj_is_valid(face_blush_l_)) lv_obj_set_flag(face_blush_l_, LV_OBJ_FLAG_HIDDEN, !show_blush);
        if (face_blush_r_ && lv_obj_is_valid(face_blush_r_)) lv_obj_set_flag(face_blush_r_, LV_OBJ_FLAG_HIDDEN, !show_blush);

        // 5-Bar Expressive Mouth Equalizer
        static const int kSpeakFrames[6][5] = {
            {6, 16, 24, 14, 6},
            {10, 22, 12, 20, 8},
            {6, 12, 28, 16, 8},
            {12, 18, 14, 24, 10},
            {8, 14, 20, 12, 6},
            {6, 20, 26, 18, 6},
        };
        static const int kListenFrames[4][5] = {
            {6, 10, 16, 10, 6},
            {10, 16, 10, 16, 10},
            {6, 12, 20, 12, 6},
            {8, 10, 12, 10, 8},
        };
        static const int kIdleSmile[5] = {5, 8, 10, 8, 5};
        for (int i = 0; i < 5; ++i) {
            if (!face_mouth_bars_[i] || !lv_obj_is_valid(face_mouth_bars_[i])) continue;
            int bh = face_speaking_  ? kSpeakFrames[face_gaze_step_ % 6][i]
                   : face_listening_ ? kListenFrames[face_gaze_step_ % 4][i]
                   : (face_happy_ ? (kIdleSmile[i] + 3) : kIdleSmile[i]);
            lv_obj_set_height(face_mouth_bars_[i], bh);
            lv_obj_set_y(face_mouth_bars_[i], 102 - bh / 2);
        }
    }

    void ApplyFaceStyleLocked(lv_color_t eye_col, lv_color_t mouth_col,
                              int top_lid_h, int bot_lid_y, bool happy_blush, bool asym = false) {
        face_happy_ = happy_blush;
        auto style_eye = [&](lv_obj_t* eye, lv_obj_t* tlid, lv_obj_t* blid, int h_override, int lid_h) {
            if (eye && lv_obj_is_valid(eye)) {
                lv_obj_set_style_bg_color(eye, eye_col, 0);
                lv_obj_set_height(eye, h_override);
                lv_obj_set_y(eye, 14 + (58 - h_override) / 2);
            }
            if (tlid && lv_obj_is_valid(tlid)) {
                lv_anim_delete(tlid, nullptr);
                lv_obj_set_height(tlid, lid_h);
            }
            if (blid && lv_obj_is_valid(blid)) {
                lv_obj_set_y(blid, bot_lid_y);
            }
        };
        style_eye(face_eye_l_, face_top_lid_l_, face_bot_lid_l_, 58, top_lid_h);
        style_eye(face_eye_r_, face_top_lid_r_, face_bot_lid_r_, asym ? 48 : 58, asym ? (top_lid_h + 6) : top_lid_h);

        for (int i = 0; i < 5; ++i) {
            if (face_mouth_bars_[i] && lv_obj_is_valid(face_mouth_bars_[i])) {
                lv_obj_set_style_bg_color(face_mouth_bars_[i], mouth_col, 0);
            }
        }
    }

    void SetEmotion(const char* emotion) override {
        SpiLcdDisplay::SetEmotion(emotion);
        if (!emotion) return;
        DisplayLockGuard lock(this);
        std::string em(emotion);
        if (em == "happy" || em == "laughing" || em == "funny" || em == "loving") {
            // Curved smiling ^ ^ eyes (bottom lid pushed up to y=30) + rosy blush
            ApplyFaceStyleLocked(lv_color_hex(0xFDE047), lv_color_hex(0x22C55E), 0, 30, true);
        } else if (em == "sad" || em == "crying") {
            ApplyFaceStyleLocked(lv_color_hex(0x38BDF8), lv_color_hex(0x38BDF8), 20, 58, false);
        } else if (em == "angry") {
            ApplyFaceStyleLocked(lv_color_hex(0xEF4444), lv_color_hex(0xEF4444), 24, 58, false);
        } else if (em == "sleepy") {
            ApplyFaceStyleLocked(lv_color_hex(0x94A3B8), lv_color_hex(0x64748B), 34, 58, false);
        } else if (em == "thinking" || em == "confused" || em == "surprised") {
            // Asymmetric curious eyes
            ApplyFaceStyleLocked(lv_color_hex(0xF59E0B), lv_color_hex(0xF59E0B), 0, 58, false, true);
        } else {
            ApplyFaceStyleLocked(lv_color_hex(0xF3F2EE), lv_color_hex(0xFF4D00), 0, 58, false);
        }
    }

    void SetStatus(const char* status) override {
        SpiLcdDisplay::SetStatus(status);
        DisplayLockGuard lock(this);
        if (hud_status_lbl_ && lv_obj_is_valid(hud_status_lbl_) && status) {
            // LvglDisplay::UpdateStatusBar() pushes "HH:MM  " into SetStatus() every 10s when idle;
            // keep "Sẵn sàng" on Left Stage so time is NEVER duplicated next to Right Instrument Strip!
            bool is_clock_str = (strlen(status) >= 5 &&
                                 status[0] >= '0' && status[0] <= '9' &&
                                 status[1] >= '0' && status[1] <= '9' &&
                                 status[2] == ':' &&
                                 status[3] >= '0' && status[3] <= '9' &&
                                 status[4] >= '0' && status[4] <= '9');
            const char* display_txt = is_clock_str ? "Sẵn sàng" : status;
            lv_label_set_text(hud_status_lbl_, display_txt);
            std::string st(display_txt);
            face_listening_ = false;
            face_speaking_  = false;
            if (st.find("nghe") != std::string::npos || st.find("Listening") != std::string::npos) {
                face_listening_ = true;
                ApplyStateAccent(lv_color_hex(0x22C55E), "MIC"); // Emerald Listening
                ApplyFaceStyleLocked(lv_color_hex(0x22C55E), lv_color_hex(0x22C55E), 0, 58, false);
            } else if (st.find("nói") != std::string::npos || st.find("Speaking") != std::string::npos) {
                face_speaking_ = true;
                ApplyStateAccent(lv_color_hex(0xA855F7), "SPK"); // Violet Speaking
                ApplyFaceStyleLocked(lv_color_hex(0xF3F2EE), lv_color_hex(0xA855F7), 0, 44, true);
            } else if (st.find("kết nối") != std::string::npos || st.find("Connecting") != std::string::npos) {
                ApplyStateAccent(lv_color_hex(0xF59E0B), "NET"); // Amber Connecting
                ApplyFaceStyleLocked(lv_color_hex(0xF59E0B), lv_color_hex(0xF59E0B), 10, 58, false);
            } else if (st.find("Lỗi") != std::string::npos || st.find("Error") != std::string::npos) {
                ApplyStateAccent(lv_color_hex(0xEF4444), "ERR"); // Red Error
                ApplyFaceStyleLocked(lv_color_hex(0xEF4444), lv_color_hex(0xEF4444), 24, 58, false);
            } else {
                ApplyStateAccent(lv_color_hex(0xFF4D00), "IDLE"); // Signal Orange Idle
                ApplyFaceStyleLocked(lv_color_hex(0xF3F2EE), lv_color_hex(0xFF4D00), 0, 58, false);
            }
        }
    }

    void SetMediaOverlayActive(bool active) override {
        SpiLcdDisplay::SetMediaOverlayActive(active);
        DisplayLockGuard lock(this);
        cyber_media_active_ = active;
        SetHudChromeHiddenLocked(cyber_media_active_ || wf_root_ != nullptr);
        if (wf_root_ && lv_obj_is_valid(wf_root_)) {
            lv_obj_set_flag(wf_root_, LV_OBJ_FLAG_HIDDEN, cyber_media_active_);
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
            lv_obj_set_style_bg_color(notif_pill_, lv_color_hex(0x1F232C), 0);
            lv_obj_set_style_bg_opa(notif_pill_, LV_OPA_90, 0);
            lv_obj_set_style_radius(notif_pill_, 14, 0);
            lv_obj_set_style_border_width(notif_pill_, 1, 0);
            lv_obj_set_style_border_color(notif_pill_, lv_color_hex(0xFF4D00), 0);
            lv_obj_set_style_pad_hor(notif_pill_, 14, 0);
            lv_obj_set_style_pad_ver(notif_pill_, 6, 0);
            lv_obj_set_flag(notif_pill_, LV_OBJ_FLAG_CLICKABLE, false);
            lv_obj_set_flag(notif_pill_, LV_OBJ_FLAG_SCROLLABLE, false);
            lv_obj_align(notif_pill_, LV_ALIGN_TOP_MID, 0, 10);

            notif_lbl_ = lv_label_create(notif_pill_);
            lv_obj_set_style_text_color(notif_lbl_, lv_color_hex(0xF3F2EE), 0);
            lv_obj_set_style_text_font(notif_lbl_, GetTextFont(), 0);
            lv_obj_set_style_text_align(notif_lbl_, LV_TEXT_ALIGN_CENTER, 0);
        }
        lv_label_set_text(notif_lbl_, notification);
        lv_obj_set_flag(notif_pill_, LV_OBJ_FLAG_HIDDEN, false);
        lv_obj_move_foreground(notif_pill_);

        if (notif_timer_) {
            lv_timer_delete(notif_timer_);
            notif_timer_ = nullptr;
        }
        uint32_t ms = (duration_ms > 200) ? static_cast<uint32_t>(duration_ms) : 2000;
        notif_timer_ = lv_timer_create([](lv_timer_t* t) {
            auto* self = static_cast<CyberDeskDisplay*>(lv_timer_get_user_data(t));
            if (self->notif_pill_ && lv_obj_is_valid(self->notif_pill_)) {
                lv_obj_set_flag(self->notif_pill_, LV_OBJ_FLAG_HIDDEN, true);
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
        lv_obj_set_flag(wf_root_, LV_OBJ_FLAG_SCROLLABLE, false);
        SetHudChromeHiddenLocked(true);

        uint32_t period_ms = 1000;
        switch (parsed) {
            case kWfAnalog:  BuildAnalogCockpit(wf_root_); break;
            case kWfDigital: BuildDigitalCyber(wf_root_);  break;
            case kWfDesk:    BuildDeskVfd(wf_root_);       break;
            case kWfMinimal: BuildMinimalSwiss(wf_root_);  break;
            case kWfRadar:   BuildRadarSonar(wf_root_);    period_ms = 60; break;
            case kWfAstro:   BuildAstroOrbital(wf_root_);  period_ms = 100; break;
            default:         BuildDigitalCyber(wf_root_);  break;
        }

        lv_obj_move_foreground(wf_root_);
        if (cyber_media_active_) {
            lv_obj_set_flag(wf_root_, LV_OBJ_FLAG_HIDDEN, true);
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
        // Round up to 16-pixel MCU boundary (284 -> 288) so esp_jpeg_decode never fails with INVALID_SIZE
        constexpr int kMaxVideoW = ((DISPLAY_WIDTH + 15) & ~15);
        constexpr int kMaxVideoH = ((DISPLAY_HEIGHT + 15) & ~15);
        const size_t frame_bytes = kMaxVideoW * kMaxVideoH * sizeof(uint16_t);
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
        esp_err_t dec_err = esp_jpeg_decode(&jcfg, &out_img);
        if (dec_err != ESP_OK) {
            ESP_LOGW(TAG, "JPEG decode failed (%s, len=%u)", esp_err_to_name(dec_err), static_cast<unsigned>(jpeg_len));
            return;
        }
        if (out_img.width <= 0 || out_img.height <= 0 ||
            out_img.width > kMaxVideoW || out_img.height > kMaxVideoH) {
            ESP_LOGW(TAG, "JPEG dim out of bounds: %dx%d (max %dx%d)", out_img.width, out_img.height, kMaxVideoW, kMaxVideoH);
            return;
        }
        if (!video_active_.load()) {
            ESP_LOGI(TAG, "First MJPEG video frame rendered: %dx%d (%u bytes)", out_img.width, out_img.height, static_cast<unsigned>(jpeg_len));
        }

        if (lvgl_port_lock(100)) {
            if (!video_backdrop_ || !lv_obj_is_valid(video_backdrop_)) {
                video_backdrop_ = lv_obj_create(lv_layer_top());
                lv_obj_remove_style_all(video_backdrop_);
                lv_obj_set_size(video_backdrop_, DISPLAY_WIDTH, DISPLAY_HEIGHT);
                lv_obj_set_pos(video_backdrop_, 0, 0);
                lv_obj_set_style_bg_color(video_backdrop_, lv_color_black(), 0);
                lv_obj_set_style_bg_opa(video_backdrop_, LV_OPA_COVER, 0);
                lv_obj_set_flag(video_backdrop_, LV_OBJ_FLAG_CLICKABLE, false);
            }
            if (!video_canvas_ || !lv_obj_is_valid(video_canvas_) ||
                video_w_ != out_img.width || video_h_ != out_img.height) {
                if (video_canvas_ && lv_obj_is_valid(video_canvas_)) {
                    lv_obj_delete(video_canvas_);
                }
                video_canvas_ = lv_canvas_create(video_backdrop_);
                lv_obj_set_size(video_canvas_, out_img.width, out_img.height);
                lv_obj_center(video_canvas_);
                lv_obj_set_flag(video_canvas_, LV_OBJ_FLAG_CLICKABLE, false);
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
                    if (memcmp(hdr, "MJPG", 4) != 0 && memcmp(hdr, "JPEG", 4) != 0) break;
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
