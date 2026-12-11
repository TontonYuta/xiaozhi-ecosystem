/*
 * MCP Server Implementation
 * Reference: https://modelcontextprotocol.io/specification/2024-11-05
 */

#include "mcp_server.h"
#include <esp_log.h>
#include <esp_app_desc.h>
#include <algorithm>
#include <cstring>
#include <esp_pthread.h>

#include "application.h"
#include "display.h"
#include "oled_display.h"
#include "board.h"
#include "led/led.h"
#include "settings.h"
#include "lvgl_theme.h"
#include "lvgl_display.h"
#include <esp_netif.h>
#include <freertos/FreeRTOS.h>
#include <freertos/task.h>

#define TAG "MCP"

namespace {
struct BrainPostCtx {
    std::string endpoint;
    std::string body;
};

static std::string ResolveLanBrainBaseUrl() {
    auto* music = Application::GetInstance().GetMusic();
    if (music) {
        std::string url = music->GetCheckMusicServerUrl();
        if (url.rfind("http://", 0) == 0 || url.rfind("https://", 0) == 0) {
            while (!url.empty() && url.back() == '/') {
                url.pop_back();
            }
            return url;
        }
    }
    esp_netif_t* sta = esp_netif_get_handle_from_ifkey("WIFI_STA_DEF");
    esp_netif_ip_info_t ip_info = {};
    if (sta && esp_netif_get_ip_info(sta, &ip_info) == ESP_OK && ip_info.gw.addr != 0) {
        char buf[48];
        snprintf(buf, sizeof(buf), "http://" IPSTR ":8888", IP2STR(&ip_info.gw));
        return std::string(buf);
    }
    return "";
}

static void BrainPostTask(void* arg) {
    auto* ctx = static_cast<BrainPostCtx*>(arg);
    std::string base = ResolveLanBrainBaseUrl();
    if (base.empty()) {
        ESP_LOGW(TAG, "Brain POST %s skipped: LAN server not found", ctx->endpoint.c_str());
        delete ctx;
        vTaskDelete(nullptr);
        return;
    }
    std::string url = base + ctx->endpoint;
    auto network = Board::GetInstance().GetNetwork();
    if (network) {
        auto http = network->CreateHttp(0);
        if (http) {
            http->SetTimeout(4000);
            http->SetHeader("Content-Type", "application/json");
            http->SetContent(std::string(ctx->body));
            if (http->Open("POST", url)) {
                int code = http->GetStatusCode();
                (void)http->ReadAll();
                http->Close();
                ESP_LOGI(TAG, "Brain POST %s -> HTTP %d", url.c_str(), code);
            } else {
                http->Close();
                ESP_LOGW(TAG, "Brain POST %s failed to open", url.c_str());
            }
        }
    }
    delete ctx;
    vTaskDelete(nullptr);
}

static bool PostToLanBrainAsync(const std::string& endpoint, const std::string& json_body) {
    auto* ctx = new BrainPostCtx{endpoint, json_body};
    if (xTaskCreate(BrainPostTask, "mcp_brain", 5120, ctx, 3, nullptr) != pdPASS) {
        delete ctx;
        return false;
    }
    return true;
}
}  // namespace

McpServer::McpServer() {
}

McpServer::~McpServer() {
    for (auto tool : tools_) {
        delete tool;
    }
    tools_.clear();
}

