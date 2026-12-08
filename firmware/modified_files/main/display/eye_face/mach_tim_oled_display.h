#pragma once

#include <string>

#include "display/oled_display.h"
#include "mach_tim_eye_assets.h"

/** Bo cuc man hinh: mat toan man, wechat (text + icon nho), hoac dong ho de ban. */
enum class MachTimFaceLayout {
    kFullFace = 0,
    kWechat = 1,
    kClock = 2,
};

enum class MachTimClockStyle {
    kDigital = 0,  // So lon HH:MM + ngay/giay
    kMinimal = 1,  // Toi gian HH:MM:SS + ke ngang + DD/MM/YYYY
    kAnalog = 2,   // Mat kim tron 44x44 ben trai + HH:MM ben phai
    kDesk = 3,     // De ban: HH:MM lon ben trai + khung giay/ngay ben phai
};

const char* MachTimFaceLayoutName(MachTimFaceLayout layout);
bool MachTimFaceLayoutParse(const char* name, MachTimFaceLayout* out);
const char* MachTimClockStyleName(MachTimClockStyle style);
bool MachTimClockStyleParse(const char* name, MachTimClockStyle* out);

/**
 * OLED 0.96" MachTim Otto — mắt esp-hi (AAF → I1 bitmap animation).
 */
class MachTimOledDisplay : public OledDisplay {
public:
    MachTimOledDisplay(esp_lcd_panel_io_handle_t panel_io, esp_lcd_panel_handle_t panel, int width,
                       int height, bool mirror_x, bool mirror_y);
    virtual ~MachTimOledDisplay();

    virtual void SetEmotion(const char* emotion) override;
    virtual void SetStatus(const char* status) override;
    virtual void SetChatMessage(const char* role, const char* content) override;
    virtual void SetMediaOverlayActive(bool active) override;

    /** Ve lai clip theo bo mat dang chon — goi sau khi doi MachTimEyeStyle. */
    void ReloadEyeStyle();

    /** Doc/ghi bo cuc man hinh. Ghi se luu vao NVS va co hieu luc ngay. */
    MachTimFaceLayout GetLayout() const { return layout_; }
    void SetLayout(MachTimFaceLayout layout);

    virtual const char* GetEyeStyle() const override {
        return MachTimEyeStyleName(MachTimEyeStyleGet());
    }
    virtual bool SetEyeStyle(const char* name) override {
        MachTimEyeStyle style;
        if (!name || !MachTimEyeStyleParse(name, &style)) {
            return false;
        }
        if (!MachTimEyeStyleSet(style)) {
            return false;
        }
        ReloadEyeStyle();
        return true;
    }
    virtual const char* GetDisplayMode() const override {
        return MachTimFaceLayoutName(layout_);
    }
    virtual bool SetDisplayMode(const char* name) override {
        MachTimFaceLayout layout;
        if (!name || !MachTimFaceLayoutParse(name, &layout)) {
            return false;
        }
        SetLayout(layout);
        return true;
    }
    virtual const char* GetClockStyle() const override {
        return MachTimClockStyleName(clock_style_);
    }
    virtual bool SetClockStyle(const char* name) override {
        MachTimClockStyle style;
        if (!name || !MachTimClockStyleParse(name, &style)) {
            return false;
        }
        SetClockStyle(style);
        return true;
    }
    void SetClockStyle(MachTimClockStyle style);
    virtual int GetBrightness() const override { return brightness_pct_; }
    virtual bool SetBrightness(int percent) override;

    /** Hien thi 1 khung hinh video 128x64 don sac 1-bit (1024 byte, MSB-first, 1=sang). */
    void ShowVideoFrame(const uint8_t* data, size_t len);
    /** Tat che do chieu video va khoi phuc mat robot binh thuong. */
    void StopVideo();
    bool IsVideoActive() const { return video_active_; }

private:
    static constexpr int kFaceW = 128;
    static constexpr int kFaceH = 48;
    static constexpr int kFrameBytes = (kFaceW * kFaceH + 7) / 8;
    static constexpr int kVideoW = 128;
    static constexpr int kVideoH = 64;
    static constexpr int kVideoFrameBytes = (kVideoW * kVideoH + 7) / 8;
    static constexpr uint32_t kBlinkIntervalMs = 3500;
    static constexpr int kEyeScalePct = 80;  // LVGL scale: 256 = 100%
    static constexpr int kEyeScale = 256 * kEyeScalePct / 100;

    void SetupOttoFace();
    void CreateEyeCanvas();
    void CreateClockOverlay();
    void ApplyClockStyleWidgets();
    void DrawAnalogDial(int hour, int minute, int second);
    void UpdateClockTick();
    void LoadLayout();
    void ApplyBrightnessHardware(int percent);
    void ApplyLayout();
    /** true khi phai an mat de nhuong cho text kieu wechat. */
    bool TextMode() const { return layout_ == MachTimFaceLayout::kWechat && talking_; }
    void StartClip(const MachTimEyeClip& clip, bool restore_after);
    void DrawFrame(uint8_t index);
    void OnAnimTick();
    void OnBlinkTick();
    void RestoreEmotionClip();

    lv_obj_t* eye_container_ = nullptr;
    lv_obj_t* eye_canvas_ = nullptr;
    void* canvas_buffer_ = nullptr;

    lv_obj_t* video_canvas_ = nullptr;
    void* video_buffer_ = nullptr;
    bool video_active_ = false;

    lv_obj_t* clock_container_ = nullptr;
    lv_obj_t* clock_time_label_ = nullptr;
    lv_obj_t* clock_time_label2_ = nullptr;
    lv_obj_t* clock_colon_label_ = nullptr;
    lv_obj_t* clock_date_label_ = nullptr;
    lv_obj_t* clock_extra_obj_ = nullptr;
    lv_obj_t* clock_extra_obj2_ = nullptr;
    lv_obj_t* clock_sec_bar_ = nullptr;
    lv_obj_t* analog_canvas_ = nullptr;
    void* analog_buffer_ = nullptr;
    lv_timer_t* clock_timer_ = nullptr;
    MachTimClockStyle clock_style_ = MachTimClockStyle::kDigital;
    int clock_shift_min_ = -1;
    int brightness_pct_ = 80;

    lv_timer_t* anim_timer_ = nullptr;
    lv_timer_t* blink_timer_ = nullptr;

    char emotion_name_[24] = "staticstate";
    MachTimFaceLayout layout_ = MachTimFaceLayout::kFullFace;
    /* Giu lai cau chat gan nhat de khi doi sang wechat co san noi dung. */
    std::string chat_role_;
    std::string chat_content_;
    MachTimEyeClip emotion_clip_{};
    MachTimEyeClip active_clip_{};
    uint8_t frame_index_ = 0;
    bool restore_after_blink_ = false;
    bool blinking_ = false;
    bool talking_ = false;
};
