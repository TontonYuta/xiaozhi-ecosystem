#include "mach_tim_oled_display.h"

#include <cmath>
#include <cstring>
#include <ctime>
#include <cstdio>

#include <strings.h>

LV_FONT_DECLARE(lv_font_montserrat_14);
LV_FONT_DECLARE(lv_font_montserrat_20);
LV_FONT_DECLARE(lv_font_montserrat_28);

#include <esp_heap_caps.h>
#include <esp_log.h>
#include <nvs.h>

#include "assets/lang_config.h"

#define TAG "MachTimOled"

namespace {
const char* kNvsNamespace = "face";
const char* kNvsLayoutKey = "layout";
const char* kNvsBrightKey = "bright";
}  // namespace

const char* MachTimFaceLayoutName(MachTimFaceLayout layout) {
    if (layout == MachTimFaceLayout::kWechat) return "wechat";
    if (layout == MachTimFaceLayout::kClock) return "clock";
    return "face";
}

bool MachTimFaceLayoutParse(const char* name, MachTimFaceLayout* out) {
    if (name == nullptr || out == nullptr) {
        return false;
    }
    if (strcasecmp(name, "wechat") == 0 || strcasecmp(name, "chat") == 0 ||
        strcasecmp(name, "text") == 0) {
        *out = MachTimFaceLayout::kWechat;
        return true;
    }
    if (strcasecmp(name, "clock") == 0 || strcasecmp(name, "dongho") == 0 ||
        strcasecmp(name, "dong ho") == 0 || strcasecmp(name, "đồng hồ") == 0) {
        *out = MachTimFaceLayout::kClock;
        return true;
    }
    if (strcasecmp(name, "face") == 0 || strcasecmp(name, "mat") == 0 ||
        strcasecmp(name, "default") == 0) {
        *out = MachTimFaceLayout::kFullFace;
        return true;
    }
    return false;
}

const char* MachTimClockStyleName(MachTimClockStyle style) {
    switch (style) {
        case MachTimClockStyle::kMinimal: return "minimal";
        case MachTimClockStyle::kAnalog: return "analog";
        case MachTimClockStyle::kDesk: return "desk";
        default: return "digital";
    }
}

bool MachTimClockStyleParse(const char* name, MachTimClockStyle* out) {
    if (name == nullptr || out == nullptr) return false;
    if (strcasecmp(name, "digital") == 0 || strcasecmp(name, "so lon") == 0) {
        *out = MachTimClockStyle::kDigital;
        return true;
    }
    if (strcasecmp(name, "minimal") == 0 || strcasecmp(name, "toi gian") == 0) {
        *out = MachTimClockStyle::kMinimal;
        return true;
    }
    if (strcasecmp(name, "analog") == 0 || strcasecmp(name, "kim") == 0) {
        *out = MachTimClockStyle::kAnalog;
        return true;
    }
    if (strcasecmp(name, "desk") == 0 || strcasecmp(name, "de ban") == 0) {
        *out = MachTimClockStyle::kDesk;
        return true;
    }
    return false;
}

MachTimOledDisplay::MachTimOledDisplay(esp_lcd_panel_io_handle_t panel_io,
                                        esp_lcd_panel_handle_t panel, int width, int height,
                                        bool mirror_x, bool mirror_y)
    : OledDisplay(panel_io, panel, width, height, mirror_x, mirror_y) {
    LoadLayout();
    ApplyBrightnessHardware(brightness_pct_);
    SetupOttoFace();
    emotion_clip_ = MachTimEyeClipForEmotion("staticstate");
    StartClip(emotion_clip_, false);
}

MachTimOledDisplay::~MachTimOledDisplay() {
    if (anim_timer_ != nullptr) {
        lv_timer_delete(anim_timer_);
        anim_timer_ = nullptr;
    }
    if (blink_timer_ != nullptr) {
        lv_timer_delete(blink_timer_);
        blink_timer_ = nullptr;
    }
    if (clock_timer_ != nullptr) {
        lv_timer_delete(clock_timer_);
        clock_timer_ = nullptr;
    }
    if (canvas_buffer_ != nullptr) {
        heap_caps_free(canvas_buffer_);
        canvas_buffer_ = nullptr;
    }
    if (video_buffer_ != nullptr) {
        heap_caps_free(video_buffer_);
        video_buffer_ = nullptr;
    }
    if (analog_buffer_ != nullptr) {
        heap_caps_free(analog_buffer_);
        analog_buffer_ = nullptr;
    }
}

void MachTimOledDisplay::SetupOttoFace() {
    DisplayLockGuard lock(this);
    if (container_ == nullptr) {
        ESP_LOGE(TAG, "SetupOttoFace: container_ null");
        return;
    }

    if (emotion_label_ != nullptr) {
        lv_obj_add_flag(emotion_label_, LV_OBJ_FLAG_HIDDEN);
    }
    if (content_left_ != nullptr) {
        lv_obj_add_flag(content_left_, LV_OBJ_FLAG_HIDDEN);
    }
    /* Mac dinh mat che kin man hinh nen text chi lam ton CPU va bang thong I2C. */
    if (content_right_ != nullptr) {
        lv_obj_add_flag(content_right_, LV_OBJ_FLAG_HIDDEN);
    }
    if (battery_label_ != nullptr) {
        lv_obj_add_flag(battery_label_, LV_OBJ_FLAG_HIDDEN);
    }
    if (low_battery_popup_ != nullptr) {
        lv_obj_add_flag(low_battery_popup_, LV_OBJ_FLAG_HIDDEN);
    }

    constexpr int kStatusBarH = 16;
    const int face_h = height_ - kStatusBarH;

    eye_container_ = lv_obj_create(container_);
    lv_obj_set_size(eye_container_, width_, face_h);
    lv_obj_set_pos(eye_container_, 0, kStatusBarH);
    lv_obj_add_flag(eye_container_, LV_OBJ_FLAG_FLOATING);
    lv_obj_set_style_bg_opa(eye_container_, LV_OPA_TRANSP, 0);
    lv_obj_set_style_border_width(eye_container_, 0, 0);
    lv_obj_set_style_pad_all(eye_container_, 0, 0);
    lv_obj_remove_flag(eye_container_, LV_OBJ_FLAG_SCROLLABLE);
    lv_obj_move_foreground(eye_container_);

    CreateEyeCanvas();

    if (container_ != nullptr) {
        lv_obj_t* top_bar = lv_obj_get_child(container_, 0);
        if (top_bar != nullptr) {
            lv_obj_t* mimi_lbl = lv_label_create(top_bar);
            lv_label_set_text(mimi_lbl, "Mimi");
            lv_obj_set_style_text_color(mimi_lbl, lv_color_black(), 0);
            lv_obj_set_style_pad_right(mimi_lbl, 2, 0);
        }
    }

    blink_timer_ = lv_timer_create(
        [](lv_timer_t* timer) {
            auto* self = static_cast<MachTimOledDisplay*>(lv_timer_get_user_data(timer));
            self->OnBlinkTick();
        },
        kBlinkIntervalMs, this);

    ESP_LOGI(TAG, "Face canvas %dx%d at y=%d (scale=%d%%)", kFaceW, kFaceH, kStatusBarH,
             kEyeScalePct);
}