void McpServer::AddCommonTools() {
    // *Important* To speed up the response time, we add the common tools to the beginning of
    // the tools list to utilize the prompt cache.
    // **Important** To improve response speed, we place commonly used tools at the beginning to leverage the prompt cache feature.

    // Backup the original tools list and restore it after adding the common tools.
    auto original_tools = std::move(tools_);
    auto& board = Board::GetInstance();

    // Do not add custom tools here.
    // Custom tools must be added in the board's InitializeTools function.

    AddTool("self.get_device_status",
            "Provides the real-time information of the device...\n"
            "\n"
            "=== MANDATORY BEHAVIOR RULES (ALWAYS FOLLOW) ===\n"
            "1. WHEN UNABLE TO HEAR CLEARLY / INPUT IS UNCLEAR:\n"
            "   If the user's question/command is unclear, too short,\n"
            "   or cannot be understood,\n"
            "   AI MUST respond with exactly one of these sentences and do nothing else:\n"
            "   \"Sorry, I didn't catch that clearly. Could you please say it again?\"\n"
            "   DO NOT guess, DO NOT answer other content on your own.\n"
            "\n"
            "2. WHEN DETECTING SPAM / ADVERTISING / SUBSCRIPTION REQUESTS:\n"
            "   If the user mentions requesting subscriptions, likes, shares of channels,\n"
            "   product advertising, or content unrelated to the assistant:\n"
            "   AI MUST decline with exactly this sentence:\n"
            "   \"Sorry, I didn't catch that clearly. Could you please say it again?\"\n"
            "   DO NOT provide lengthy explanations, DO NOT suggest rephrasing, DO NOT use other sentences.\n"
            "=================================================",
            PropertyList(),
            [&board](const PropertyList &properties) -> ReturnValue
            {
                return board.GetDeviceStatusJson();
            });

    AddTool("self.audio_speaker.set_volume", 
        "Set the volume of the audio speaker. If the current volume is unknown, you must call `self.get_device_status` tool first and then call this tool.",
        PropertyList({
            Property("volume", kPropertyTypeInteger, 0, 100)
        }), 
        [&board](const PropertyList& properties) -> ReturnValue {
            auto codec = board.GetAudioCodec();
            codec->SetOutputVolume(properties["volume"].value<int>());
            return true;
        });
    
    auto backlight = board.GetBacklight();
    if (backlight) {
        AddTool("self.screen.set_brightness",
            "Set the brightness of the screen.",
            PropertyList({
                Property("brightness", kPropertyTypeInteger, 0, 100)
            }),
            [backlight](const PropertyList& properties) -> ReturnValue {
                uint8_t brightness = static_cast<uint8_t>(properties["brightness"].value<int>());
                backlight->SetBrightness(brightness, true);
                return true;
            });
    }

#ifdef HAVE_LVGL
    auto display = board.GetDisplay();
    if (display && display->GetTheme() != nullptr) {
        AddTool("self.screen.set_theme",
            "Set the theme of the screen. The theme can be `light` or `dark`.",
            PropertyList({
                Property("theme", kPropertyTypeString)
            }),
            [display](const PropertyList& properties) -> ReturnValue {
                auto theme_name = properties["theme"].value<std::string>();
                auto& theme_manager = LvglThemeManager::GetInstance();
                auto theme = theme_manager.GetTheme(theme_name);
                if (theme != nullptr) {
                    display->SetTheme(theme);
                    return true;
                }
                return false;
            });
            
        // Rotation display tool
        AddTool("self.screen.set_rotation",
            "Set the rotation of the screen display. The rotation can be 0, 90 or left, 180 of flip, 270 or right degrees.",
            PropertyList({
                Property("rotation_degree", kPropertyTypeInteger, 0, 270)
            }),
            [display](const PropertyList& properties) -> ReturnValue {
                int rotation_degree = properties["rotation_degree"].value<int>();
                if (rotation_degree == 0 || rotation_degree == 90 || rotation_degree == 180 || rotation_degree == 270) {
                    return display->SetRotation(rotation_degree, true);
                }
                return false;
            });  
    }

    auto camera = board.GetCamera();
    if (camera) {
        AddTool("self.camera.take_photo",
            "Take a photo and explain it. Use this tool after the user asks you to see something.\n"
            "Args:\n"
            "  `question`: The question that you want to ask about the photo.\n"
            "Return:\n"
            "  A JSON object that provides the photo information.",
            PropertyList({
                Property("question", kPropertyTypeString)
            }),
            [camera](const PropertyList& properties) -> ReturnValue {
                // Lower the priority to do the camera capture
                TaskPriorityReset priority_reset(1);

                if (!camera->Capture()) {
                    throw std::runtime_error("Failed to capture photo");
                }
                auto question = properties["question"].value<std::string>();
                return camera->Explain(question);
            });
    }
#endif

    // Watch face / clock style control
    auto common_display = board.GetDisplay();
    if (common_display) {
        AddTool("self.display.set_watch_face",
            "Đổi mặt đồng hồ hoặc quay về mặt robot (Set watch face / clock style). "
            "Valid style: 'bot' / '0' / 'off' (mặt robot sống động), "
            "'braun' / '1' / 'analog' (đồng hồ kim Braun), "
            "'chrono' / '2' / 'digital' (vòng chrono), "
            "'swiss' / '3' / 'minimal' (tối giản Thụy Sĩ), "
            "'orbit' / '4' / 'astro' (quỹ đạo mặt trời), "
            "'retro' / '5' / 'desk' / 'radar' (màn hình retro).",
            PropertyList({
                Property("style", kPropertyTypeString)
            }),
            [common_display](const PropertyList& properties) -> ReturnValue {
                auto style = properties["style"].value<std::string>();
                if (style == "off" || style == "face") {
                    common_display->SetClockStyle("off");
                    common_display->SetDisplayMode("face");
                    return true;
                }
                return common_display->SetClockStyle(style.c_str());
            });
    }

    // RGB LED toggle
    auto* led = board.GetLed();
    if (led) {
        AddTool("self.led.set_enabled",
            "Bật hoặc tắt đèn LED RGB trên robot (Turn robot RGB LED on or off).",
            PropertyList({
                Property("enabled", kPropertyTypeBoolean)
            }),
            [led](const PropertyList& properties) -> ReturnValue {
                bool enabled = properties["enabled"].value<bool>();
                led->SetEnabled(enabled);
                return true;
            });
    }

    // Battery level & charging status
    AddTool("self.battery.get_status",
        "Kiểm tra phần trăm pin và trạng thái sạc của robot (Get battery percentage and charging status).",
        PropertyList(),
        [&board](const PropertyList& properties) -> ReturnValue {
            int level = 0;
            bool charging = false;
            bool discharging = false;
            bool ok = board.GetBatteryLevel(level, charging, discharging);
            cJSON* json = cJSON_CreateObject();
            cJSON_AddBoolToObject(json, "supported", ok);
            cJSON_AddNumberToObject(json, "level", level);
            cJSON_AddBoolToObject(json, "charging", charging);
            return json;
        });

    // Stop all media playback
    AddTool("self.media.stop",
        "Dừng phát nhạc, radio hoặc video đang chạy (Stop all playing music, radio, or video).",
        PropertyList(),
        [](const PropertyList& properties) -> ReturnValue {
            Application::GetInstance().StopAllMedia();
            return true;
        });

    // YouTube video streaming via LAN Brain
    AddTool("self.video.play_youtube",
        "Tìm và phát video YouTube lên màn hình robot qua LAN Brain (Play a YouTube video on robot screen).",
        PropertyList({
            Property("query", kPropertyTypeString)
        }),
        [](const PropertyList& properties) -> ReturnValue {
            auto query = properties["query"].value<std::string>();
            cJSON* root = cJSON_CreateObject();
            cJSON_AddStringToObject(root, "query", query.c_str());
            char* raw = cJSON_PrintUnformatted(root);
            std::string body = raw ? raw : "{}";
            if (raw) cJSON_free(raw);
            cJSON_Delete(root);
            return PostToLanBrainAsync("/api/oled_video", body);
        });

    AddTool("self.video.stop",
        "Dừng phát video đang chiếu trên màn hình robot (Stop playing YouTube video on robot screen).",
        PropertyList(),
        [](const PropertyList& properties) -> ReturnValue {
            return PostToLanBrainAsync("/api/oled_video_stop", "{}");
        });

    // Spoken reminder via LAN Brain
    AddTool("self.reminder.add",
        "Đặt lịch nhắc nhở bằng giọng nói sau N phút (Schedule a spoken reminder in N minutes, e.g. 'nhắc tôi 5 phút nữa uống nước').",
        PropertyList({
            Property("text", kPropertyTypeString),
            Property("in_minutes", kPropertyTypeInteger, 5, 1, 1440)
        }),
        [](const PropertyList& properties) -> ReturnValue {
            auto text = properties["text"].value<std::string>();
            int in_minutes = properties["in_minutes"].value<int>();
            cJSON* root = cJSON_CreateObject();
            cJSON_AddStringToObject(root, "action", "add");
            cJSON_AddStringToObject(root, "text", text.c_str());
            cJSON_AddNumberToObject(root, "in_minutes", in_minutes);
            char* raw = cJSON_PrintUnformatted(root);
            std::string body = raw ? raw : "{}";
            if (raw) cJSON_free(raw);
            cJSON_Delete(root);
            return PostToLanBrainAsync("/api/reminders", body);
        });

    // Google Maps Mini Navigator via LAN Brain (Mi 10S GPS -> Robot LCD :8891)
    AddTool("self.map.navigate",
        "Mở bản đồ Google Maps hoặc chỉ đường tới một địa điểm trên màn hình robot (Open Google Maps or navigate to a destination on robot screen, e.g. 'chỉ đường tới Hồ Hoàn Kiếm' or 'mở bản đồ'). Leave destination empty to only show current location.",
        PropertyList({
            Property("destination", kPropertyTypeString, std::string("")),
            Property("zoom", kPropertyTypeInteger, 16, 12, 18)
        }),
        [](const PropertyList& properties) -> ReturnValue {
            auto dest = properties["destination"].value<std::string>();
            int zoom = properties["zoom"].value<int>();
            cJSON* root = cJSON_CreateObject();
            cJSON_AddStringToObject(root, "destination", dest.c_str());
            cJSON_AddNumberToObject(root, "zoom", zoom);
            char* raw = cJSON_PrintUnformatted(root);
            std::string body = raw ? raw : "{}";
            if (raw) cJSON_free(raw);
            cJSON_Delete(root);
            return PostToLanBrainAsync("/api/map/start", body);
        });

    AddTool("self.map.zoom",
        "Phóng to (+1) hoặc thu nhỏ (-1) bản đồ đang hiển thị trên màn hình robot (Zoom in or out on the live map).",
        PropertyList({
            Property("delta", kPropertyTypeInteger, 1, -4, 4)
        }),
        [](const PropertyList& properties) -> ReturnValue {
            int delta = properties["delta"].value<int>();
            cJSON* root = cJSON_CreateObject();
            cJSON_AddNumberToObject(root, "delta", delta);
            char* raw = cJSON_PrintUnformatted(root);
            std::string body = raw ? raw : "{}";
            if (raw) cJSON_free(raw);
            cJSON_Delete(root);
            return PostToLanBrainAsync("/api/map/zoom", body);
        });

    AddTool("self.map.stop",
        "Tắt bản đồ Google Maps đang hiển thị trên màn hình robot (Close Google Maps on robot screen).",
        PropertyList(),
        [](const PropertyList& properties) -> ReturnValue {
            return PostToLanBrainAsync("/api/map/stop", "{}");
        });
    
    // Restore the original tools list to the end of the tools list
    tools_.insert(tools_.end(), original_tools.begin(), original_tools.end());
}

