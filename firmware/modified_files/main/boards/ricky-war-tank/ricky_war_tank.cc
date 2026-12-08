#include <driver/i2c_master.h>
#include <esp_lcd_panel_io.h>
#include <esp_lcd_panel_ops.h>
#include <esp_lcd_panel_vendor.h>
#include <esp_log.h>
#include <freertos/FreeRTOS.h>
#include <freertos/task.h>
#include <wifi_station.h>

#include <stdexcept>
#include <string>

#include "application.h"
#include "button.h"
#include "codecs/no_audio_codec.h"
#include "config.h"
#include "power_manager.h"
#include "mach_tim_oled_display.h"
#include "led/single_led.h"
#include "mcp_server.h"
#include "system_reset.h"
#include "websocket_control_server.h"
#include "wifi_board.h"
#include "settings.h"
#include <ssid_manager.h>
#include <wifi_station.h>
#include <esp_system.h>
#include <algorithm>
#include <cctype>
#include <cstring>
#include <lwip/sockets.h>
#include <thread>

#define TAG "RickyWarTank"

extern void InitializeTankController();

class RickyWarTank : public WifiBoard {
private:
    i2c_master_bus_handle_t display_i2c_bus_;
    Display* display_;
    MachTimOledDisplay* eye_display_ = nullptr;
    Button boot_button_;
    WebSocketControlServer* ws_control_server_;
    PowerManager* power_manager_ = nullptr;
    esp_lcd_panel_io_handle_t panel_io_ = nullptr;
    esp_lcd_panel_handle_t panel_ = nullptr;

    void InitializeDisplayI2c() {
        i2c_master_bus_config_t bus_config = {
            .i2c_port = (i2c_port_t)0,
            .sda_io_num = DISPLAY_SDA_PIN,
            .scl_io_num = DISPLAY_SCL_PIN,
            .clk_source = I2C_CLK_SRC_DEFAULT,
            .glitch_ignore_cnt = 7,
            .intr_priority = 0,
            .trans_queue_depth = 0,
            .flags = {
                .enable_internal_pullup = 1,
            },
        };
        ESP_ERROR_CHECK(i2c_new_master_bus(&bus_config, &display_i2c_bus_));
    }

    bool TryInitSsd1306(uint8_t dev_addr) {
        esp_lcd_panel_io_i2c_config_t io_config = {
            .dev_addr = dev_addr,
            .on_color_trans_done = nullptr,
            .user_ctx = nullptr,
            .control_phase_bytes = 1,
            .dc_bit_offset = 6,
            .lcd_cmd_bits = 8,
            .lcd_param_bits = 8,
            .flags = {
                .dc_low_on_data = 0,
                .disable_control_phase = 0,
            },
            .scl_speed_hz = 400 * 1000,
        };

        if (esp_lcd_new_panel_io_i2c_v2(display_i2c_bus_, &io_config, &panel_io_) != ESP_OK) {
            return false;
        }

        esp_lcd_panel_dev_config_t panel_config = {};
        panel_config.reset_gpio_num = -1;
        panel_config.bits_per_pixel = 1;

        esp_lcd_panel_ssd1306_config_t ssd1306_config = {
            .height = static_cast<uint8_t>(DISPLAY_HEIGHT),
        };
        panel_config.vendor_config = &ssd1306_config;

        if (esp_lcd_new_panel_ssd1306(panel_io_, &panel_config, &panel_) != ESP_OK) {
            esp_lcd_panel_io_del(panel_io_);
            panel_io_ = nullptr;
            return false;
        }

        if (esp_lcd_panel_reset(panel_) != ESP_OK || esp_lcd_panel_init(panel_) != ESP_OK) {
            esp_lcd_panel_del(panel_);
            esp_lcd_panel_io_del(panel_io_);
            panel_ = nullptr;
            panel_io_ = nullptr;
            return false;
        }

        ESP_LOGI(TAG, "SSD1306 OK at I2C addr 0x%02X", dev_addr);
        return true;
    }