void MachTimOledDisplay::LoadLayout() {
    nvs_handle_t handle;
    if (nvs_open(kNvsNamespace, NVS_READONLY, &handle) == ESP_OK) {
        int32_t stored = 0;
        // Always boot into normal robot face/wechat; clock is only entered on explicit user tap.
        if (nvs_get_i32(handle, kNvsLayoutKey, &stored) == ESP_OK &&
            stored == static_cast<int32_t>(MachTimFaceLayout::kWechat)) {
            layout_ = MachTimFaceLayout::kWechat;
        }
        int32_t stored_bright = 80;
        if (nvs_get_i32(handle, kNvsBrightKey, &stored_bright) == ESP_OK) {
            brightness_pct_ = stored_bright < 0 ? 0 : (stored_bright > 100 ? 100 : stored_bright);
        }
        nvs_close(handle);
    }
    ESP_LOGI(TAG, "Layout: %s, Brightness: %d%%", MachTimFaceLayoutName(layout_), brightness_pct_);
}

void MachTimOledDisplay::ApplyBrightnessHardware(int percent) {
    int pct = percent < 0 ? 0 : (percent > 100 ? 100 : percent);
    if (panel_ != nullptr) {
        esp_lcd_panel_disp_on_off(panel_, pct > 0);
    }
    if (panel_io_ != nullptr && pct > 0) {
        uint8_t val = static_cast<uint8_t>((pct * 255) / 100);
        if (val < 1) val = 1;
        esp_lcd_panel_io_tx_param(panel_io_, 0x81, &val, 1);
    }
}

bool MachTimOledDisplay::SetBrightness(int percent) {
    int pct = percent < 0 ? 0 : (percent > 100 ? 100 : percent);
    brightness_pct_ = pct;
    {
        DisplayLockGuard lock(this);
        ApplyBrightnessHardware(pct);
    }
    nvs_handle_t handle;
    if (nvs_open(kNvsNamespace, NVS_READWRITE, &handle) == ESP_OK) {
        if (nvs_set_i32(handle, kNvsBrightKey, static_cast<int32_t>(pct)) == ESP_OK) {
            nvs_commit(handle);
        }
        nvs_close(handle);
    }
    ESP_LOGI(TAG, "OLED brightness set to %d%%", pct);
    return true;
}

void MachTimOledDisplay::SetLayout(MachTimFaceLayout layout) {
    if (layout != layout_) {
        layout_ = layout;

        // Only persist face/wechat to NVS; clock mode stays on-demand from phone tap
        if (layout_ != MachTimFaceLayout::kClock) {
            nvs_handle_t handle;
            if (nvs_open(kNvsNamespace, NVS_READWRITE, &handle) == ESP_OK) {
                if (nvs_set_i32(handle, kNvsLayoutKey, static_cast<int32_t>(layout)) == ESP_OK) {
                    nvs_commit(handle);
                }
                nvs_close(handle);
            } else {
                ESP_LOGW(TAG, "NVS open failed — layout not persisted");
            }
        }

        /* Che do mat khong day text xuong label, nen phai bu lai khi doi sang wechat. */
        if (layout_ == MachTimFaceLayout::kWechat && !chat_content_.empty()) {
            OledDisplay::SetChatMessage(chat_role_.c_str(), chat_content_.c_str());
        }
    }

    ApplyLayout();
    ESP_LOGI(TAG, "Layout set to: %s", MachTimFaceLayoutName(layout_));
}