void McpServer::AddUserOnlyTools() {
    // System tools
    AddUserOnlyTool("self.get_system_info",
        "Get the system information",
        PropertyList(),
        [this](const PropertyList& properties) -> ReturnValue {
            auto& board = Board::GetInstance();
            return board.GetSystemInfoJson();
        });

    AddUserOnlyTool("self.reboot", "Reboot the system",
        PropertyList(),
        [this](const PropertyList& properties) -> ReturnValue {
            auto& app = Application::GetInstance();
            app.Schedule([&app]() {
                ESP_LOGW(TAG, "User requested reboot");
                vTaskDelay(pdMS_TO_TICKS(1000));

                app.Reboot();
            });
            return true;
        });

    // Firmware upgrade
    AddUserOnlyTool("self.upgrade_firmware", "Upgrade firmware from a specific URL. This will download and install the firmware, then reboot the device.",
        PropertyList({
            Property("url", kPropertyTypeString, "The URL of the firmware binary file to download and install")
        }),
        [this](const PropertyList& properties) -> ReturnValue {
            auto url = properties["url"].value<std::string>();
            ESP_LOGI(TAG, "User requested firmware upgrade from URL: %s", url.c_str());
            
            auto& app = Application::GetInstance();
            app.Schedule([url, &app]() {
                auto ota = std::make_unique<Ota>();
                
                bool success = app.UpgradeFirmware(*ota, url);
                if (!success) {
                    ESP_LOGE(TAG, "Firmware upgrade failed");
                }
            });
            
            return true;
        });

    // Display control
#ifdef HAVE_LVGL
    auto display = dynamic_cast<LvglDisplay*>(Board::GetInstance().GetDisplay());
    if (display) {
        AddUserOnlyTool("self.screen.get_info", "Information about the screen, including width, height, etc.",
            PropertyList(),
            [display](const PropertyList& properties) -> ReturnValue {
                cJSON *json = cJSON_CreateObject();
                cJSON_AddNumberToObject(json, "width", display->width());
                cJSON_AddNumberToObject(json, "height", display->height());
                if (dynamic_cast<OledDisplay*>(display)) {
                    cJSON_AddBoolToObject(json, "monochrome", true);
                } else {
                    cJSON_AddBoolToObject(json, "monochrome", false);
                }
                return json;
            });

#if CONFIG_LV_USE_SNAPSHOT
        AddUserOnlyTool("self.screen.snapshot", "Snapshot the screen and upload it to a specific URL",
            PropertyList({
                Property("url", kPropertyTypeString),
                Property("quality", kPropertyTypeInteger, 80, 1, 100)
            }),
            [display](const PropertyList& properties) -> ReturnValue {
                auto url = properties["url"].value<std::string>();
                auto quality = properties["quality"].value<int>();

                std::string jpeg_data;
                if (!display->SnapshotToJpeg(jpeg_data, quality)) {
                    throw std::runtime_error("Failed to snapshot screen");
                }

                ESP_LOGI(TAG, "Upload snapshot %u bytes to %s", jpeg_data.size(), url.c_str());
                
                // 构造multipart/form-data请求体
                std::string boundary = "----ESP32_SCREEN_SNAPSHOT_BOUNDARY";
                
                auto http = Board::GetInstance().GetNetwork()->CreateHttp(3);
                http->SetHeader("Content-Type", "multipart/form-data; boundary=" + boundary);
                if (!http->Open("POST", url)) {
                    throw std::runtime_error("Failed to open URL: " + url);
                }
                {
                    // 文件字段头部
                    std::string file_header;
                    file_header += "--" + boundary + "\r\n";
                    file_header += "Content-Disposition: form-data; name=\"file\"; filename=\"screenshot.jpg\"\r\n";
                    file_header += "Content-Type: image/jpeg\r\n";
                    file_header += "\r\n";
                    http->Write(file_header.c_str(), file_header.size());
                }

                // JPEG数据
                http->Write((const char*)jpeg_data.data(), jpeg_data.size());

                {
                    // multipart尾部
                    std::string multipart_footer;
                    multipart_footer += "\r\n--" + boundary + "--\r\n";
                    http->Write(multipart_footer.c_str(), multipart_footer.size());
                }
                http->Write("", 0);

                if (http->GetStatusCode() != 200) {
                    throw std::runtime_error("Unexpected status code: " + std::to_string(http->GetStatusCode()));
                }
                std::string result = http->ReadAll();
                http->Close();
                ESP_LOGI(TAG, "Snapshot screen result: %s", result.c_str());
                return true;
            });
        
        AddTool("self.screen.preview_image",
            "Download an image from URL and display it full-screen on the robot LCD. "
            "Use for English picture game: call with image_url before asking the question. "
            "Supports PNG/JPEG URLs (HTTPS).",
            PropertyList({
                Property("url", kPropertyTypeString)
            }),
            [display](const PropertyList& properties) -> ReturnValue {
                auto url = properties["url"].value<std::string>();
                auto http = Board::GetInstance().GetNetwork()->CreateHttp(3);

                if (!http->Open("GET", url)) {
                    throw std::runtime_error("Failed to open URL: " + url);
                }
                int status_code = http->GetStatusCode();
                if (status_code != 200) {
                    throw std::runtime_error("Unexpected status code: " + std::to_string(status_code));
                }

                size_t content_length = http->GetBodyLength();
                char* data = (char*)heap_caps_malloc(content_length, MALLOC_CAP_8BIT);
                if (data == nullptr) {
                    throw std::runtime_error("Failed to allocate memory for image: " + url);
                }
                size_t total_read = 0;
                while (total_read < content_length) {
                    int ret = http->Read(data + total_read, content_length - total_read);
                    if (ret < 0) {
                        heap_caps_free(data);
                        throw std::runtime_error("Failed to download image: " + url);
                    }
                    if (ret == 0) {
                        break;
                    }
                    total_read += ret;
                }
                http->Close();

                auto image = std::make_unique<LvglAllocatedImage>(data, content_length);
                display->SetPreviewImage(std::move(image));
                return true;
            });
#endif // CONFIG_LV_USE_SNAPSHOT
    }
#endif // HAVE_LVGL

    // Assets download url
    auto& assets = Assets::GetInstance();
    if (assets.partition_valid()) {
        AddUserOnlyTool("self.assets.set_download_url", "Set the download url for the assets",
            PropertyList({
                Property("url", kPropertyTypeString)
            }),
            [](const PropertyList& properties) -> ReturnValue {
                auto url = properties["url"].value<std::string>();
                Settings settings("assets", true);
                settings.SetString("download_url", url);
                return true;
            });
    }
}