    void InitializeSsd1306Display() {
        ESP_LOGI(TAG, "Install SSD1306 driver (SDA=%d SCL=%d)", DISPLAY_SDA_PIN, DISPLAY_SCL_PIN);
        if (!TryInitSsd1306(0x3C) && !TryInitSsd1306(0x3D)) {
            ESP_LOGE(TAG, "SSD1306 init failed (tried 0x3C and 0x3D)");
            display_ = new NoDisplay();
            return;
        }

        ESP_ERROR_CHECK(esp_lcd_panel_disp_on_off(panel_, true));
        eye_display_ = new MachTimOledDisplay(panel_io_, panel_, DISPLAY_WIDTH, DISPLAY_HEIGHT,
                                              DISPLAY_MIRROR_X, DISPLAY_MIRROR_Y);
        display_ = eye_display_;
    }

    void InitializeEyeStyleTools() {
        auto& mcp_server = McpServer::GetInstance();

        mcp_server.AddTool(
            "self.face.get_eye_style",
            "Cho biet bo mat dang dung: otto (mat goc) hoac pika (mat pika tron, de thuong).",
            PropertyList(),
            [](const PropertyList&) -> ReturnValue {
                return std::string(MachTimEyeStyleName(MachTimEyeStyleGet()));
            });

        mcp_server.AddTool(
            "self.face.set_eye_style",
            "Doi bo mat tren man hinh va luu vao NVS. style=otto (mat goc) hoac "
            "pika (mat tron de thuong, co nhay mat va mieng cuoi). Doi hieu luc ngay.",
            PropertyList({
                Property("style", kPropertyTypeString),
            }),
            [this](const PropertyList& properties) -> ReturnValue {
                std::string name = properties["style"].value<std::string>();
                MachTimEyeStyle style;
                if (!MachTimEyeStyleParse(name.c_str(), &style)) {
                    throw std::runtime_error("Bo mat khong hop le (dung otto hoac pika)");
                }
                if (!MachTimEyeStyleSet(style)) {
                    throw std::runtime_error("Khong luu duoc bo mat");
                }
                if (eye_display_ != nullptr) {
                    eye_display_->ReloadEyeStyle();
                }
                return std::string(MachTimEyeStyleName(style));
            });

        mcp_server.AddTool(
            "self.screen.get_display_mode",
            "Cho biet che do hien thi: face (khuon mat chiem het man hinh) hoac "
            "wechat (khi noi thi hien text va icon mat nho).",
            PropertyList(),
            [this](const PropertyList&) -> ReturnValue {
                if (eye_display_ == nullptr) {
                    throw std::runtime_error("Man hinh chua san sang");
                }
                return std::string(MachTimFaceLayoutName(eye_display_->GetLayout()));
            });

        mcp_server.AddTool(
            "self.screen.set_display_mode",
            "Doi che do hien thi va luu vao NVS. mode=face (khuon mat toan man), "
            "wechat (dang noi hien chu kem icon mat nho), hoac clock (mat dong ho de ban).",
            PropertyList({
                Property("mode", kPropertyTypeString),
            }),
            [this](const PropertyList& properties) -> ReturnValue {
                if (eye_display_ == nullptr) {
                    throw std::runtime_error("Man hinh chua san sang");
                }
                std::string name = properties["mode"].value<std::string>();
                MachTimFaceLayout layout;
                if (!MachTimFaceLayoutParse(name.c_str(), &layout)) {
                    throw std::runtime_error("Che do khong hop le (dung face hoac wechat)");
                }
                eye_display_->SetLayout(layout);
                return std::string(MachTimFaceLayoutName(layout));
            });

        // Voice-controlled Wi-Fi management tools
        mcp_server.AddTool(
            "self.wifi.list_saved",
            "Liet ke Wi-Fi dang ket noi, dia chi IP trang quan ly (/wifi) va danh sach tat ca mang Wi-Fi da luu trong robot.",
            PropertyList(),
            [](const PropertyList&) -> ReturnValue {
                auto& wifi = WifiStation::GetInstance();
                auto& sm = SsidManager::GetInstance();
                std::string res = "Dang ket noi: " + wifi.GetSsid() +
                                  " (IP: " + wifi.GetIpAddress() +
                                  ", trang quan ly: http://" + wifi.GetIpAddress() + "/wifi). Wi-Fi da luu: ";
                const auto& list = sm.GetSsidList();
                for (size_t i = 0; i < list.size(); ++i) {
                    if (i > 0) res += ", ";
                    res += list[i].ssid;
                }
                return res;
            });

        mcp_server.AddTool(
            "self.wifi.switch",
            "Chuyen robot sang mot mang Wi-Fi da luu theo ten (vi du: Yuta hoac Mi 10S) va khoi dong lai de ket noi ngay.",
            PropertyList({
                Property("ssid", kPropertyTypeString),
            }),
            [](const PropertyList& properties) -> ReturnValue {
                std::string target = properties["ssid"].value<std::string>();
                auto to_lower = [](std::string s) {
                    std::transform(s.begin(), s.end(), s.begin(),
                                   [](unsigned char c) { return std::tolower(c); });
                    return s;
                };
                std::string target_l = to_lower(target);
                auto& sm = SsidManager::GetInstance();
                const auto& list = sm.GetSsidList();
                int found = -1;
                for (size_t i = 0; i < list.size(); ++i) {
                    std::string cur_l = to_lower(list[i].ssid);
                    if (cur_l == target_l || cur_l.find(target_l) != std::string::npos ||
                        target_l.find(cur_l) != std::string::npos) {
                        found = static_cast<int>(i);
                        break;
                    }
                }
                if (found < 0) {
                    throw std::runtime_error("Khong tim thay Wi-Fi da luu ten: " + target);
                }
                std::string matched_ssid = list[found].ssid;
                sm.SetDefaultSsid(found);
                std::thread([]() {
                    vTaskDelay(pdMS_TO_TICKS(1800));
                    esp_restart();
                }).detach();
                return std::string("Da chon Wi-Fi ") + matched_ssid + ". Robot dang khoi dong lai de ket noi.";
            });

        mcp_server.AddTool(
            "self.wifi.open_config_portal",
            "Mo ngay che do phat Wi-Fi cau hinh (Xiaozhi-XXXX / 192.168.4.1) de them mang Wi-Fi moi ma khong can bam nut.",
            PropertyList(),
            [](const PropertyList&) -> ReturnValue {
                Settings settings("wifi", true);
                settings.SetInt("force_ap", 1);
                std::thread([]() {
                    vTaskDelay(pdMS_TO_TICKS(1800));
                    esp_restart();
                }).detach();
                return std::string("Dang mo che do cai dat Wi-Fi Xiaozhi-XXXX tai 192.168.4.1.");
            });
    }