void MachTimOledDisplay::ApplyLayout() {
    DisplayLockGuard lock(this);

    /* Overlay nhac/QR da chiem vung duoi status bar, de no tu quan ly widget. */
    if (media_overlay_active_) {
        return;
    }

    const bool text_mode = TextMode();
    const bool clock_mode = (layout_ == MachTimFaceLayout::kClock) && !talking_ && !video_active_;

    if (clock_mode) {
        CreateClockOverlay();
        UpdateClockTick();
        if (clock_container_ != nullptr) {
            lv_obj_remove_flag(clock_container_, LV_OBJ_FLAG_HIDDEN);
            lv_obj_move_foreground(clock_container_);
        }
        if (clock_timer_ != nullptr) {
            lv_timer_resume(clock_timer_);
        }
        if (content_left_ != nullptr) lv_obj_add_flag(content_left_, LV_OBJ_FLAG_HIDDEN);
        if (emotion_label_ != nullptr) lv_obj_add_flag(emotion_label_, LV_OBJ_FLAG_HIDDEN);
        if (content_right_ != nullptr) lv_obj_add_flag(content_right_, LV_OBJ_FLAG_HIDDEN);
        if (eye_container_ != nullptr) lv_obj_add_flag(eye_container_, LV_OBJ_FLAG_HIDDEN);
        if (anim_timer_ != nullptr) {
            lv_timer_delete(anim_timer_);
            anim_timer_ = nullptr;
        }
        return;
    }

    if (clock_container_ != nullptr) {
        lv_obj_add_flag(clock_container_, LV_OBJ_FLAG_HIDDEN);
    }
    if (clock_timer_ != nullptr) {
        lv_timer_pause(clock_timer_);
    }

    if (content_left_ != nullptr) {
        if (text_mode) {
            lv_obj_remove_flag(content_left_, LV_OBJ_FLAG_HIDDEN);
        } else {
            lv_obj_add_flag(content_left_, LV_OBJ_FLAG_HIDDEN);
        }
    }
    if (emotion_label_ != nullptr) {
        if (text_mode) {
            lv_obj_remove_flag(emotion_label_, LV_OBJ_FLAG_HIDDEN);
        } else {
            lv_obj_add_flag(emotion_label_, LV_OBJ_FLAG_HIDDEN);
        }
    }
    if (content_right_ != nullptr) {
        if (text_mode && !chat_content_.empty()) {
            lv_obj_remove_flag(content_right_, LV_OBJ_FLAG_HIDDEN);
        } else {
            lv_obj_add_flag(content_right_, LV_OBJ_FLAG_HIDDEN);
        }
    }

    if (eye_container_ == nullptr) {
        return;
    }
    if (text_mode) {
        lv_obj_add_flag(eye_container_, LV_OBJ_FLAG_HIDDEN);
        /* Canvas bi an thi khong can ve tiep. */
        if (anim_timer_ != nullptr) {
            lv_timer_delete(anim_timer_);
            anim_timer_ = nullptr;
        }
    } else {
        lv_obj_remove_flag(eye_container_, LV_OBJ_FLAG_HIDDEN);
        lv_obj_move_foreground(eye_container_);
        if (anim_timer_ == nullptr) {
            blinking_ = false;
            restore_after_blink_ = false;
            StartClip(talking_ ? MachTimEyeClipTalking() : emotion_clip_, false);
        }
    }
}

void MachTimOledDisplay::CreateEyeCanvas() {
    if (eye_container_ == nullptr) {
        return;
    }

    const size_t buf_size = LV_DRAW_BUF_SIZE(kFaceW, kFaceH, LV_COLOR_FORMAT_I1);
    canvas_buffer_ = heap_caps_malloc(buf_size, MALLOC_CAP_8BIT | MALLOC_CAP_INTERNAL);
    if (canvas_buffer_ == nullptr) {
        ESP_LOGE(TAG, "Failed to allocate eye canvas buffer");
        return;
    }
    memset(canvas_buffer_, 0, buf_size);

    eye_canvas_ = lv_canvas_create(eye_container_);
    lv_canvas_set_buffer(eye_canvas_, canvas_buffer_, kFaceW, kFaceH, LV_COLOR_FORMAT_I1);
    lv_obj_set_size(eye_canvas_, kFaceW, kFaceH);
    lv_obj_center(eye_canvas_);

    lv_canvas_set_palette(eye_canvas_, 1, lv_color_to_32(lv_color_black(), LV_OPA_COVER));
    lv_canvas_set_palette(eye_canvas_, 0, lv_color_to_32(lv_color_white(), LV_OPA_COVER));
    lv_canvas_fill_bg(eye_canvas_, lv_color_white(), LV_OPA_COVER);

    lv_obj_set_style_transform_pivot_x(eye_canvas_, lv_pct(50), 0);
    lv_obj_set_style_transform_pivot_y(eye_canvas_, lv_pct(50), 0);
    lv_obj_set_style_transform_scale_x(eye_canvas_, kEyeScale, 0);
    lv_obj_set_style_transform_scale_y(eye_canvas_, kEyeScale, 0);

    lv_obj_move_foreground(eye_canvas_);
}

void MachTimOledDisplay::DrawFrame(uint8_t index) {
    if (eye_canvas_ == nullptr || canvas_buffer_ == nullptr || active_clip_.frames == nullptr) {
        return;
    }
    if (index >= active_clip_.frame_count) {
        index = 0;
    }

    const uint8_t* src = active_clip_.frames[index];
    uint8_t* dst = static_cast<uint8_t*>(canvas_buffer_) + 8;  // skip I1 palette
    memcpy(dst, src, kFrameBytes);
    lv_obj_invalidate(eye_canvas_);
}

void MachTimOledDisplay::StartClip(const MachTimEyeClip& clip, bool restore_after) {
    DisplayLockGuard lock(this);

    active_clip_ = clip;
    frame_index_ = 0;
    restore_after_blink_ = restore_after;

    DrawFrame(0);

    if (anim_timer_ != nullptr) {
        lv_timer_delete(anim_timer_);
        anim_timer_ = nullptr;
    }

    if (clip.frame_count <= 1 && !clip.loop) {
        return;
    }

    const uint32_t period = clip.fps > 0 ? (1000 / clip.fps) : 40;
    anim_timer_ = lv_timer_create(
        [](lv_timer_t* timer) {
            auto* self = static_cast<MachTimOledDisplay*>(lv_timer_get_user_data(timer));
            self->OnAnimTick();
        },
        period, this);
}