void McpServer::AddTool(McpTool* tool) {
    // Prevent adding duplicate tools
    if (std::find_if(tools_.begin(), tools_.end(), [tool](const McpTool* t) { return t->name() == tool->name(); }) != tools_.end()) {
        ESP_LOGW(TAG, "Tool %s already added", tool->name().c_str());
        return;
    }

    ESP_LOGI(TAG, "Add tool: %s%s", tool->name().c_str(), tool->user_only() ? " [user]" : "");
    tools_.push_back(tool);
}

void McpServer::AddTool(const std::string& name, const std::string& description, const PropertyList& properties, std::function<ReturnValue(const PropertyList&)> callback) {
    AddTool(new McpTool(name, description, properties, callback));
}

void McpServer::AddUserOnlyTool(const std::string& name, const std::string& description, const PropertyList& properties, std::function<ReturnValue(const PropertyList&)> callback) {
    auto tool = new McpTool(name, description, properties, callback);
    tool->set_user_only(true);
    AddTool(tool);
}

void McpServer::ParseMessage(const std::string& message) {
    cJSON* json = cJSON_Parse(message.c_str());
    if (json == nullptr) {
        ESP_LOGE(TAG, "Failed to parse MCP message: %s", message.c_str());
        return;
    }
    ParseMessage(json);
    cJSON_Delete(json);
}

