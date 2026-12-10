/**
 * @file music_visualizer.cc
 * @brief Self-contained music spectrum visualizer + player info overlay.
 *
 * All playback info comes through the MusicInfoProvider callback.
 * The visualizer never directly includes or references any concrete
 * player class (Esp32Music, Esp32Radio, Esp32SdMusic).
 *
 * Contributors: Xiaozhi AI-IoT Vietnam Team
 */

#include "music_visualizer.h"

#include <esp_log.h>
#include <esp_lvgl_port.h>
#include <font_awesome.h>
#include <cstring>
#include <cmath>
#include <ctime>
#include <algorithm>

static const char* TAG = "MusicVisualizer";

namespace music {

// ===================================================================
// Lifecycle
// ===================================================================

MusicVisualizer::~MusicVisualizer() {
    Stop();
}

bool MusicVisualizer::Start(const VisualizerConfig& cfg, const MusicInfo& initial_info) {
    std::lock_guard<std::mutex> lock(lifecycle_mtx_);
    if (spectrum_mgr_ && spectrum_mgr_->IsRunning()) {
        // Refresh UI metadata even if already running (track switch without Stop)
        if (lvgl_port_lock(1000)) {
            if (!music_root_) {
                if (overlay_cb_) overlay_cb_(true);
                BuildMusicUI(initial_info);
            } else {
                UpdateMusicUI();
            }
            lvgl_port_unlock();
        }
        return true;
    }

    config_ = cfg;

    // Build spectrum config from caller-provided canvas rect
    spectrum::SpectrumConfig scfg;
    scfg.monochrome     = false;
    scfg.canvas_x       = cfg.canvas_x;
    scfg.canvas_y       = cfg.canvas_y;
    scfg.canvas_width   = cfg.canvas_width;
    scfg.canvas_height  = cfg.canvas_height;
    scfg.lcd_width      = cfg.lcd_width;
    scfg.lcd_height     = cfg.lcd_height;
    scfg.status_bar_h   = cfg.status_bar_h;
    const bool widescreen_studio = (!cfg.round_screen && cfg.lcd_width >= 260);
    scfg.bar_max_height = cfg.round_screen ? std::max(24, scfg.canvas_height - 4)
                        : (widescreen_studio ? std::max(40, scfg.canvas_height - 122) : (scfg.canvas_height / 2));
    scfg.fft_size       = cfg.fft_size;
    scfg.bar_count      = widescreen_studio ? 28 : cfg.bar_count;

    spectrum_mgr_ = std::make_unique<spectrum::SpectrumManager>(scfg);

    // Allocate PCM input buffer BEFORE starting the task
    if (!spectrum_mgr_->AllocateAudioBuffer(cfg.audio_buf_size)) {
        ESP_LOGE(TAG, "Failed to allocate audio buffer (%u bytes)",
                 static_cast<unsigned>(cfg.audio_buf_size));
        spectrum_mgr_.reset();
        return false;
    }

    // Periodic callback for music UI updates (every 1 s, LVGL lock held by manager)
    spectrum_mgr_->SetPeriodicCallback([this]() {
        UpdateMusicUI(); 
    }, 1000);

    // Start spectrum (canvas + task)
    if (!spectrum_mgr_->Start()) {
        ESP_LOGE(TAG, "Failed to start spectrum manager");
        spectrum_mgr_.reset();
        return false;
    }

    // Use initial_info if provided, otherwise query provider
    MusicInfo info = initial_info;
    if (info.source == SourceType::NONE && info_provider_) {
        info = info_provider_();
    }

    // Build music overlay inside LVGL lock — ALWAYS build UI & bring to front BEFORE hiding main UI
    if (lvgl_port_lock(3000)) {
        if (info.source == SourceType::NONE) {
            info.source = SourceType::ONLINE;
            info.is_playing = true;
        }
        BuildMusicUI(info);
        if (music_root_ && lv_obj_is_valid(music_root_)) {
            if (overlay_cb_) overlay_cb_(true);   // hide main UI only when music UI is guaranteed visible
            lv_obj_t* cvs = spectrum_mgr_->GetRenderer() ? spectrum_mgr_->GetRenderer()->GetCanvas() : nullptr;
            if (cvs && lv_obj_is_valid(cvs)) lv_obj_move_foreground(cvs);
            lv_obj_move_foreground(music_root_);
            lv_obj_invalidate(lv_screen_active());
        }
        lvgl_port_unlock();
    }

    ESP_LOGI(TAG, "Started (%dx%d at %d,%d, source=%d)",
             cfg.canvas_width, cfg.canvas_height, cfg.canvas_x, cfg.canvas_y,
             static_cast<int>(info.source));
    return true;
}

void MusicVisualizer::Stop() {
    std::lock_guard<std::mutex> lock(lifecycle_mtx_);
    // Destroy Music UI BEFORE SpectrumManager deletes its parent canvas!
    if (lvgl_port_lock(3000)) {
        DestroyMusicUI();
        lvgl_port_unlock();
    }

    if (spectrum_mgr_) {
        spectrum_mgr_->Stop();
    }

    if (lvgl_port_lock(3000)) {
        if (overlay_cb_) overlay_cb_(false);  // restore main UI
        lv_obj_invalidate(lv_screen_active());
        lvgl_port_unlock();
    }

    spectrum_mgr_.reset();
    ESP_LOGI(TAG, "Stopped");
}

bool MusicVisualizer::IsRunning() const {
    return spectrum_mgr_ && spectrum_mgr_->IsRunning();
}

// ===================================================================
// Audio feed (thread-safe)
// ===================================================================

int16_t* MusicVisualizer::AllocateAudioBuffer(size_t sample_count) {
    if (!spectrum_mgr_) return nullptr;
    return spectrum_mgr_->AllocateAudioBuffer(sample_count);
}

void MusicVisualizer::FeedAudioData(const int16_t* data, size_t sample_count) {
    if (spectrum_mgr_) {
        spectrum_mgr_->FeedAudioData(data, sample_count);
    }
}

void MusicVisualizer::ReleaseAudioBuffer() {
    if (spectrum_mgr_) {
        spectrum_mgr_->ReleaseAudioBuffer();
    }
}

// ===================================================================
// Color / Icon helpers
// ===================================================================

lv_color_t MusicVisualizer::AccentColorForSource(SourceType src) {
    switch (src) {
        case SourceType::SD_CARD: return lv_color_hex(0x00FFC2);
        case SourceType::RADIO:   return lv_color_hex(0xFF9E40);
        case SourceType::ONLINE:  return lv_color_hex(0x00D9FF);
        default:                  return lv_color_hex(0xFFFFFF);
    }
}

const char* MusicVisualizer::IconForSource(SourceType src) {
    switch (src) {
        case SourceType::SD_CARD: return LV_SYMBOL_SD_CARD;
        case SourceType::RADIO:   return LV_SYMBOL_VOLUME_MAX;
        case SourceType::ONLINE:  return LV_SYMBOL_AUDIO;
        default:                  return LV_SYMBOL_AUDIO;
    }
}

// ===================================================================
// Music UI — Build
// ===================================================================

void MusicVisualizer::BuildMusicUI(const MusicInfo& info) {
    if (!spectrum_mgr_ || !spectrum_mgr_->GetRenderer()) return;

    lv_obj_t* canvas = spectrum_mgr_->GetRenderer()->GetCanvas();
    if (!canvas) return;

    const int w = spectrum_mgr_->GetConfig().canvas_width;
    const int h = spectrum_mgr_->GetConfig().canvas_height;

    if (info.source == SourceType::NONE && !info.is_playing) return;

    const char* icon_sym = IconForSource(info.source);

    // Get fonts via callback
    const lv_font_t* text_font = &lv_font_montserrat_14;
    const lv_font_t* icon_font = &lv_font_montserrat_14;
    if (font_provider_) font_provider_(&text_font, &icon_font);

    // Title + sub-info strings
    std::string title_str = info.title;
    std::string sub_str   = info.sub_info;
    show_progress_    = (info.duration_ms > 0);

    if (title_str.empty()) {
        switch (info.source) {
            case SourceType::SD_CARD: title_str = "SD Card Music"; break;
            case SourceType::ONLINE:  title_str = "Music Online";  break;
            case SourceType::RADIO:   title_str = "FM Radio";      break;
            default:                  title_str = "Playing...";    break;
        }
    }

    if (sub_str.empty() && info.bitrate_kbps > 0) {
        char buf[32];
        snprintf(buf, sizeof(buf), "%d kbps", info.bitrate_kbps);
        sub_str = buf;
    }

    last_title_ = title_str;
    last_sub_   = sub_str;

    // ── Circular 240x240 Smart-Orb Music Player ──────────────────
    if (config_.round_screen) {
        const int sw = config_.lcd_width;
        const int sh = config_.lcd_height;
        const bool is_live = (info.source == SourceType::RADIO || info.duration_ms <= 0);
        lv_color_t ring_col = is_live ? lv_color_hex(0xF43F5E) : lv_color_hex(0x38BDF8);

        music_root_ = lv_obj_create(lv_screen_active());
        lv_obj_remove_style_all(music_root_);
        lv_obj_set_size(music_root_, sw, sh);
        lv_obj_set_pos(music_root_, 0, 0);
        lv_obj_set_style_bg_opa(music_root_, LV_OPA_TRANSP, 0);
        lv_obj_clear_flag(music_root_, LV_OBJ_FLAG_CLICKABLE);

        // 1) 360-degree circular progress ring hugging the 240x240 bezel
        lv_obj_t* arc = lv_arc_create(music_root_);
        lv_obj_set_size(arc, sw - 4, sh - 4);
        lv_obj_center(arc);
        lv_arc_set_rotation(arc, 270);
        lv_arc_set_bg_angles(arc, 0, 360);
        lv_arc_set_range(arc, 0, 1000);
        lv_obj_remove_style(arc, nullptr, LV_PART_KNOB);
        lv_obj_clear_flag(arc, LV_OBJ_FLAG_CLICKABLE);
        lv_obj_set_style_bg_opa(arc, LV_OPA_TRANSP, 0);
        lv_obj_set_style_arc_width(arc, 5, LV_PART_MAIN);
        lv_obj_set_style_arc_color(arc, lv_color_hex(0x1E293B), LV_PART_MAIN);
        lv_obj_set_style_arc_opa(arc, LV_OPA_90, LV_PART_MAIN);
        lv_obj_set_style_arc_width(arc, 5, LV_PART_INDICATOR);
        lv_obj_set_style_arc_color(arc, ring_col, LV_PART_INDICATOR);
        lv_obj_set_style_arc_rounded(arc, true, LV_PART_INDICATOR);
        if (info.duration_ms > 0) {
            int32_t pct = static_cast<int32_t>(
                std::clamp<int64_t>(info.position_ms, 0, info.duration_ms) * 1000 / info.duration_ms);
            lv_arc_set_value(arc, pct);
        } else {
            lv_arc_set_value(arc, is_live ? 1000 : 0);
        }
        music_arc_ = arc;

        // 2) Top badge pill ("NOW PLAYING" or "LIVE RADIO")
        lv_obj_t* badge = lv_label_create(music_root_);
        lv_obj_set_style_text_font(badge, &lv_font_montserrat_14, 0);
        lv_obj_set_style_text_color(badge, ring_col, 0);
        lv_label_set_text(badge, is_live ? "LIVE RADIO" : "NOW PLAYING");
        lv_obj_align(badge, LV_ALIGN_TOP_MID, 0, 20);

        // 3) Centered song title inside upper circular safe chord (width 168px)
        lv_obj_t* title = lv_label_create(music_root_);
        lv_obj_set_style_text_font(title, text_font, 0);
        lv_obj_set_style_text_color(title, lv_color_white(), 0);
        lv_label_set_long_mode(title, LV_LABEL_LONG_SCROLL_CIRCULAR);
        lv_obj_set_style_text_align(title, LV_TEXT_ALIGN_CENTER, 0);
        lv_obj_set_width(title, 168);
        lv_label_set_text(title, title_str.c_str());
        lv_obj_align(title, LV_ALIGN_TOP_MID, 0, 40);
        music_title_label_ = title;

        // 4) Centered artist / sub-info (width 156px)
        lv_obj_t* sub = lv_label_create(music_root_);
        lv_obj_set_style_text_font(sub, &lv_font_montserrat_14, 0);
        lv_obj_set_style_text_color(sub, lv_color_hex(0x94A3B8), 0);
        lv_label_set_long_mode(sub, LV_LABEL_LONG_SCROLL_CIRCULAR);
        lv_obj_set_style_text_align(sub, LV_TEXT_ALIGN_CENTER, 0);
        lv_obj_set_width(sub, 156);
        lv_label_set_text(sub, sub_str.c_str());
        lv_obj_align(sub, LV_ALIGN_TOP_MID, 0, 68);
        music_subinfo_label_ = sub;

        // 5) Bottom centered time ("01:24 / 04:15" or "LIVE") inside lower circular chord
        lv_obj_t* t_lbl = lv_label_create(music_root_);
        lv_obj_set_style_text_font(t_lbl, &lv_font_montserrat_14, 0);
        lv_obj_set_style_text_color(t_lbl, lv_color_hex(0x7DD3FC), 0);
        lv_obj_set_style_text_align(t_lbl, LV_TEXT_ALIGN_CENTER, 0);
        if (info.duration_ms > 0) {
            std::string ts = MsToTimeString(info.position_ms) + " / " + MsToTimeString(info.duration_ms);
            lv_label_set_text(t_lbl, ts.c_str());
        } else {
            lv_label_set_text(t_lbl, is_live ? "LIVE" : "00:00");
        }
        lv_obj_align(t_lbl, LV_ALIGN_BOTTOM_MID, 0, -22);
        music_time_left_ = t_lbl;

        music_bar_         = nullptr;
        music_time_remain_ = nullptr;
        music_next_line_   = nullptr;
        music_time_total_  = nullptr;

        ESP_LOGI(TAG, "Round Music UI built (source=%d, title='%s')",
                 static_cast<int>(info.source), title_str.c_str());
        return;
    }

    // Root container on lv_screen_active() (top 116px card zone — never overwritten by canvas!)
    music_root_ = lv_obj_create(lv_screen_active());
    lv_obj_remove_style_all(music_root_);
    lv_obj_set_flag(music_root_, LV_OBJ_FLAG_FLOATING, true);
    lv_obj_set_size(music_root_, w, 116);
    lv_obj_set_pos(music_root_, config_.canvas_x, config_.canvas_y);
    lv_obj_set_style_bg_opa(music_root_, LV_OPA_TRANSP, 0);
    lv_obj_set_flag(music_root_, LV_OBJ_FLAG_SCROLLABLE, false);
    lv_obj_move_foreground(music_root_);

    const bool is_live = (info.source == SourceType::RADIO || info.duration_ms <= 0);
    lv_color_t studio_accent = (info.source == SourceType::SD_CARD) ? lv_color_hex(0x22C55E)
                             : (info.source == SourceType::RADIO)   ? lv_color_hex(0xF59E0B)
                             : lv_color_hex(0xFF4D00);

    // Top Now-Playing Card (x=8, y=8, w=w-16 [268 on 284px], h=104)
    const int card_w = std::max(200, w - 16);
    lv_obj_t* card = lv_obj_create(music_root_);
    lv_obj_remove_style_all(card);
    lv_obj_set_size(card, card_w, 104);
    lv_obj_set_pos(card, 8, 8);
    lv_obj_set_style_radius(card, 12, 0);
    lv_obj_set_style_bg_color(card, lv_color_hex(0x161922), 0);
    lv_obj_set_style_bg_opa(card, LV_OPA_COVER, 0);
    lv_obj_set_style_border_width(card, 1, 0);
    lv_obj_set_style_border_color(card, lv_color_hex(0x2A3040), 0);
    lv_obj_set_flag(card, LV_OBJ_FLAG_SCROLLABLE, false);

    // Left: 56x56 Vinyl / Source Badge (x=10, y=10)
    lv_obj_t* badge = lv_obj_create(card);
    lv_obj_remove_style_all(badge);
    lv_obj_set_size(badge, 56, 56);
    lv_obj_set_pos(badge, 10, 10);
    lv_obj_set_style_radius(badge, 10, 0);
    lv_obj_set_style_bg_color(badge, lv_color_hex(0x1F2430), 0);
    lv_obj_set_style_bg_opa(badge, LV_OPA_COVER, 0);
    lv_obj_set_style_border_width(badge, 1, 0);
    lv_obj_set_style_border_color(badge, lv_color_hex(0x2E3545), 0);

    lv_obj_t* ring = lv_obj_create(badge);
    lv_obj_remove_style_all(ring);
    lv_obj_set_size(ring, 40, 40);
    lv_obj_center(ring);
    lv_obj_set_style_radius(ring, LV_RADIUS_CIRCLE, 0);
    lv_obj_set_style_border_width(ring, 2, 0);
    lv_obj_set_style_border_color(ring, studio_accent, 0);
    lv_obj_set_style_bg_color(ring, lv_color_hex(0x12151C), 0);
    lv_obj_set_style_bg_opa(ring, LV_OPA_COVER, 0);

    lv_obj_t* icon = lv_label_create(ring);
    lv_obj_set_style_text_font(icon, icon_font, 0);
    lv_obj_set_style_text_color(icon, studio_accent, 0);
    lv_label_set_text(icon, icon_sym);
    lv_obj_center(icon);

    // Right column (x=74, w=card_w-84 [184px on 268px card])
    const int right_w = std::max(100, card_w - 84);
    const char* src_txt = (info.source == SourceType::SD_CARD) ? "SD CARD"
                        : (info.source == SourceType::RADIO)   ? "LIVE RADIO"
                        : "ONLINE MUSIC";

    lv_obj_t* src_lbl = lv_label_create(card);
    lv_obj_set_pos(src_lbl, 74, 12);
    lv_obj_set_style_text_font(src_lbl, &lv_font_montserrat_14, 0);
    lv_obj_set_style_text_color(src_lbl, studio_accent, 0);
    lv_obj_set_style_text_opa(src_lbl, LV_OPA_COVER, 0);
    lv_label_set_text(src_lbl, src_txt);

    // Title ONLY (no artist clutter): auto-height horizontal marquee centered in card
    lv_obj_t* title = lv_label_create(card);
    lv_obj_set_pos(title, 74, 34);
    lv_obj_set_width(title, right_w);
    lv_obj_set_style_text_font(title, text_font, 0);
    lv_obj_set_style_text_color(title, lv_color_hex(0xF3F2EE), 0);
    lv_obj_set_style_text_opa(title, LV_OPA_COVER, 0);
    lv_label_set_long_mode(title, LV_LABEL_LONG_SCROLL_CIRCULAR);
    lv_label_set_text(title, title_str.c_str());
    music_title_label_   = title;
    music_subinfo_label_ = nullptr;

    // Card bottom: Full-width 5px progress bar (x=10, y=75, w=card_w-20 [248px])
    const int bar_w = card_w - 20;
    lv_obj_t* bar = lv_bar_create(card);
    lv_obj_set_size(bar, bar_w, 5);
    lv_obj_set_pos(bar, 10, 75);
    lv_obj_set_style_bg_color(bar, lv_color_hex(0x262B38), LV_PART_MAIN);
    lv_obj_set_style_bg_opa(bar, LV_OPA_COVER, LV_PART_MAIN);
    lv_obj_set_style_radius(bar, 3, LV_PART_MAIN);
    lv_obj_set_style_bg_color(bar, studio_accent, LV_PART_INDICATOR);
    lv_obj_set_style_bg_opa(bar, LV_OPA_COVER, LV_PART_INDICATOR);
    lv_obj_set_style_radius(bar, 3, LV_PART_INDICATOR);
    if (info.duration_ms > 0) {
        lv_bar_set_range(bar, 0, info.duration_ms);
        lv_bar_set_value(bar, info.position_ms, LV_ANIM_OFF);
    } else {
        lv_bar_set_range(bar, 0, 100);
        lv_bar_set_value(bar, is_live ? 100 : 0, LV_ANIM_OFF);
    }
    music_bar_ = bar;

    // Elapsed time left & Total duration right (y=84, montserrat_14)
    lv_obj_t* t_curr = lv_label_create(card);
    lv_obj_set_pos(t_curr, 10, 84);
    lv_obj_set_style_text_font(t_curr, &lv_font_montserrat_14, 0);
    lv_obj_set_style_text_color(t_curr, studio_accent, 0);
    lv_label_set_text(t_curr, MsToTimeString(info.position_ms).c_str());
    music_time_left_ = t_curr;

    lv_obj_t* t_dur = lv_label_create(card);
    lv_obj_set_pos(t_dur, 10 + bar_w / 2, 84);
    lv_obj_set_width(t_dur, bar_w - bar_w / 2);
    lv_obj_set_style_text_align(t_dur, LV_TEXT_ALIGN_RIGHT, 0);
    lv_obj_set_style_text_font(t_dur, &lv_font_montserrat_14, 0);
    lv_obj_set_style_text_color(t_dur, lv_color_hex(0x8E95A3), 0);
    lv_label_set_text(t_dur, info.duration_ms > 0 ? MsToTimeString(info.duration_ms).c_str()
                                                  : (is_live ? "LIVE" : "--:--"));
    music_time_remain_ = t_dur;
    music_next_line_   = nullptr;
    music_time_total_  = nullptr;

    ESP_LOGI(TAG, "Music UI built (source=%d, title='%s')",
             static_cast<int>(info.source), title_str.c_str());
}

// ===================================================================
// Music UI — Destroy
// ===================================================================

void MusicVisualizer::DestroyMusicUI() {
    if (music_root_ && lv_obj_is_valid(music_root_)) {
        lv_obj_del(music_root_);
    }
    music_root_          = nullptr;
    music_title_label_   = nullptr;
    music_date_label_    = nullptr;
    music_bar_           = nullptr;
    music_arc_           = nullptr;
    music_time_left_     = nullptr;
    music_time_total_    = nullptr;
    music_time_remain_   = nullptr;
    music_subinfo_label_ = nullptr;
    music_next_line_     = nullptr;
    last_title_.clear();
    last_sub_.clear();
}

// ===================================================================
// Music UI — Periodic update (called with LVGL lock held)
// ===================================================================

void MusicVisualizer::UpdateMusicUI() {
    if (!music_root_ || !lv_obj_is_valid(music_root_)) return;

    // Query current playback state from the provider
    if (!info_provider_) return;
    MusicInfo info = info_provider_();

    // ── Circular 240x240 Smart-Orb Music Player update ───────────
    if (config_.round_screen) {
        if (music_title_label_ && lv_obj_is_valid(music_title_label_) && !info.title.empty() && info.title != last_title_) {
            last_title_ = info.title;
            lv_label_set_text(music_title_label_, info.title.c_str());
        }
        if (music_subinfo_label_ && lv_obj_is_valid(music_subinfo_label_)) {
            std::string sub = info.sub_info;
            if (sub.empty() && info.bitrate_kbps > 0) {
                char buf[32];
                snprintf(buf, sizeof(buf), "%d kbps", info.bitrate_kbps);
                sub = buf;
            }
            if (!sub.empty() && sub != last_sub_) {
                last_sub_ = sub;
                lv_label_set_text(music_subinfo_label_, sub.c_str());
            }
        }
        if (music_arc_ && lv_obj_is_valid(music_arc_)) {
            if (info.duration_ms > 0) {
                int32_t pct = static_cast<int32_t>(
                    std::clamp<int64_t>(info.position_ms, 0, info.duration_ms) * 1000 / info.duration_ms);
                lv_arc_set_value(music_arc_, pct);
            } else if (info.source == SourceType::RADIO) {
                lv_arc_set_value(music_arc_, 1000);
            }
        }
        if (music_time_left_ && lv_obj_is_valid(music_time_left_)) {
            if (info.duration_ms > 0) {
                std::string ts = MsToTimeString(info.position_ms) + " / " + MsToTimeString(info.duration_ms);
                lv_label_set_text(music_time_left_, ts.c_str());
            } else if (info.source == SourceType::RADIO) {
                lv_label_set_text(music_time_left_, "LIVE");
            } else {
                lv_label_set_text(music_time_left_, MsToTimeString(info.position_ms).c_str());
            }
        }
        return;
    }

    // Update title ONLY when changed so marquee never resets every second
    if (music_title_label_ && lv_obj_is_valid(music_title_label_) &&
        !info.title.empty() && info.title != last_title_) {
        last_title_ = info.title;
        lv_label_set_text(music_title_label_, info.title.c_str());
    }

    // Update sub-info ONLY when changed (preserve card width, zero right overflow)
    if (music_subinfo_label_ && lv_obj_is_valid(music_subinfo_label_)) {
        std::string sub = info.sub_info;
        if (sub.empty() && info.bitrate_kbps > 0) {
            char buf[64];
            snprintf(buf, sizeof(buf), "%d kbps", info.bitrate_kbps);
            sub = buf;
        }
        if (!sub.empty() && sub != last_sub_) {
            last_sub_ = sub;
            lv_label_set_text(music_subinfo_label_, sub.c_str());
        }
    }

    // Update progress bar + elapsed / total duration labels
    if (music_bar_ && lv_obj_is_valid(music_bar_)) {
        if (info.duration_ms > 0) {
            lv_bar_set_range(music_bar_, 0, info.duration_ms);
            lv_bar_set_value(music_bar_, std::clamp<int64_t>(info.position_ms, 0, info.duration_ms), LV_ANIM_OFF);
        } else if (info.source == SourceType::RADIO) {
            lv_bar_set_range(music_bar_, 0, 100);
            lv_bar_set_value(music_bar_, 100, LV_ANIM_OFF);
        }
    }
    if (music_time_left_ && lv_obj_is_valid(music_time_left_)) {
        lv_label_set_text(music_time_left_, MsToTimeString(info.position_ms).c_str());
    }
    if (music_time_remain_ && lv_obj_is_valid(music_time_remain_)) {
        if (info.duration_ms > 0) {
            lv_label_set_text(music_time_remain_, MsToTimeString(info.duration_ms).c_str());
        } else if (info.source == SourceType::RADIO) {
            lv_label_set_text(music_time_remain_, "LIVE");
        }
    }
}

// ===================================================================
// Utility
// ===================================================================

std::string MusicVisualizer::MsToTimeString(int64_t ms) {
    if (ms < 0) ms = 0;
    int ts  = static_cast<int>(ms / 1000);
    int s   = ts % 60;
    int m   = (ts / 60) % 60;
    int h   = ts / 3600;
    char buf[32];
    if (h > 0)
        snprintf(buf, sizeof(buf), "%02d:%02d:%02d", h, m, s);
    else
        snprintf(buf, sizeof(buf), "%02d:%02d", m, s);
    return buf;
}

}  // namespace music