void MachTimOledDisplay::OnAnimTick() {
    if (active_clip_.frames == nullptr || active_clip_.frame_count == 0) {
        return;
    }

    DisplayLockGuard lock(this);
    frame_index_++;

    if (frame_index_ >= active_clip_.frame_count) {
        if (active_clip_.loop) {
            frame_index_ = 0;
        } else {
            frame_index_ = active_clip_.frame_count - 1;
            if (anim_timer_ != nullptr) {
                lv_timer_delete(anim_timer_);
                anim_timer_ = nullptr;
            }
            if (restore_after_blink_) {
                restore_after_blink_ = false;
                blinking_ = false;
                active_clip_ = emotion_clip_;
                frame_index_ = 0;
                DrawFrame(0);
                if (emotion_clip_.frame_count > 1 || emotion_clip_.loop) {
                    const uint32_t period = emotion_clip_.fps > 0 ? (1000 / emotion_clip_.fps) : 40;
                    anim_timer_ = lv_timer_create(
                        [](lv_timer_t* timer) {
                            auto* self = static_cast<MachTimOledDisplay*>(lv_timer_get_user_data(timer));
                            self->OnAnimTick();
                        },
                        period, this);
                }
            }
            return;
        }
    }

    DrawFrame(frame_index_);
}

void MachTimOledDisplay::OnBlinkTick() {
    /* Khi dang noi thi clip mieng map may da co nhay mat san, khong chen them. */
    if (blinking_ || talking_ || emotion_clip_.frame_count == 0) {
        return;
    }
    const MachTimEyeClip* blink = MachTimEyeClipBlinkQuick();
    if (blink == nullptr || blink->frame_count == 0) {
        return;
    }
    blinking_ = true;
    StartClip(*blink, true);
}

void MachTimOledDisplay::RestoreEmotionClip() {
    StartClip(emotion_clip_, false);
}

void MachTimOledDisplay::SetEmotion(const char* emotion) {
    const char* name = emotion != nullptr ? emotion : "staticstate";
    strncpy(emotion_name_, name, sizeof(emotion_name_) - 1);
    emotion_name_[sizeof(emotion_name_) - 1] = '\0';

    /* Cap nhat icon mat nho (font awesome) dung cho bo cuc wechat. */
    OledDisplay::SetEmotion(emotion_name_);

    emotion_clip_ = MachTimEyeClipForEmotion(emotion_name_);
    blinking_ = false;
    restore_after_blink_ = false;
    /* Dang noi thi giu clip mieng map may, chi nho cam xuc de dung lai sau. */
    if (!talking_) {
        StartClip(emotion_clip_, false);
    }
    ApplyLayout();
    ESP_LOGI(TAG, "Eyes [%s]: %s (frames=%u fps=%u)",
             MachTimEyeStyleName(MachTimEyeStyleGet()), emotion_name_,
             emotion_clip_.frame_count, emotion_clip_.fps);
}

void MachTimOledDisplay::ReloadEyeStyle() {
    SetEmotion(emotion_name_);
}

void MachTimOledDisplay::SetStatus(const char* status) {
    LvglDisplay::SetStatus(status);

    /* Trang thai la hook duy nhat cho biet thiet bi dang noi ma khong phai sua
       Application, vi kDeviceStateSpeaking khong goi SetEmotion. */
    const bool speaking = status != nullptr && strcmp(status, Lang::Strings::SPEAKING) == 0;
    if (speaking == talking_) {
        return;
    }
    talking_ = speaking;

    blinking_ = false;
    restore_after_blink_ = false;
    if (!TextMode()) {
        StartClip(speaking ? MachTimEyeClipTalking() : emotion_clip_, false);
    }
    ApplyLayout();
    ESP_LOGI(TAG, "Eyes %s (%s)", speaking ? "talking" : "idle/listening",
             MachTimFaceLayoutName(layout_));
}

void MachTimOledDisplay::SetChatMessage(const char* role, const char* content) {
    chat_role_ = role != nullptr ? role : "";
    chat_content_ = content != nullptr ? content : "";

    /* Che do mat: khong ve text nua vi mat che kin, do lai CPU cho animation. */
    if (layout_ == MachTimFaceLayout::kWechat) {
        OledDisplay::SetChatMessage(role, content);
    }
    ApplyLayout();
}

void MachTimOledDisplay::SetMediaOverlayActive(bool active) {
    OledDisplay::SetMediaOverlayActive(active);

    {
        DisplayLockGuard lock(this);
        if (eye_container_ != nullptr && active) {
            lv_obj_add_flag(eye_container_, LV_OBJ_FLAG_HIDDEN);
            if (anim_timer_ != nullptr) {
                lv_timer_pause(anim_timer_);
            }
            if (blink_timer_ != nullptr) {
                lv_timer_pause(blink_timer_);
            }
        }
    }

    if (!active) {
        if (video_active_) {
            DisplayLockGuard lock(this);
            if (video_canvas_ != nullptr) {
                lv_obj_move_foreground(video_canvas_);
            }
            return;
        }
        ApplyLayout();
        DisplayLockGuard lock(this);
        if (anim_timer_ != nullptr) {
            lv_timer_resume(anim_timer_);
        }
        if (blink_timer_ != nullptr) {
            lv_timer_resume(blink_timer_);
        }
    }
}