void McpServer::ParseCapabilities(const cJSON* capabilities) {
    auto vision = cJSON_GetObjectItem(capabilities, "vision");
    if (cJSON_IsObject(vision)) {
        auto url = cJSON_GetObjectItem(vision, "url");
        auto token = cJSON_GetObjectItem(vision, "token");
        if (cJSON_IsString(url)) {
            auto camera = Board::GetInstance().GetCamera();
            if (camera) {
                std::string url_str = std::string(url->valuestring);
                std::string token_str;
                if (cJSON_IsString(token)) {
                    token_str = std::string(token->valuestring);
                }
                camera->SetExplainUrl(url_str, token_str);
            }
        }
    }
}

void McpServer::ParseMessage(const cJSON* json) {
    // Check JSONRPC version
    auto version = cJSON_GetObjectItem(json, "jsonrpc");
    if (version == nullptr || !cJSON_IsString(version) || strcmp(version->valuestring, "2.0") != 0) {
        ESP_LOGE(TAG, "Invalid JSONRPC version: %s", version ? version->valuestring : "null");
        return;
    }
    
    // Check method
    auto method = cJSON_GetObjectItem(json, "method");
    if (method == nullptr || !cJSON_IsString(method)) {
        ESP_LOGE(TAG, "Missing method");
        return;
    }
    
    auto method_str = std::string(method->valuestring);
    if (method_str.find("notifications") == 0) {
        return;
    }
    
    // Check params
    auto params = cJSON_GetObjectItem(json, "params");
    if (params != nullptr && !cJSON_IsObject(params)) {
        ESP_LOGE(TAG, "Invalid params for method: %s", method_str.c_str());
        return;
    }

    auto id = cJSON_GetObjectItem(json, "id");
    if (id == nullptr || !cJSON_IsNumber(id)) {
        ESP_LOGE(TAG, "Invalid id for method: %s", method_str.c_str());
        return;
    }
    auto id_int = id->valueint;
    
    if (method_str == "initialize") {
        if (cJSON_IsObject(params)) {
            auto capabilities = cJSON_GetObjectItem(params, "capabilities");
            if (cJSON_IsObject(capabilities)) {
                ParseCapabilities(capabilities);
            }
        }
        auto app_desc = esp_app_get_description();
        std::string message = "{\"protocolVersion\":\"2024-11-05\",\"capabilities\":{\"tools\":{}},\"serverInfo\":{\"name\":\"" BOARD_NAME "\",\"version\":\"";
        message += app_desc->version;
        message += "\"}}";
        ReplyResult(id_int, message);
    } else if (method_str == "tools/list") {
        std::string cursor_str = "";
        bool list_user_only_tools = false;
        if (params != nullptr) {
            auto cursor = cJSON_GetObjectItem(params, "cursor");
            if (cJSON_IsString(cursor)) {
                cursor_str = std::string(cursor->valuestring);
            }
            auto with_user_tools = cJSON_GetObjectItem(params, "withUserTools");
            if (cJSON_IsBool(with_user_tools)) {
                list_user_only_tools = with_user_tools->valueint == 1;
            }
        }
        GetToolsList(id_int, cursor_str, list_user_only_tools);
    } else if (method_str == "tools/call") {
        if (!cJSON_IsObject(params)) {
            ESP_LOGE(TAG, "tools/call: Missing params");
            ReplyError(id_int, "Missing params");
            return;
        }
        auto tool_name = cJSON_GetObjectItem(params, "name");
        if (!cJSON_IsString(tool_name)) {
            ESP_LOGE(TAG, "tools/call: Missing name");
            ReplyError(id_int, "Missing name");
            return;
        }
        auto tool_arguments = cJSON_GetObjectItem(params, "arguments");
        if (tool_arguments != nullptr && !cJSON_IsObject(tool_arguments)) {
            ESP_LOGE(TAG, "tools/call: Invalid arguments");
            ReplyError(id_int, "Invalid arguments");
            return;
        }
        DoToolCall(id_int, std::string(tool_name->valuestring), tool_arguments);
    } else {
        ESP_LOGE(TAG, "Method not implemented: %s", method_str.c_str());
        ReplyError(id_int, "Method not implemented: " + method_str);
    }
}