    void InitializeButtons() {
        boot_button_.OnClick([this]() {
            auto& app = Application::GetInstance();
            if (app.GetDeviceState() == kDeviceStateStarting &&
                !WifiStation::GetInstance().IsConnected()) {
                ResetWifiConfiguration();
            }
            app.ToggleChatState();
        });
    }

    void InitializeWebSocketControlServer() {
        ws_control_server_ = new WebSocketControlServer();
        if (!ws_control_server_->Start(TANK_WEB_CONTROL_PORT)) {
            ESP_LOGE(TAG, "Failed to start HTTP control server");
            delete ws_control_server_;
            ws_control_server_ = nullptr;
        } else {
            ESP_LOGI(TAG, "Tank web control UI started on http://<ip>:%d", TANK_WEB_CONTROL_PORT);
        }
    }

    void StartNetwork() override {
        // Ensure phone hotspot "Mi 10S" is saved alongside home Wi-Fi for automatic fallback
        auto& ssid_manager = SsidManager::GetInstance();
        bool has_hotspot = false;
        for (const auto& item : ssid_manager.GetSsidList()) {
            if (item.ssid == "Mi 10S") {
                has_hotspot = true;
                break;
            }
        }
        if (!has_hotspot) {
            ssid_manager.AddSsid("Mi 10S", "12345678H");
            ESP_LOGI(TAG, "Added fallback hotspot SSID: Mi 10S");
        }
        WifiBoard::StartNetwork();
        // Keep Wi-Fi out of modem-sleep (WIFI_PS_NONE) for low-jitter voice UDP & instant wake-up
        WifiBoard::SetPowerSaveMode(false);
        // Start lightweight UDP 1-bit OLED live video receiver on port 8890
        StartVideoStreamServer();
        // Tank motors & HTTP control server disabled (no physical tank motors attached)
        ws_control_server_ = nullptr;
        ESP_LOGI(TAG, "Standalone voice mode: tank controller & :8081 server disabled");
    }