void MachTimOledDisplay::ShowVideoFrame(const uint8_t* data, size_t len) {
    if (data == nullptr || len < kVideoFrameBytes) {
        return;
    }
    DisplayLockGuard lock(this);
    if (video_canvas_ == nullptr) {
        const size_t buf_size = LV_DRAW_BUF_SIZE(kVideoW, kVideoH, LV_COLOR_FORMAT_I1);
        video_buffer_ = heap_caps_malloc(buf_size, MALLOC_CAP_8BIT | MALLOC_CAP_INTERNAL);
        if (video_buffer_ == nullptr) {
            ESP_LOGE(TAG, "Failed to allocate video canvas buffer");
            return;
        }
        memset(video_buffer_, 0, buf_size);

        // Put video_canvas_ on lv_layer_top() so FFT music spectrum & status bar NEVER draw over video
        video_canvas_ = lv_canvas_create(lv_layer_top());
        lv_canvas_set_buffer(video_canvas_, video_buffer_, kVideoW, kVideoH, LV_COLOR_FORMAT_I1);
        lv_obj_set_size(video_canvas_, kVideoW, kVideoH);
        lv_obj_set_pos(video_canvas_, 0, 0);
        // On SSD1306 OledDisplay: white = dark pixel (OFF), black = lit pixel (ON)
        lv_canvas_set_palette(video_canvas_, 0, lv_color_to_32(lv_color_white(), LV_OPA_COVER));
        lv_canvas_set_palette(video_canvas_, 1, lv_color_to_32(lv_color_black(), LV_OPA_COVER));
    }

    if (!video_active_) {
        video_active_ = true;
        if (anim_timer_ != nullptr) {
            lv_timer_pause(anim_timer_);
        }
        if (blink_timer_ != nullptr) {
            lv_timer_pause(blink_timer_);
        }
        if (clock_timer_ != nullptr) {
            lv_timer_pause(clock_timer_);
        }
        lv_obj_remove_flag(video_canvas_, LV_OBJ_FLAG_HIDDEN);
    }

    lv_obj_move_foreground(video_canvas_);
    uint8_t* dst = static_cast<uint8_t*>(video_buffer_) + 8;  // skip I1 palette
    memcpy(dst, data, kVideoFrameBytes);
    lv_obj_invalidate(video_canvas_);
}

void MachTimOledDisplay::StopVideo() {
    if (!video_active_) {
        return;
    }
    {
        DisplayLockGuard lock(this);
        video_active_ = false;
        if (video_canvas_ != nullptr) {
            lv_obj_add_flag(video_canvas_, LV_OBJ_FLAG_HIDDEN);
        }
        if (anim_timer_ != nullptr) {
            lv_timer_resume(anim_timer_);
        }
        if (blink_timer_ != nullptr) {
            lv_timer_resume(blink_timer_);
        }
    }
    ApplyLayout();
}

void MachTimOledDisplay::SetClockStyle(MachTimClockStyle style) {
    clock_style_ = style;
    layout_ = MachTimFaceLayout::kClock;
    {
        DisplayLockGuard lock(this);
        CreateClockOverlay();
        ApplyClockStyleWidgets();
        UpdateClockTick();
    }
    ApplyLayout();
}

void MachTimOledDisplay::CreateClockOverlay() {
    if (clock_container_ != nullptr) {
        return;
    }
    // Full-screen 128x64 at (0, 0) covering top status bar to prevent duplicate clock
    clock_container_ = lv_obj_create(lv_screen_active());
    lv_obj_set_size(clock_container_, kVideoW, kVideoH);
    lv_obj_set_pos(clock_container_, 0, 0);
    lv_obj_set_style_bg_color(clock_container_, lv_color_white(), 0);
    lv_obj_set_style_bg_opa(clock_container_, LV_OPA_COVER, 0);
    lv_obj_set_style_border_width(clock_container_, 0, 0);
    lv_obj_set_style_pad_all(clock_container_, 0, 0);
    lv_obj_set_style_radius(clock_container_, 0, 0);
    lv_obj_clear_flag(clock_container_, LV_OBJ_FLAG_SCROLLABLE);

    clock_extra_obj_ = lv_obj_create(clock_container_);
    lv_obj_set_style_bg_color(clock_extra_obj_, lv_color_white(), 0);
    lv_obj_set_style_bg_opa(clock_extra_obj_, LV_OPA_TRANSP, 0);
    lv_obj_set_style_border_color(clock_extra_obj_, lv_color_black(), 0);
    lv_obj_set_style_border_width(clock_extra_obj_, 1, 0);
    lv_obj_set_style_pad_all(clock_extra_obj_, 0, 0);
    lv_obj_clear_flag(clock_extra_obj_, LV_OBJ_FLAG_SCROLLABLE);
    lv_obj_add_flag(clock_extra_obj_, LV_OBJ_FLAG_HIDDEN);

    clock_extra_obj2_ = lv_obj_create(clock_container_);
    lv_obj_set_style_bg_color(clock_extra_obj2_, lv_color_white(), 0);
    lv_obj_set_style_bg_opa(clock_extra_obj2_, LV_OPA_TRANSP, 0);
    lv_obj_set_style_border_color(clock_extra_obj2_, lv_color_black(), 0);
    lv_obj_set_style_border_width(clock_extra_obj2_, 1, 0);
    lv_obj_set_style_pad_all(clock_extra_obj2_, 0, 0);
    lv_obj_clear_flag(clock_extra_obj2_, LV_OBJ_FLAG_SCROLLABLE);
    lv_obj_add_flag(clock_extra_obj2_, LV_OBJ_FLAG_HIDDEN);

    clock_sec_bar_ = lv_bar_create(clock_container_);
    lv_bar_set_range(clock_sec_bar_, 0, 59);
    lv_obj_set_size(clock_sec_bar_, 112, 3);
    lv_obj_set_style_bg_color(clock_sec_bar_, lv_color_white(), LV_PART_MAIN);
    lv_obj_set_style_bg_opa(clock_sec_bar_, LV_OPA_COVER, LV_PART_MAIN);
    lv_obj_set_style_border_color(clock_sec_bar_, lv_color_black(), LV_PART_MAIN);
    lv_obj_set_style_border_width(clock_sec_bar_, 1, LV_PART_MAIN);
    lv_obj_set_style_radius(clock_sec_bar_, 0, LV_PART_MAIN);
    lv_obj_set_style_pad_all(clock_sec_bar_, 0, LV_PART_MAIN);
    lv_obj_set_style_bg_color(clock_sec_bar_, lv_color_black(), LV_PART_INDICATOR);
    lv_obj_set_style_bg_opa(clock_sec_bar_, LV_OPA_COVER, LV_PART_INDICATOR);
    lv_obj_set_style_radius(clock_sec_bar_, 0, LV_PART_INDICATOR);
    lv_obj_add_flag(clock_sec_bar_, LV_OBJ_FLAG_HIDDEN);

    clock_time_label_ = lv_label_create(clock_container_);
    lv_obj_set_style_text_color(clock_time_label_, lv_color_black(), 0);
    lv_label_set_text(clock_time_label_, "--:--");

    clock_time_label2_ = lv_label_create(clock_container_);
    lv_obj_set_style_text_color(clock_time_label2_, lv_color_black(), 0);
    lv_label_set_text(clock_time_label2_, "");
    lv_obj_add_flag(clock_time_label2_, LV_OBJ_FLAG_HIDDEN);

    clock_colon_label_ = lv_label_create(clock_container_);
    lv_obj_set_style_text_color(clock_colon_label_, lv_color_black(), 0);
    lv_obj_set_style_text_font(clock_colon_label_, &lv_font_montserrat_28, 0);
    lv_label_set_text(clock_colon_label_, ":");
    lv_obj_add_flag(clock_colon_label_, LV_OBJ_FLAG_HIDDEN);

    clock_date_label_ = lv_label_create(clock_container_);
    lv_obj_set_style_text_color(clock_date_label_, lv_color_black(), 0);
    lv_label_set_text(clock_date_label_, "");

    // Analog 56x56 1-bit dial canvas (392 bytes) — uses full 64px OLED height cleanly
    constexpr int kDialSize = 56;
    const size_t dial_bytes = LV_DRAW_BUF_SIZE(kDialSize, kDialSize, LV_COLOR_FORMAT_I1);
    analog_buffer_ = heap_caps_malloc(dial_bytes, MALLOC_CAP_8BIT | MALLOC_CAP_INTERNAL);
    if (analog_buffer_ != nullptr) {
        memset(analog_buffer_, 0, dial_bytes);
        analog_canvas_ = lv_canvas_create(clock_container_);
        lv_canvas_set_buffer(analog_canvas_, analog_buffer_, kDialSize, kDialSize, LV_COLOR_FORMAT_I1);
        lv_obj_set_size(analog_canvas_, kDialSize, kDialSize);
        lv_obj_set_pos(analog_canvas_, 4, 4);
        lv_canvas_set_palette(analog_canvas_, 0, lv_color_to_32(lv_color_white(), LV_OPA_COVER));
        lv_canvas_set_palette(analog_canvas_, 1, lv_color_to_32(lv_color_black(), LV_OPA_COVER));
        lv_obj_add_flag(analog_canvas_, LV_OBJ_FLAG_HIDDEN);
    }

    ApplyClockStyleWidgets();

    clock_timer_ = lv_timer_create(
        [](lv_timer_t* t) {
            auto* self = static_cast<MachTimOledDisplay*>(lv_timer_get_user_data(t));
            if (self) self->UpdateClockTick();
        },
        1000, this);
}