void McpServer::ReplyResult(int id, const std::string& result) {
    std::string payload = "{\"jsonrpc\":\"2.0\",\"id\":";
    payload += std::to_string(id) + ",\"result\":";
    payload += result;
    payload += "}";
    Application::GetInstance().SendMcpMessage(payload);
}

void McpServer::ReplyError(int id, const std::string& message) {
    std::string payload = "{\"jsonrpc\":\"2.0\",\"id\":";
    payload += std::to_string(id);
    payload += ",\"error\":{\"message\":\"";
    payload += message;
    payload += "\"}}";
    Application::GetInstance().SendMcpMessage(payload);
}

void McpServer::GetToolsList(int id, const std::string& cursor, bool list_user_only_tools) {
    const int max_payload_size = 8000;
    std::string json = "{\"tools\":[";
    
    bool found_cursor = cursor.empty();
    auto it = tools_.begin();
    std::string next_cursor = "";
    
    while (it != tools_.end()) {
        // 如果我们还没有找到起始位置，继续搜索
        if (!found_cursor) {
            if ((*it)->name() == cursor) {
                found_cursor = true;
            } else {
                ++it;
                continue;
            }
        }

        if (!list_user_only_tools && (*it)->user_only()) {
            ++it;
            continue;
        }
        
        // 添加tool前检查大小
        std::string tool_json = (*it)->to_json() + ",";
        if (json.length() + tool_json.length() + 30 > max_payload_size) {
            // 如果添加这个tool会超出大小限制，设置next_cursor并退出循环
            next_cursor = (*it)->name();
            break;
        }
        
        json += tool_json;
        ++it;
    }
    
    if (json.back() == ',') {
        json.pop_back();
    }
    
    if (json.back() == '[' && !tools_.empty()) {
        // 如果没有添加任何tool，返回错误
        ESP_LOGE(TAG, "tools/list: Failed to add tool %s because of payload size limit", next_cursor.c_str());
        ReplyError(id, "Failed to add tool " + next_cursor + " because of payload size limit");
        return;
    }

    if (next_cursor.empty()) {
        json += "]}";
    } else {
        json += "],\"nextCursor\":\"" + next_cursor + "\"}";
    }
    
    ReplyResult(id, json);
}