    void StartVideoStreamServer() {
        xTaskCreatePinnedToCore(
            [](void* arg) {
                auto* self = static_cast<RickyWarTank*>(arg);
                int sock = socket(AF_INET, SOCK_DGRAM, IPPROTO_IP);
                if (sock < 0) {
                    ESP_LOGE(TAG, "Video UDP socket create failed");
                    vTaskDelete(nullptr);
                    return;
                }
                struct timeval tv;
                tv.tv_sec = 5;
                tv.tv_usec = 0;
                setsockopt(sock, SOL_SOCKET, SO_RCVTIMEO, &tv, sizeof(tv));

                struct sockaddr_in addr = {};
                addr.sin_family = AF_INET;
                addr.sin_port = htons(8890);
                addr.sin_addr.s_addr = htonl(INADDR_ANY);
                if (bind(sock, reinterpret_cast<struct sockaddr*>(&addr), sizeof(addr)) < 0) {
                    ESP_LOGE(TAG, "Video UDP bind :8890 failed");
                    close(sock);
                    vTaskDelete(nullptr);
                    return;
                }
                ESP_LOGI(TAG, "OLED live video UDP receiver listening on :8890");

                uint8_t buf[1040];
                while (true) {
                    int n = recvfrom(sock, buf, sizeof(buf), 0, nullptr, nullptr);
                    if (n < 0) {
                        if (self->eye_display_ && self->eye_display_->IsVideoActive()) {
                            self->eye_display_->StopVideo();
                        }
                        continue;
                    }
                    if (!self->eye_display_) continue;
                    if (n >= 1028 && buf[0] == 'X' && buf[1] == 'Z' && buf[2] == 'V' && buf[3] == '1') {
                        self->eye_display_->ShowVideoFrame(buf + 4, 1024);
                    } else if (n >= 4 && buf[0] == 'X' && buf[1] == 'Z' && buf[2] == 'V' && buf[3] == '0') {
                        self->eye_display_->StopVideo();
                    }
                }
            },
            "oled_vid", 3584, this, 3, nullptr, 0);
    }

    void SetPowerSaveMode(bool enabled) override {
        (void)enabled;
        WifiBoard::SetPowerSaveMode(false);
    }

public:
    RickyWarTank() : boot_button_(BOOT_BUTTON_GPIO) {
        InitializeDisplayI2c();
        InitializeSsd1306Display();
        InitializeButtons();
        InitializeEyeStyleTools();
        (void)GetLed();  // Initialize WS2812 RGB LED and apply NVS enabled state (default OFF)
        ws_control_server_ = nullptr;
        ESP_LOGI(TAG, "Ricky War Tank board init, fw %s (eyes: %s)", RICKY_WAR_TANK_VERSION,
                 MachTimEyeStyleName(MachTimEyeStyleGet()));
    }

    virtual AudioCodec* GetAudioCodec() override {
        static NoAudioCodecSimplex audio_codec(AUDIO_INPUT_SAMPLE_RATE, AUDIO_OUTPUT_SAMPLE_RATE,
                                               AUDIO_I2S_SPK_GPIO_BCLK, AUDIO_I2S_SPK_GPIO_LRCK,
                                               AUDIO_I2S_SPK_GPIO_DOUT, AUDIO_I2S_MIC_GPIO_SCK,
                                               AUDIO_I2S_MIC_GPIO_WS, AUDIO_I2S_MIC_GPIO_DIN);
        return &audio_codec;
    }

    virtual Display* GetDisplay() override { return display_; }

    virtual Led* GetLed() override {
        static SingleLed led(BUILTIN_LED_GPIO, ALT_LED_GPIO, false);
        return &led;
    }
};

DECLARE_BOARD(RickyWarTank);