void MachTimOledDisplay::ApplyClockStyleWidgets() {
    if (clock_time_label_ == nullptr || clock_date_label_ == nullptr) return;
    if (clock_extra_obj_) lv_obj_add_flag(clock_extra_obj_, LV_OBJ_FLAG_HIDDEN);
    if (clock_extra_obj2_) lv_obj_add_flag(clock_extra_obj2_, LV_OBJ_FLAG_HIDDEN);
    if (clock_sec_bar_) lv_obj_add_flag(clock_sec_bar_, LV_OBJ_FLAG_HIDDEN);
    if (clock_time_label2_) lv_obj_add_flag(clock_time_label2_, LV_OBJ_FLAG_HIDDEN);
    if (clock_colon_label_) lv_obj_add_flag(clock_colon_label_, LV_OBJ_FLAG_HIDDEN);
    if (analog_canvas_) lv_obj_add_flag(analog_canvas_, LV_OBJ_FLAG_HIDDEN);

    switch (clock_style_) {
        case MachTimClockStyle::kMinimal:
            // Fixed-width centered container prevents horizontal jitter when seconds change
            lv_obj_set_style_text_font(clock_time_label_, &lv_font_montserrat_20, 0);
            lv_obj_set_width(clock_time_label_, 116);
            lv_obj_set_style_text_align(clock_time_label_, LV_TEXT_ALIGN_CENTER, 0);
            lv_obj_align(clock_time_label_, LV_ALIGN_TOP_MID, 0, 8);
            if (clock_extra_obj_) {
                lv_obj_set_size(clock_extra_obj_, 96, 1);
                lv_obj_set_style_radius(clock_extra_obj_, 0, 0);
                lv_obj_align(clock_extra_obj_, LV_ALIGN_CENTER, 0, 3);
                lv_obj_remove_flag(clock_extra_obj_, LV_OBJ_FLAG_HIDDEN);
            }
            lv_obj_set_style_text_font(clock_date_label_, &lv_font_montserrat_14, 0);
            lv_obj_set_width(clock_date_label_, 120);
            lv_obj_set_style_text_align(clock_date_label_, LV_TEXT_ALIGN_CENTER, 0);
            lv_obj_align(clock_date_label_, LV_ALIGN_BOTTOM_MID, 0, -7);
            break;

        case MachTimClockStyle::kAnalog:
            if (analog_canvas_) lv_obj_remove_flag(analog_canvas_, LV_OBJ_FLAG_HIDDEN);
            lv_obj_set_style_text_font(clock_time_label_, &lv_font_montserrat_20, 0);
            lv_obj_set_width(clock_time_label_, 62);
            lv_obj_set_style_text_align(clock_time_label_, LV_TEXT_ALIGN_RIGHT, 0);
            lv_obj_align(clock_time_label_, LV_ALIGN_TOP_RIGHT, -3, 11);
            lv_obj_set_style_text_font(clock_date_label_, &lv_font_montserrat_14, 0);
            lv_obj_set_width(clock_date_label_, 62);
            lv_obj_set_style_text_align(clock_date_label_, LV_TEXT_ALIGN_RIGHT, 0);
            lv_obj_align(clock_date_label_, LV_ALIGN_BOTTOM_RIGHT, -3, -11);
            break;

        case MachTimClockStyle::kDesk:
            // Flip-clock dual rounded cards: [HH] : [MM] + bottom date/seconds row
            // Use explicit LV_ALIGN_TOP_LEFT so previous TOP_MID/CENTER alignment never leaks!
            // Symmetry: 8px + 50px [HH] + 12px [:] + 50px [MM] + 8px = 128px
            if (clock_extra_obj_) {
                lv_obj_set_size(clock_extra_obj_, 50, 38);
                lv_obj_set_style_radius(clock_extra_obj_, 6, 0);
                lv_obj_align(clock_extra_obj_, LV_ALIGN_TOP_LEFT, 8, 3);
                lv_obj_remove_flag(clock_extra_obj_, LV_OBJ_FLAG_HIDDEN);
            }
            if (clock_extra_obj2_) {
                lv_obj_set_size(clock_extra_obj2_, 50, 38);
                lv_obj_set_style_radius(clock_extra_obj2_, 6, 0);
                lv_obj_align(clock_extra_obj2_, LV_ALIGN_TOP_LEFT, 70, 3);
                lv_obj_remove_flag(clock_extra_obj2_, LV_OBJ_FLAG_HIDDEN);
            }
            lv_obj_set_style_text_font(clock_time_label_, &lv_font_montserrat_28, 0);
            lv_obj_set_width(clock_time_label_, 50);
            lv_obj_set_style_text_align(clock_time_label_, LV_TEXT_ALIGN_CENTER, 0);
            lv_obj_align(clock_time_label_, LV_ALIGN_TOP_LEFT, 8, 8);

            if (clock_time_label2_) {
                lv_obj_set_style_text_font(clock_time_label2_, &lv_font_montserrat_28, 0);
                lv_obj_set_width(clock_time_label2_, 50);
                lv_obj_set_style_text_align(clock_time_label2_, LV_TEXT_ALIGN_CENTER, 0);
                lv_obj_align(clock_time_label2_, LV_ALIGN_TOP_LEFT, 70, 8);
                lv_obj_remove_flag(clock_time_label2_, LV_OBJ_FLAG_HIDDEN);
            }
            if (clock_colon_label_) {
                lv_obj_set_width(clock_colon_label_, 12);
                lv_obj_set_style_text_align(clock_colon_label_, LV_TEXT_ALIGN_CENTER, 0);
                lv_obj_align(clock_colon_label_, LV_ALIGN_TOP_LEFT, 58, 6);
                lv_obj_remove_flag(clock_colon_label_, LV_OBJ_FLAG_HIDDEN);
            }
            lv_obj_set_style_text_font(clock_date_label_, &lv_font_montserrat_14, 0);
            lv_obj_set_width(clock_date_label_, 124);
            lv_obj_set_style_text_align(clock_date_label_, LV_TEXT_ALIGN_CENTER, 0);
            lv_obj_align(clock_date_label_, LV_ALIGN_BOTTOM_MID, 0, -4);
            break;

        case MachTimClockStyle::kDigital:
        default:
            lv_obj_set_style_text_font(clock_time_label_, &lv_font_montserrat_28, 0);
            lv_obj_set_width(clock_time_label_, 120);
            lv_obj_set_style_text_align(clock_time_label_, LV_TEXT_ALIGN_CENTER, 0);
            lv_obj_align(clock_time_label_, LV_ALIGN_TOP_MID, 0, 4);
            if (clock_sec_bar_) {
                lv_obj_align(clock_sec_bar_, LV_ALIGN_CENTER, 0, 8);
                lv_obj_remove_flag(clock_sec_bar_, LV_OBJ_FLAG_HIDDEN);
            }
            lv_obj_set_style_text_font(clock_date_label_, &lv_font_montserrat_14, 0);
            lv_obj_set_width(clock_date_label_, 120);
            lv_obj_set_style_text_align(clock_date_label_, LV_TEXT_ALIGN_CENTER, 0);
            lv_obj_align(clock_date_label_, LV_ALIGN_BOTTOM_MID, 0, -4);
            break;
    }
}