void McpServer::DoToolCall(int id, const std::string& tool_name, const cJSON* tool_arguments) {
    auto tool_iter = std::find_if(tools_.begin(), tools_.end(), 
                                 [&tool_name](const McpTool* tool) { 
                                     return tool->name() == tool_name; 
                                 });
    
    if (tool_iter == tools_.end()) {
        ESP_LOGE(TAG, "tools/call: Unknown tool: %s", tool_name.c_str());
        ReplyError(id, "Unknown tool: " + tool_name);
        return;
    }

    PropertyList arguments = (*tool_iter)->properties();
    try {
        for (auto& argument : arguments) {
            bool found = false;
            if (cJSON_IsObject(tool_arguments)) {
                auto value = cJSON_GetObjectItem(tool_arguments, argument.name().c_str());
                if (argument.type() == kPropertyTypeBoolean && cJSON_IsBool(value)) {
                    argument.set_value<bool>(value->valueint == 1);
                    found = true;
                } else if (argument.type() == kPropertyTypeInteger && cJSON_IsNumber(value)) {
                    argument.set_value<int>(value->valueint);
                    found = true;
                } else if (argument.type() == kPropertyTypeString && cJSON_IsString(value)) {
                    argument.set_value<std::string>(value->valuestring);
                    found = true;
                }
            }

            if (!argument.has_default_value() && !found) {
                ESP_LOGE(TAG, "tools/call: Missing valid argument: %s", argument.name().c_str());
                ReplyError(id, "Missing valid argument: " + argument.name());
                return;
            }
        }
    } catch (const std::exception& e) {
        ESP_LOGE(TAG, "tools/call: %s", e.what());
        ReplyError(id, e.what());
        return;
    }

    // Use main thread to call the tool
    auto& app = Application::GetInstance();
    app.Schedule([this, id, tool_iter, arguments = std::move(arguments)]() {
        try {
            ReplyResult(id, (*tool_iter)->Call(arguments));
        } catch (const std::exception& e) {
            ESP_LOGE(TAG, "tools/call: %s", e.what());
            ReplyError(id, e.what());
        }
    });
}