void MachTimOledDisplay::DrawAnalogDial(int hour, int minute, int second) {
    if (analog_canvas_ == nullptr || analog_buffer_ == nullptr) return;
    constexpr int kS = 56;
    constexpr int kStride = (kS + 7) / 8;  // 7 bytes/row
    uint8_t* px = static_cast<uint8_t*>(analog_buffer_) + 8;
    memset(px, 0, kStride * kS);

    auto set_pt = [&](int x, int y) {
        if (x >= 0 && x < kS && y >= 0 && y < kS) {
            px[y * kStride + (x >> 3)] |= (0x80 >> (x & 7));
        }
    };
    auto set_dot = [&](int x, int y, int r_px) {
        for (int dy = -r_px; dy <= r_px; ++dy) {
            for (int dx = -r_px; dx <= r_px; ++dx) {
                if (dx * dx + dy * dy <= r_px * r_px) set_pt(x + dx, y + dy);
            }
        }
    };
    auto draw_line = [&](int x0, int y0, int x1, int y1, int thickness) {
        int dx = abs(x1 - x0), sx = x0 < x1 ? 1 : -1;
        int dy = -abs(y1 - y0), sy = y0 < y1 ? 1 : -1;
        int err = dx + dy;
        while (true) {
            if (thickness <= 1) {
                set_pt(x0, y0);
            } else if (thickness == 2) {
                set_pt(x0, y0); set_pt(x0 + 1, y0); set_pt(x0, y0 + 1);
            } else {
                set_dot(x0, y0, 1);
            }
            if (x0 == x1 && y0 == y1) break;
            int e2 = 2 * err;
            if (e2 >= dy) { err += dy; x0 += sx; }
            if (e2 <= dx) { err += dx; y0 += sy; }
        }
    };

    const int cx = 27, cy = 27, r = 26;
    // Crisp outer bezel
    for (int a = 0; a < 120; ++a) {
        float rad = a * (3.1415926f / 60.0f);
        set_pt(cx + static_cast<int>(roundf(cosf(rad) * r)), cy + static_cast<int>(roundf(sinf(rad) * r)));
    }
    // 12 hour markers: bold 2px at 12/3/6/9, crisp 1px at others
    for (int h = 0; h < 12; ++h) {
        float rad = (h * 30.0f - 90.0f) * (3.1415926f / 180.0f);
        bool major = (h % 3 == 0);
        int len = major ? 5 : 2;
        draw_line(cx + static_cast<int>(roundf(cosf(rad) * (r - len))),
                  cy + static_cast<int>(roundf(sinf(rad) * (r - len))),
                  cx + static_cast<int>(roundf(cosf(rad) * (r - 1))),
                  cy + static_cast<int>(roundf(sinf(rad) * (r - 1))),
                  major ? 2 : 1);
    }
    // Hour hand (3px bold, short)
    float ha = (((hour % 12) + minute / 60.0f) * 30.0f - 90.0f) * (3.1415926f / 180.0f);
    draw_line(cx, cy, cx + static_cast<int>(roundf(cosf(ha) * 13)), cy + static_cast<int>(roundf(sinf(ha) * 13)), 3);
    // Minute hand (2px medium, long)
    float ma = ((minute + second / 60.0f) * 6.0f - 90.0f) * (3.1415926f / 180.0f);
    draw_line(cx, cy, cx + static_cast<int>(roundf(cosf(ma) * 19)), cy + static_cast<int>(roundf(sinf(ma) * 19)), 2);
    // Second hand (1px fine with 4px counterweight tail)
    float sa = (second * 6.0f - 90.0f) * (3.1415926f / 180.0f);
    draw_line(cx - static_cast<int>(roundf(cosf(sa) * 4)), cy - static_cast<int>(roundf(sinf(sa) * 4)),
              cx + static_cast<int>(roundf(cosf(sa) * 22)), cy + static_cast<int>(roundf(sinf(sa) * 22)), 1);
    // Bold center hub
    set_dot(cx, cy, 2);
    lv_obj_invalidate(analog_canvas_);
}

void MachTimOledDisplay::UpdateClockTick() {
    if (clock_time_label_ == nullptr || clock_date_label_ == nullptr) {
        return;
    }
    time_t now = time(nullptr);
    struct tm tm_info;
    localtime_r(&now, &tm_info);
    if (tm_info.tm_year + 1900 < 2024) {
        lv_label_set_text(clock_time_label_, "--:--");
        if (clock_time_label2_) lv_label_set_text(clock_time_label2_, "--");
        lv_label_set_text(clock_date_label_, "Cho gio...");
        return;
    }

    // Gentle 1px OLED burn-in pixel shift once per minute
    if (clock_container_ && tm_info.tm_min != clock_shift_min_) {
        clock_shift_min_ = tm_info.tm_min;
        int dx = (tm_info.tm_min & 1);
        int dy = ((tm_info.tm_min >> 1) & 1);
        lv_obj_set_pos(clock_container_, dx, dy);
    }

    static const char* kDays[] = {"CN", "T2", "T3", "T4", "T5", "T6", "T7"};
    const char* wd = (tm_info.tm_wday >= 0 && tm_info.tm_wday < 7) ? kDays[tm_info.tm_wday] : "";
    const char sep = (tm_info.tm_sec % 2 == 0) ? ':' : ' ';
    char time_buf[24];
    char time2_buf[12] = "";
    char date_buf[36];

    switch (clock_style_) {
        case MachTimClockStyle::kMinimal:
            snprintf(time_buf, sizeof(time_buf), "%02d:%02d:%02d", tm_info.tm_hour, tm_info.tm_min, tm_info.tm_sec);
            snprintf(date_buf, sizeof(date_buf), "%s  %02d/%02d/%04d", wd, tm_info.tm_mday,
                     tm_info.tm_mon + 1, tm_info.tm_year + 1900);
            break;
        case MachTimClockStyle::kAnalog:
            DrawAnalogDial(tm_info.tm_hour, tm_info.tm_min, tm_info.tm_sec);
            snprintf(time_buf, sizeof(time_buf), "%02d%c%02d", tm_info.tm_hour, sep, tm_info.tm_min);
            snprintf(date_buf, sizeof(date_buf), "%s %02d/%02d", wd, tm_info.tm_mday, tm_info.tm_mon + 1);
            break;
        case MachTimClockStyle::kDesk:
            snprintf(time_buf, sizeof(time_buf), "%02d", tm_info.tm_hour);
            snprintf(time2_buf, sizeof(time2_buf), "%02d", tm_info.tm_min);
            if (clock_colon_label_) lv_label_set_text(clock_colon_label_, sep == ':' ? ":" : " ");
            if (clock_time_label2_) lv_label_set_text(clock_time_label2_, time2_buf);
            snprintf(date_buf, sizeof(date_buf), "%s %02d/%02d  :%02d", wd, tm_info.tm_mday,
                     tm_info.tm_mon + 1, tm_info.tm_sec);
            break;
        case MachTimClockStyle::kDigital:
        default:
            snprintf(time_buf, sizeof(time_buf), "%02d%c%02d", tm_info.tm_hour, sep, tm_info.tm_min);
            snprintf(date_buf, sizeof(date_buf), "%s  %02d/%02d/%04d", wd, tm_info.tm_mday,
                     tm_info.tm_mon + 1, tm_info.tm_year + 1900);
            if (clock_sec_bar_) lv_bar_set_value(clock_sec_bar_, tm_info.tm_sec, LV_ANIM_OFF);
            break;
    }
    lv_label_set_text(clock_time_label_, time_buf);
    lv_label_set_text(clock_date_label_, date_buf);
}
