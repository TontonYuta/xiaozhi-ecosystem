#include "ota_server.h"

#include <string>

#include "esp_http_server.h"
#include "esp_log.h"
#include "esp_ota_ops.h"
#include "esp_system.h"
#include "esp_timer.h"

#include "application.h"
#include "assets.h"
#include "assets/lang_config.h"
#include "audio/audio_codec.h"
#include "board.h"
#include "display.h"
#include "led/led.h"
#include "features/music/esp32_music.h"
#include "settings.h"

#include <cJSON.h>
#include <esp_heap_caps.h>
#include <ssid_manager.h>
#include <wifi_station.h>
#include <algorithm>
#include <thread>

namespace ota {
namespace {

const char* kTag = "OTA_WEB";

extern const uint8_t ota_index_html_start[] asm("_binary_ota_index_html_start");
extern const uint8_t ota_index_html_end[] asm("_binary_ota_index_html_end");
extern const uint8_t assets_index_html_start[] asm("_binary_assets_index_html_start");
extern const uint8_t assets_index_html_end[] asm("_binary_assets_index_html_end");

const char* kOtaIndexHtml = reinterpret_cast<const char*>(ota_index_html_start);
const char* kAssetIndexHtml = reinterpret_cast<const char*>(assets_index_html_start);
}  // namespace

// Singleton implementation
OtaServer& OtaServer::GetInstance() {
  static OtaServer instance;
  return instance;
}

OtaServer::~OtaServer() {
  Stop();
}

esp_err_t OtaServer::Start(int port) {
  if (server_handle_ != nullptr) {
    ESP_LOGW(kTag, "OTA server already running");
    return ESP_OK;
  }

  httpd_config_t config = HTTPD_DEFAULT_CONFIG();
  config.server_port = port;
  config.max_open_sockets = 4;
  config.max_uri_handlers = 16;
  config.lru_purge_enable = true;
  // Avoid ctrl_port clash when another httpd is already running (e.g. Otto /ws on 8080).
  config.ctrl_port = ESP_HTTPD_DEF_CTRL_PORT + 1;
  esp_err_t ret = httpd_start(&server_handle_, &config);
  if (ret != ESP_OK) {
    ESP_LOGE(kTag, "Failed to start OTA Webserver: %s", esp_err_to_name(ret));
    return ret;
  }

  httpd_uri_t ota_get = {
      .uri = "/ota",
      .method = HTTP_GET,
      .handler = HandleOtaGet,
      .user_ctx = nullptr};
  httpd_register_uri_handler(server_handle_, &ota_get);

  httpd_uri_t ota_upload = {
      .uri = "/ota_upload",
      .method = HTTP_POST,
      .handler = HandleOtaUpload,
      .user_ctx = nullptr};
  httpd_register_uri_handler(server_handle_, &ota_upload);

  httpd_uri_t assets_get = {
      .uri = "/assets",
      .method = HTTP_GET,
      .handler = HandleAssetsGet,
      .user_ctx = nullptr};
  httpd_register_uri_handler(server_handle_, &assets_get);

  httpd_uri_t assets_upload = {
      .uri = "/assets_upload",
      .method = HTTP_POST,
      .handler = HandleAssetsUpload,
      .user_ctx = nullptr};
  httpd_register_uri_handler(server_handle_, &assets_upload);

  httpd_uri_t wifi_get = {
      .uri = "/wifi",
      .method = HTTP_GET,
      .handler = HandleWifiGet,
      .user_ctx = nullptr};
  httpd_register_uri_handler(server_handle_, &wifi_get);

  httpd_uri_t wifi_list = {
      .uri = "/wifi/list",
      .method = HTTP_GET,
      .handler = HandleWifiListGet,
      .user_ctx = nullptr};
  httpd_register_uri_handler(server_handle_, &wifi_list);

  httpd_uri_t wifi_add = {
      .uri = "/wifi/add",
      .method = HTTP_POST,
      .handler = HandleWifiAddPost,
      .user_ctx = nullptr};
  httpd_register_uri_handler(server_handle_, &wifi_add);

  httpd_uri_t wifi_action = {
      .uri = "/wifi/action",
      .method = HTTP_POST,
      .handler = HandleWifiActionPost,
      .user_ctx = nullptr};
  httpd_register_uri_handler(server_handle_, &wifi_action);

  httpd_uri_t dash_get = {
      .uri = "/",
      .method = HTTP_GET,
      .handler = HandleDashboardGet,
      .user_ctx = nullptr};
  httpd_register_uri_handler(server_handle_, &dash_get);

  httpd_uri_t manifest_get = {
      .uri = "/manifest.json",
      .method = HTTP_GET,
      .handler = HandleManifestGet,
      .user_ctx = nullptr};
  httpd_register_uri_handler(server_handle_, &manifest_get);

  httpd_uri_t api_status = {
      .uri = "/api/status",
      .method = HTTP_GET,
      .handler = HandleApiStatusGet,
      .user_ctx = nullptr};
  httpd_register_uri_handler(server_handle_, &api_status);

  httpd_uri_t api_control = {
      .uri = "/api/control",
      .method = HTTP_POST,
      .handler = HandleApiControlPost,
      .user_ctx = nullptr};
  httpd_register_uri_handler(server_handle_, &api_control);

  ESP_LOGI(kTag, "OTA, Wi-Fi & Mobile Control Webserver started");
  return ESP_OK;
}

void OtaServer::Stop() {
  if (server_handle_ != nullptr) {
    httpd_stop(server_handle_);
    server_handle_ = nullptr;
    ESP_LOGI(kTag, "OTA Webserver stopped");
  }
}

esp_err_t OtaServer::HandleOtaGet(httpd_req_t* req) {
  httpd_resp_set_type(req, "text/html");
  httpd_resp_send(req, kOtaIndexHtml,
                  ota_index_html_end - ota_index_html_start);
  return ESP_OK;
}

esp_err_t OtaServer::HandleOtaUpload(httpd_req_t* req) {
  ESP_LOGI(kTag, "=== OTA UPLOAD START ===");
  ESP_LOGI(kTag, "Content length: %d bytes", req->content_len);

  // Validate content length.
  if (req->content_len <= 0 || req->content_len > 8 * 1024 * 1024) {
    ESP_LOGE(kTag, "Invalid content length");
    httpd_resp_set_type(req, "application/json");
    httpd_resp_sendstr(req,
                       "{\"success\": false, \"error\": \"invalid_length\"}");
    return ESP_FAIL;
  }

  // Update UI to show upgrade status.
  auto& app = Application::GetInstance();
  auto& board = Board::GetInstance();
  auto display = board.GetDisplay();

  // Switch UI to upgrading state.
  app.Schedule([&app, display]() {
    app.Alert(Lang::Strings::OTA_UPGRADE, Lang::Strings::UPGRADING, "download",
              Lang::Sounds::OGG_UPGRADE);
  });

  // Wait for UI update.
  vTaskDelay(pdMS_TO_TICKS(1500));

  app.Schedule([display]() {
    display->SetChatMessage("system", "Receiving firmware...");
  });

  vTaskDelay(pdMS_TO_TICKS(500));

  // Extract boundary from Content-Type header.
  char content_type[128];
  if (httpd_req_get_hdr_value_str(req, "Content-Type", content_type,
                                  sizeof(content_type)) != ESP_OK) {
    ESP_LOGE(kTag, "Failed to get Content-Type");
    httpd_resp_set_type(req, "application/json");
    httpd_resp_sendstr(req,
                       "{\"success\": false, \"error\": \"no_content_type\"}");
    return ESP_FAIL;
  }

  ESP_LOGI(kTag, "Content-Type: %s", content_type);

  char boundary[128] = {0};
  char* boundary_start = strstr(content_type, "boundary=");
  if (boundary_start == nullptr) {
    ESP_LOGE(kTag, "No boundary found");
    httpd_resp_set_type(req, "application/json");
    httpd_resp_sendstr(req,
                       "{\"success\": false, \"error\": \"no_boundary\"}");
    return ESP_FAIL;
  }

  strcpy(boundary, boundary_start + 9);
  ESP_LOGI(kTag, "Boundary: %s", boundary);

  // Prepare OTA partition.
  esp_ota_handle_t ota_handle = 0;
  const esp_partition_t* update_partition =
      esp_ota_get_next_update_partition(nullptr);
  if (!update_partition) {
    ESP_LOGE(kTag, "No update partition found");
    httpd_resp_set_type(req, "application/json");
    httpd_resp_sendstr(req,
                       "{\"success\": false, \"error\": \"no_partition\"}");
    return ESP_FAIL;
  }

  ESP_LOGI(kTag, "Writing to partition: %s at 0x%lx", update_partition->label,
           update_partition->address);

  // Disable power save mode during OTA.
  board.SetPowerSaveMode(false);

  // Allocate buffer for incremental reading.
  const size_t kBufferSize = 4096;
  char* buffer = static_cast<char*>(malloc(kBufferSize));
  if (!buffer) {
    ESP_LOGE(kTag, "Failed to allocate buffer");
    httpd_resp_set_type(req, "application/json");
    httpd_resp_sendstr(req,
                       "{\"success\": false, \"error\": \"malloc_failed\"}");
    return ESP_FAIL;
  }

  // State machine for parsing multipart data.
  enum class ParseState {
    kLookingForBinary,
    kFoundBinary,
    kWritingBinary
  };
  ParseState state = ParseState::kLookingForBinary;

  int total_received = 0;
  int binary_written = 0;
  bool ota_begun = false;
  int64_t last_update_time = esp_timer_get_time();
  size_t recent_bytes = 0;

  // Temporary buffer for finding headers.
  std::string header_buffer;
  header_buffer.reserve(2048);

  // Patterns to search for.
/*
Safari response example:
Content-Disposition: form-data; name="file"; filename="xiaozhi_app.bin"
Content-Type: application/macbinary

Chrome response example:
Content-Disposition: form-data; name="file"; filename="xiaozhi.bin"
Content-Type: application/octet-stream
*/
  const char* kFileMarker = "Content-Disposition: form-data";
  const char* kHeaderEnd = "\r\n\r\n";
  char end_boundary[140];
  snprintf(end_boundary, sizeof(end_boundary), "\r\n--%s", boundary);

  ESP_LOGI(kTag, "Starting to receive and parse...");

  while (total_received < req->content_len) {
    int remaining = req->content_len - total_received;
    int to_read = remaining > kBufferSize ? kBufferSize : remaining;

    int ret = httpd_req_recv(req, buffer, to_read);

    if (ret <= 0) {
      if (ret == HTTPD_SOCK_ERR_TIMEOUT) {
        continue;
      }
      ESP_LOGE(kTag, "Receive failed: %d", ret);
      if (ota_begun) {
        esp_ota_abort(ota_handle);
      }
      free(buffer);

      app.Schedule([&app]() {
        app.Alert(Lang::Strings::ERROR, "Failed to receive data",
                  "circle_xmark", Lang::Sounds::OGG_EXCLAMATION);
      });

      httpd_resp_set_type(req, "application/json");
      httpd_resp_sendstr(req,
                         "{\"success\": false, \"error\": \"recv_failed\"}");
      return ESP_FAIL;
    }

    total_received += ret;

    // Parse according to current state.
    if (state == ParseState::kLookingForBinary) {
      // Append to header buffer for searching.
      header_buffer.append(buffer, ret);
      ESP_LOGI(kTag, "Header buffer content size %d: %.512s", (int)header_buffer.size(), header_buffer.c_str());
      size_t file_pos = header_buffer.find(kFileMarker);
      if (file_pos != std::string::npos) {
        ESP_LOGI(kTag, "✅ Found firmware file marker at position %zu",
                 file_pos);
        size_t data_start = header_buffer.find(kHeaderEnd, file_pos);
        if (data_start != std::string::npos) {
          data_start += 4;  // Skip \r\n\r\n

          // Check for ESP32 binary magic byte.
          if (data_start < header_buffer.length() &&
              static_cast<unsigned char>(header_buffer[data_start]) == 0xE9) {
            ESP_LOGI(kTag, "✅ Found firmware binary at position %zu",
                     data_start);

            // Update UI.
            app.Schedule(
                [display]() { display->SetChatMessage("system", "Writing firmware..."); });

            // Begin OTA operation.
            esp_err_t err = esp_ota_begin(update_partition,
                                          OTA_WITH_SEQUENTIAL_WRITES, &ota_handle);
            if (err != ESP_OK) {
              ESP_LOGE(kTag, "esp_ota_begin failed: %s", esp_err_to_name(err));
              free(buffer);

              app.Schedule([&app]() {
                app.Alert(Lang::Strings::ERROR, "OTA begin failed",
                          "circle_xmark", Lang::Sounds::OGG_EXCLAMATION);
              });

              httpd_resp_set_type(req, "application/json");
              httpd_resp_sendstr(
                  req, "{\"success\": false, \"error\": \"ota_begin_failed\"}");
              return ESP_FAIL;
            }
            ota_begun = true;

            // Write initial binary data already in buffer.
            size_t binary_in_buffer = header_buffer.length() - data_start;
            err = esp_ota_write(
                ota_handle,
                reinterpret_cast<const uint8_t*>(header_buffer.data()) +
                    data_start,
                binary_in_buffer);
            if (err != ESP_OK) {
              ESP_LOGE(kTag, "esp_ota_write failed: %s",
                       esp_err_to_name(err));
              esp_ota_abort(ota_handle);
              free(buffer);

              app.Schedule([&app]() {
                app.Alert(Lang::Strings::ERROR, "Write failed", "circle_xmark",
                          Lang::Sounds::OGG_EXCLAMATION);
              });

              httpd_resp_set_type(req, "application/json");
              httpd_resp_sendstr(
                  req, "{\"success\": false, \"error\": \"ota_write_failed\"}");
              return ESP_FAIL;
            }

            binary_written += binary_in_buffer;
            recent_bytes += binary_in_buffer;
            ESP_LOGI(kTag, "Written initial %zu bytes", binary_in_buffer);

            state = ParseState::kWritingBinary;
            header_buffer.clear();  // Free memory.
          }
        }
      }

      // Keep last 512 bytes to avoid missing patterns.
      if (header_buffer.length() > 2048) {
        header_buffer = header_buffer.substr(header_buffer.length() - 512);
      }

    } else if (state == ParseState::kWritingBinary) {
      // Search for end boundary in buffer.
      std::string check_buf(buffer, ret);
      size_t boundary_pos = check_buf.find(end_boundary);

      if (boundary_pos != std::string::npos) {
        // Found boundary, only write data before it.
        if (boundary_pos > 0) {
          esp_err_t err = esp_ota_write(
              ota_handle, reinterpret_cast<const uint8_t*>(buffer),
              boundary_pos);
          if (err != ESP_OK) {
            ESP_LOGE(kTag, "esp_ota_write failed: %s", esp_err_to_name(err));
            esp_ota_abort(ota_handle);
            free(buffer);

            app.Schedule([&app]() {
              app.Alert(Lang::Strings::ERROR, "Write failed", "circle_xmark",
                        Lang::Sounds::OGG_EXCLAMATION);
            });

            httpd_resp_set_type(req, "application/json");
            httpd_resp_sendstr(
                req, "{\"success\": false, \"error\": \"ota_write_failed\"}");
            return ESP_FAIL;
          }
          binary_written += boundary_pos;
          recent_bytes += boundary_pos;
        }
        ESP_LOGI(kTag, "✅ Firmware binary complete: %d bytes", binary_written);

        // Update UI with 100% completion.
        app.Schedule(
            [display]() { display->SetChatMessage("system", "100% - Complete!"); });

        break;
      } else {
        // No boundary yet, write entire buffer.
        esp_err_t err = esp_ota_write(ota_handle,
                                      reinterpret_cast<const uint8_t*>(buffer), ret);
        if (err != ESP_OK) {
          ESP_LOGE(kTag, "esp_ota_write failed: %s", esp_err_to_name(err));
          esp_ota_abort(ota_handle);
          free(buffer);

          app.Schedule([&app]() {
            app.Alert(Lang::Strings::ERROR, "Write failed", "circle_xmark",
                      Lang::Sounds::OGG_EXCLAMATION);
          });

          httpd_resp_set_type(req, "application/json");
          httpd_resp_sendstr(
              req, "{\"success\": false, \"error\": \"ota_write_failed\"}");
          return ESP_FAIL;
        }
        binary_written += ret;
        recent_bytes += ret;
      }

      // Update UI periodically (every second).
      int64_t current_time = esp_timer_get_time();
      if (current_time - last_update_time >= 1000000) {  // 1 second
        // Estimate firmware size (minus header ~200 bytes).
        int estimated_firmware_size = req->content_len - 200;
        int progress = (binary_written * 100) / estimated_firmware_size;
        if (progress > 100) {
          progress = 100;
        }

        // Calculate speed (bytes/sec).
        size_t speed = recent_bytes;

        ESP_LOGI(kTag, "Progress: %d%% (%d bytes), Speed: %u B/s", progress,
                 binary_written, static_cast<unsigned int>(speed));

        // Update UI - capture by value to avoid dangling references.
        app.Schedule([display, progress, speed]() {
          char msg_buffer[32];
          snprintf(msg_buffer, sizeof(msg_buffer), "%d%% %uKB/s", progress,
                   static_cast<unsigned int>(speed / 1024));
          display->SetChatMessage("system", msg_buffer);
        });

        last_update_time = current_time;
        recent_bytes = 0;
        vTaskDelay(pdMS_TO_TICKS(10));  // Yield to avoid watchdog timer reset.
      }
    }
  }

  free(buffer);

  // Validate firmware was received properly.
  if (!ota_begun || binary_written < 100000) {
    ESP_LOGE(kTag, "Invalid firmware: ota_begun=%d, written=%d", ota_begun,
             binary_written);
    if (ota_begun) {
      esp_ota_abort(ota_handle);
    }

    app.Schedule([&app]() {
      app.Alert(Lang::Strings::ERROR, "Invalid firmware file", "circle_xmark",
                Lang::Sounds::OGG_EXCLAMATION);
    });

    httpd_resp_set_type(req, "application/json");
    httpd_resp_sendstr(req,
                       "{\"success\": false, \"error\": \"invalid_firmware\"}");
    return ESP_FAIL;
  }

  ESP_LOGI(kTag, "=== FINALIZING OTA ===");

  // Display finalizing message.
  app.Schedule(
      [display]() { display->SetChatMessage("system", "Finalizing..."); });

  vTaskDelay(pdMS_TO_TICKS(500));

  esp_err_t err = esp_ota_end(ota_handle);
  if (err != ESP_OK) {
    if (err == ESP_ERR_OTA_VALIDATE_FAILED) {
      ESP_LOGE(kTag, "Image validation failed");
    } else {
      ESP_LOGE(kTag, "esp_ota_end failed: %s", esp_err_to_name(err));
    }

    app.Schedule([&app]() {
      app.Alert(Lang::Strings::ERROR, Lang::Strings::UPGRADE_FAILED,
                "circle_xmark", Lang::Sounds::OGG_EXCLAMATION);
    });

    board.SetPowerSaveMode(true);
    httpd_resp_set_type(req, "application/json");
    httpd_resp_sendstr(req,
                       "{\"success\": false, \"error\": \"ota_end_failed\"}");
    return ESP_FAIL;
  }

  err = esp_ota_set_boot_partition(update_partition);
  if (err != ESP_OK) {
    ESP_LOGE(kTag, "esp_ota_set_boot_partition failed: %s",
             esp_err_to_name(err));

    app.Schedule([&app]() {
      app.Alert(Lang::Strings::ERROR, "Failed to set boot partition",
                "circle_xmark", Lang::Sounds::OGG_EXCLAMATION);
    });

    board.SetPowerSaveMode(true);
    httpd_resp_set_type(req, "application/json");
    httpd_resp_sendstr(
        req, "{\"success\": false, \"error\": \"set_boot_failed\"}");
    return ESP_FAIL;
  }

  ESP_LOGI(kTag, "✅ OTA UPDATE SUCCESSFUL!");
  ESP_LOGW(kTag, "Device will reboot in 2 seconds...");

  // Display success message.
  app.Schedule([display]() {
    display->SetChatMessage("system", "Update successful!\nRebooting...");
  });

  httpd_resp_set_type(req, "application/json");
  httpd_resp_sendstr(req, "{\"success\": true}");

  // Delay and reboot.
  vTaskDelay(pdMS_TO_TICKS(2000));
  esp_restart();

  return ESP_OK;
}

esp_err_t OtaServer::HandleAssetsGet(httpd_req_t* req) {
  httpd_resp_set_type(req, "text/html");
  httpd_resp_send(req, kAssetIndexHtml,
                  assets_index_html_end - assets_index_html_start);
  return ESP_OK;
}

esp_err_t OtaServer::HandleAssetsUpload(httpd_req_t* req) {
  ESP_LOGI(kTag, "=== ASSETS UPLOAD START ===");
  ESP_LOGI(kTag, "Content length: %d bytes", req->content_len);

  // Validate content length.
  if (req->content_len <= 0 || req->content_len > 8 * 1024 * 1024) {
    ESP_LOGE(kTag, "Invalid content length");
    httpd_resp_set_type(req, "application/json");
    httpd_resp_sendstr(req,
                       "{\"success\": false, \"error\": \"invalid_length\"}");
    return ESP_FAIL;
  }

  // Get assets partition.
  const esp_partition_t* partition = esp_partition_find_first(
      ESP_PARTITION_TYPE_ANY, ESP_PARTITION_SUBTYPE_ANY, "assets");
  if (partition == nullptr) {
    ESP_LOGE(kTag, "No assets partition found");
    httpd_resp_set_type(req, "application/json");
    httpd_resp_sendstr(req,
                       "{\"success\": false, \"error\": \"no_partition\"}");
    return ESP_FAIL;
  }

  if (req->content_len > partition->size) {
    ESP_LOGE(kTag, "Assets file size (%d) is larger than partition size (%lu)",
             req->content_len, partition->size);
    httpd_resp_set_type(req, "application/json");
    httpd_resp_sendstr(req,
                       "{\"success\": false, \"error\": \"file_too_large\"}");
    return ESP_FAIL;
  }

  // Update UI.
  auto& app = Application::GetInstance();
  auto& board = Board::GetInstance();
  auto display = board.GetDisplay();

  // Switch UI to upgrading state.
  app.Schedule([&app, display]() {
    app.Alert(Lang::Strings::OTA_UPGRADE, Lang::Strings::UPGRADING, "download",
              Lang::Sounds::OGG_UPGRADE);
  });

    // Wait for UI update.
  vTaskDelay(pdMS_TO_TICKS(1500));

  app.Schedule([display]() {
    display->SetChatMessage("system", "Receiving assets...");
  });

  vTaskDelay(pdMS_TO_TICKS(500));

  // Extract boundary from Content-Type header.
  char content_type[128];
  if (httpd_req_get_hdr_value_str(req, "Content-Type", content_type,
                                  sizeof(content_type)) != ESP_OK) {
    ESP_LOGE(kTag, "Failed to get Content-Type");
    httpd_resp_set_type(req, "application/json");
    httpd_resp_sendstr(req,
                       "{\"success\": false, \"error\": \"no_content_type\"}");
    return ESP_FAIL;
  }

  char boundary[128] = {0};
  char* boundary_start = strstr(content_type, "boundary=");
  if (boundary_start == nullptr) {
    ESP_LOGE(kTag, "No boundary found");
    httpd_resp_set_type(req, "application/json");
    httpd_resp_sendstr(req,
                       "{\"success\": false, \"error\": \"no_boundary\"}");
    return ESP_FAIL;
  }

  strcpy(boundary, boundary_start + 9);
  ESP_LOGI(kTag, "Boundary: %s", boundary);

  // Disable power save mode during upload.
  board.SetPowerSaveMode(false);

  // Allocate buffer for incremental reading.
  const size_t kBufferSize = 4096;
  char* buffer = static_cast<char*>(malloc(kBufferSize));
  if (!buffer) {
    ESP_LOGE(kTag, "Failed to allocate buffer");
    httpd_resp_set_type(req, "application/json");
    httpd_resp_sendstr(req,
                       "{\"success\": false, \"error\": \"malloc_failed\"}");
    return ESP_FAIL;
  }

  // Get sector size.
  const size_t kSectorSize = esp_partition_get_main_flash_sector_size();

  // State machine for parsing multipart data.
  enum class ParseState { kLookingForBinary, kFoundBinary, kWritingBinary };
  ParseState state = ParseState::kLookingForBinary;

  int total_received = 0;
  int binary_written = 0;
  size_t current_sector = 0;
  int64_t last_update_time = esp_timer_get_time();
  size_t recent_bytes = 0;

  // Temporary buffer for finding headers.
  std::string header_buffer;
  header_buffer.reserve(2048);

  // Patterns to search for.
  const char* kFileMarker = "Content-Disposition: form-data";
  const char* kHeaderEnd = "\r\n\r\n";
  char end_boundary[140];
  snprintf(end_boundary, sizeof(end_boundary), "\r\n--%s", boundary);

  ESP_LOGI(kTag, "Starting to receive and parse...");

  while (total_received < req->content_len) {
    int remaining = req->content_len - total_received;
    int to_read = remaining > kBufferSize ? kBufferSize : remaining;

    int ret = httpd_req_recv(req, buffer, to_read);

    if (ret <= 0) {
      if (ret == HTTPD_SOCK_ERR_TIMEOUT) {
        continue;
      }
      ESP_LOGE(kTag, "Receive failed: %d", ret);
      free(buffer);

      app.Schedule([&app]() {
        app.Alert(Lang::Strings::ERROR, "Failed to receive data",
                  "circle_xmark", Lang::Sounds::OGG_EXCLAMATION);
      });

      httpd_resp_set_type(req, "application/json");
      httpd_resp_sendstr(req,
                         "{\"success\": false, \"error\": \"recv_failed\"}");
      return ESP_FAIL;
    }

    total_received += ret;

    // Parse according to current state.
    if (state == ParseState::kLookingForBinary) {
      // Append to header buffer for searching.
      header_buffer.append(buffer, ret);

      size_t file_pos = header_buffer.find(kFileMarker);
      if (file_pos != std::string::npos) {
        size_t data_start = header_buffer.find(kHeaderEnd, file_pos);
        if (data_start != std::string::npos) {
          data_start += 4;  // Skip \r\n\r\n

          ESP_LOGI(kTag, "✅ Found assets binary at position %zu", data_start);

          // Update UI.
          app.Schedule([display]() {
            display->SetChatMessage("system", "Writing assets...");
          });

          // Write initial binary data already in buffer.
          size_t binary_in_buffer = header_buffer.length() - data_start;
          const uint8_t* data_ptr = reinterpret_cast<const uint8_t*>(
              header_buffer.data() + data_start);

          // Erase and write sectors as needed.
          size_t write_end_offset = binary_written + binary_in_buffer;
          size_t needed_sectors =
              (write_end_offset + kSectorSize - 1) / kSectorSize;

          while (current_sector < needed_sectors) {
            size_t sector_start = current_sector * kSectorSize;
            esp_err_t err =
                esp_partition_erase_range(partition, sector_start, kSectorSize);
            if (err != ESP_OK) {
              ESP_LOGE(kTag, "Failed to erase sector %zu: %s", current_sector,
                       esp_err_to_name(err));
              free(buffer);
              httpd_resp_set_type(req, "application/json");
              httpd_resp_sendstr(
                  req,
                  "{\"success\": false, \"error\": \"erase_failed\"}");
              return ESP_FAIL;
            }
            current_sector++;
          }

          esp_err_t err = esp_partition_write(partition, binary_written,
                                              data_ptr, binary_in_buffer);
          if (err != ESP_OK) {
            ESP_LOGE(kTag, "esp_partition_write failed: %s",
                     esp_err_to_name(err));
            free(buffer);

            app.Schedule([&app]() {
              app.Alert(Lang::Strings::ERROR, "Write failed", "circle_xmark",
                        Lang::Sounds::OGG_EXCLAMATION);
            });

            httpd_resp_set_type(req, "application/json");
            httpd_resp_sendstr(
                req, "{\"success\": false, \"error\": \"write_failed\"}");
            return ESP_FAIL;
          }

          binary_written += binary_in_buffer;
          recent_bytes += binary_in_buffer;
          ESP_LOGI(kTag, "Written initial %zu bytes", binary_in_buffer);

          state = ParseState::kWritingBinary;
          header_buffer.clear();  // Free memory.
        }
      }

      // Keep last 512 bytes to avoid missing patterns.
      if (header_buffer.length() > 2048) {
        header_buffer = header_buffer.substr(header_buffer.length() - 512);
      }

    } else if (state == ParseState::kWritingBinary) {
      // Search for end boundary in buffer.
      std::string check_buf(buffer, ret);
      size_t boundary_pos = check_buf.find(end_boundary);

      if (boundary_pos != std::string::npos) {
        // Found boundary, only write data before it.
        if (boundary_pos > 0) {
          // Erase sectors as needed.
          size_t write_end_offset = binary_written + boundary_pos;
          size_t needed_sectors =
              (write_end_offset + kSectorSize - 1) / kSectorSize;

          while (current_sector < needed_sectors) {
            size_t sector_start = current_sector * kSectorSize;
            esp_err_t err = esp_partition_erase_range(partition, sector_start,
                                                      kSectorSize);
            if (err != ESP_OK) {
              ESP_LOGE(kTag, "Failed to erase sector %zu: %s", current_sector,
                       esp_err_to_name(err));
              free(buffer);
              httpd_resp_set_type(req, "application/json");
              httpd_resp_sendstr(
                  req,
                  "{\"success\": false, \"error\": \"erase_failed\"}");
              return ESP_FAIL;
            }
            current_sector++;
          }

          esp_err_t err =
              esp_partition_write(partition, binary_written,
                                  reinterpret_cast<const uint8_t*>(buffer),
                                  boundary_pos);
          if (err != ESP_OK) {
            ESP_LOGE(kTag, "esp_partition_write failed: %s",
                     esp_err_to_name(err));
            free(buffer);

            app.Schedule([&app]() {
              app.Alert(Lang::Strings::ERROR, "Write failed", "circle_xmark",
                        Lang::Sounds::OGG_EXCLAMATION);
            });

            httpd_resp_set_type(req, "application/json");
            httpd_resp_sendstr(
                req, "{\"success\": false, \"error\": \"write_failed\"}");
            return ESP_FAIL;
          }
          binary_written += boundary_pos;
          recent_bytes += boundary_pos;
        }
        ESP_LOGI(kTag, "✅ Assets binary complete: %d bytes", binary_written);

        // Update UI with 100% completion.
        app.Schedule([display]() {
          display->SetChatMessage("system", "100% - Complete!");
        });

        break;
      } else {
        // No boundary yet, write entire buffer.
        // Erase sectors as needed.
        size_t write_end_offset = binary_written + ret;
        size_t needed_sectors =
            (write_end_offset + kSectorSize - 1) / kSectorSize;

        while (current_sector < needed_sectors) {
          size_t sector_start = current_sector * kSectorSize;
          esp_err_t err =
              esp_partition_erase_range(partition, sector_start, kSectorSize);
          if (err != ESP_OK) {
            ESP_LOGE(kTag, "Failed to erase sector %zu: %s", current_sector,
                     esp_err_to_name(err));
            free(buffer);
            httpd_resp_set_type(req, "application/json");
            httpd_resp_sendstr(
                req, "{\"success\": false, \"error\": \"erase_failed\"}");
            return ESP_FAIL;
          }
          current_sector++;
        }

        esp_err_t err =
            esp_partition_write(partition, binary_written,
                                reinterpret_cast<const uint8_t*>(buffer), ret);
        if (err != ESP_OK) {
          ESP_LOGE(kTag, "esp_partition_write failed: %s",
                   esp_err_to_name(err));
          free(buffer);

          app.Schedule([&app]() {
            app.Alert(Lang::Strings::ERROR, "Write failed", "circle_xmark",
                      Lang::Sounds::OGG_EXCLAMATION);
          });

          httpd_resp_set_type(req, "application/json");
          httpd_resp_sendstr(
              req, "{\"success\": false, \"error\": \"write_failed\"}");
          return ESP_FAIL;
        }
        binary_written += ret;
        recent_bytes += ret;
      }

      // Update UI periodically (every second).
      int64_t current_time = esp_timer_get_time();
      if (current_time - last_update_time >= 1000000) {  // 1 second
        int progress = (binary_written * 100) / req->content_len;
        if (progress > 100) {
          progress = 100;
        }

        size_t speed = recent_bytes;

        ESP_LOGI(kTag, "Progress: %d%% (%d bytes), Speed: %u B/s", progress,
                 binary_written, static_cast<unsigned int>(speed));

        // Update UI - capture by value to avoid dangling references.
        app.Schedule([display, progress, speed]() {
          char msg_buffer[32];
          snprintf(msg_buffer, sizeof(msg_buffer), "%d%% %uKB/s", progress,
                   static_cast<unsigned int>(speed / 1024));
          display->SetChatMessage("system", msg_buffer);
        });

        last_update_time = current_time;
        recent_bytes = 0;
        vTaskDelay(pdMS_TO_TICKS(10));  // Yield to avoid watchdog timer reset.
      }
    }
  }

  free(buffer);

  // Validate assets was received properly.
  if (binary_written < 1000) {
    ESP_LOGE(kTag, "Invalid assets: written=%d", binary_written);

    app.Schedule([&app]() {
      app.Alert(Lang::Strings::ERROR, "Invalid assets file", "circle_xmark",
                Lang::Sounds::OGG_EXCLAMATION);
    });

    httpd_resp_set_type(req, "application/json");
    httpd_resp_sendstr(req,
                       "{\"success\": false, \"error\": \"invalid_assets\"}");
    return ESP_FAIL;
  }

  ESP_LOGI(kTag, "=== FINALIZING ASSETS ===");

  // Display finalizing message.
  app.Schedule(
      [display]() { display->SetChatMessage("system", "Finalizing..."); });

  vTaskDelay(pdMS_TO_TICKS(500));

  board.SetPowerSaveMode(true);

  ESP_LOGI(kTag, "✅ ASSETS UPDATE SUCCESSFUL!");
  ESP_LOGI(kTag, "Total written: %d bytes, Sectors erased: %zu", binary_written,
           current_sector);

  // Display success message.
  app.Schedule([display]() {
    display->SetChatMessage("system", "Assets updated!\nApplying...");
  });

  httpd_resp_set_type(req, "application/json");
  httpd_resp_sendstr(req, "{\"success\": true}");

  // Re-initialize and apply assets.
  vTaskDelay(pdMS_TO_TICKS(1000));
  esp_restart();

  return ESP_OK;
}

namespace {

const char* kWifiPageHtml = R"HTML(<!DOCTYPE html>
<html lang="vi">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Xiaozhi Wi-Fi Manager</title>
<style>
body{font-family:system-ui,sans-serif;background:#070b1a;color:#eef2ff;margin:0;padding:16px}
.card{max-width:460px;margin:0 auto 14px;background:#111834;border:1px solid #263159;border-radius:14px;padding:16px}
h1{font-size:18px;margin:0 0 6px;color:#00ffd0}
.sub{font-size:13px;color:#9aa8cc;margin-bottom:12px}
input{width:100%;box-sizing:border-box;padding:10px;margin:6px 0;border-radius:8px;border:1px solid #2e3d6e;background:#0a1026;color:#fff;font-size:14px}
button{padding:9px 12px;border:0;border-radius:8px;font-weight:600;cursor:pointer;font-size:13px}
.btn-p{background:#00d4b4;color:#04131c;width:100%;margin-top:6px}
.btn-s{background:#3b82f6;color:#fff}
.btn-d{background:#ef4444;color:#fff}
.btn-w{background:#f59e0b;color:#111;width:100%;margin-top:8px}
.item{display:flex;align-items:center;justify-content:space-between;gap:8px;padding:10px;border-radius:10px;background:#0b1128;margin-bottom:8px;border:1px solid #1e2952}
.badge{font-size:11px;padding:2px 6px;border-radius:6px;background:#064e3b;color:#34d399;margin-left:6px}
.msg{font-size:13px;color:#fbbf24;min-height:18px;margin-top:8px}
a{color:#60a5fa;text-decoration:none;font-size:13px}
</style>
</head>
<body>
<div class="card">
  <h1>Quản lý Wi-Fi Robot</h1>
  <div class="sub" id="cur">Đang tải trạng thái...</div>
  <div id="list"></div>
  <div class="msg" id="msg"></div>
</div>
<div class="card">
  <h1>Thêm Wi-Fi mới (2.4GHz)</h1>
  <input id="ssid" placeholder="Tên Wi-Fi (SSID)">
  <input id="pwd" type="password" placeholder="Mật khẩu Wi-Fi (để trống nếu không có)">
  <button class="btn-p" onclick="addWifi(true)">Lưu & Kết nối ngay</button>
  <button class="btn-w" onclick="doAction('config_ap',-1)">Mở chế độ phát AP (Xiaozhi-XXXX)</button>
  <div style="margin-top:12px;text-align:right"><a href="/ota">Sang trang OTA Firmware &rarr;</a></div>
</div>
<script>
const $ = id => document.getElementById(id);
async function load(){
  const r = await fetch('/wifi/list'); const d = await r.json();
  $('cur').textContent = 'Đang kết nối: ' + (d.current_ssid || 'N/A') + ' (' + (d.ip || '') + ')';
  const box = $('list'); box.innerHTML = '';
  (d.ssids || []).forEach(it => {
    const row = document.createElement('div'); row.className = 'item';
    const left = document.createElement('div');
    left.textContent = it.ssid;
    if(it.is_current){ const b = document.createElement('span'); b.className='badge'; b.textContent='Đang dùng'; left.appendChild(b); }
    const right = document.createElement('div'); right.style.display='flex'; right.style.gap='6px';
    const b1 = document.createElement('button'); b1.className='btn-s'; b1.textContent='Kết nối';
    b1.onclick = () => doAction('switch', it.index);
    const b2 = document.createElement('button'); b2.className='btn-d'; b2.textContent='Xóa';
    b2.onclick = () => doAction('remove', it.index);
    right.append(b1, b2); row.append(left, right); box.appendChild(row);
  });
}
async function addWifi(connectNow){
  const ssid = $('ssid').value.trim(); const password = $('pwd').value;
  if(!ssid){ $('msg').textContent = 'Vui lòng nhập tên Wi-Fi'; return; }
  $('msg').textContent = 'Đang lưu...';
  const r = await fetch('/wifi/add', {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({ssid, password, connect:connectNow})});
  const d = await r.json();
  $('msg').textContent = d.message || (d.success ? 'Đã lưu!' : 'Lỗi');
  if(d.success && !connectNow){ $('ssid').value=''; $('pwd').value=''; load(); }
}
async function doAction(action, index){
  $('msg').textContent = 'Đang thực hiện...';
  const r = await fetch('/wifi/action', {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({action, index})});
  const d = await r.json();
  $('msg').textContent = d.message || (d.success ? 'Xong!' : 'Lỗi');
  if(d.success && action === 'remove'){ load(); }
}
load();
</script>
</body>
</html>)HTML";

std::string ReadJsonBody(httpd_req_t* req) {
  if (req->content_len <= 0 || req->content_len > 2048) {
    return "";
  }
  std::string body(req->content_len, '\0');
  int received = 0;
  while (received < req->content_len) {
    int n = httpd_req_recv(req, &body[received], req->content_len - received);
    if (n <= 0) break;
    received += n;
  }
  body.resize(received);
  return body;
}

void ScheduleDelayedReboot(int delay_ms) {
  xTaskCreate(
      [](void* arg) {
        int ms = static_cast<int>(reinterpret_cast<intptr_t>(arg));
        vTaskDelay(pdMS_TO_TICKS(ms));
        esp_restart();
      },
      "ota_reboot", 4096,
      reinterpret_cast<void*>(static_cast<intptr_t>(delay_ms)), 5, nullptr);
}

}  // namespace

esp_err_t OtaServer::HandleWifiGet(httpd_req_t* req) {
  httpd_resp_set_type(req, "text/html; charset=utf-8");
  httpd_resp_sendstr(req, kWifiPageHtml);
  return ESP_OK;
}

esp_err_t OtaServer::HandleWifiListGet(httpd_req_t* req) {
  auto& wifi = WifiStation::GetInstance();
  auto& sm = SsidManager::GetInstance();
  std::string current_ssid = wifi.GetSsid();
  std::string ip = wifi.GetIpAddress();

  cJSON* root = cJSON_CreateObject();
  cJSON_AddStringToObject(root, "current_ssid", current_ssid.c_str());
  cJSON_AddStringToObject(root, "ip", ip.c_str());
  cJSON* arr = cJSON_AddArrayToObject(root, "ssids");
  const auto& list = sm.GetSsidList();
  for (size_t i = 0; i < list.size(); ++i) {
    cJSON* item = cJSON_CreateObject();
    cJSON_AddNumberToObject(item, "index", static_cast<int>(i));
    cJSON_AddStringToObject(item, "ssid", list[i].ssid.c_str());
    cJSON_AddBoolToObject(item, "is_current", list[i].ssid == current_ssid);
    cJSON_AddItemToArray(arr, item);
  }
  char* out = cJSON_PrintUnformatted(root);
  httpd_resp_set_type(req, "application/json; charset=utf-8");
  httpd_resp_sendstr(req, out ? out : "{}");
  if (out) free(out);
  cJSON_Delete(root);
  return ESP_OK;
}

esp_err_t OtaServer::HandleWifiAddPost(httpd_req_t* req) {
  std::string body = ReadJsonBody(req);
  cJSON* root = cJSON_Parse(body.c_str());
  if (!root) {
    httpd_resp_set_type(req, "application/json");
    httpd_resp_sendstr(req, "{\"success\":false,\"message\":\"JSON không hợp lệ\"}");
    return ESP_OK;
  }
  cJSON* j_ssid = cJSON_GetObjectItem(root, "ssid");
  cJSON* j_pwd = cJSON_GetObjectItem(root, "password");
  cJSON* j_conn = cJSON_GetObjectItem(root, "connect");
  if (!cJSON_IsString(j_ssid) || strlen(j_ssid->valuestring) == 0) {
    cJSON_Delete(root);
    httpd_resp_set_type(req, "application/json");
    httpd_resp_sendstr(req, "{\"success\":false,\"message\":\"Thiếu tên Wi-Fi\"}");
    return ESP_OK;
  }
  std::string ssid = j_ssid->valuestring;
  std::string pwd = cJSON_IsString(j_pwd) ? j_pwd->valuestring : "";
  bool connect_now = cJSON_IsBool(j_conn) && cJSON_IsTrue(j_conn);
  cJSON_Delete(root);

  auto& sm = SsidManager::GetInstance();
  sm.AddSsid(ssid, pwd);
  const auto& list = sm.GetSsidList();
  for (size_t i = 0; i < list.size(); ++i) {
    if (list[i].ssid == ssid) {
      sm.SetDefaultSsid(static_cast<int>(i));
      break;
    }
  }
  ESP_LOGI(kTag, "Wi-Fi saved via /wifi: %s (connect=%d)", ssid.c_str(), connect_now);

  httpd_resp_set_type(req, "application/json; charset=utf-8");
  if (connect_now) {
    httpd_resp_sendstr(req, "{\"success\":true,\"message\":\"Đã lưu Wi-Fi! Robot đang khởi động lại để kết nối...\"}");
    ScheduleDelayedReboot(1000);
  } else {
    httpd_resp_sendstr(req, "{\"success\":true,\"message\":\"Đã lưu Wi-Fi vào bộ nhớ!\"}");
  }
  return ESP_OK;
}

esp_err_t OtaServer::HandleWifiActionPost(httpd_req_t* req) {
  std::string body = ReadJsonBody(req);
  cJSON* root = cJSON_Parse(body.c_str());
  if (!root) {
    httpd_resp_set_type(req, "application/json");
    httpd_resp_sendstr(req, "{\"success\":false,\"message\":\"JSON không hợp lệ\"}");
    return ESP_OK;
  }
  cJSON* j_act = cJSON_GetObjectItem(root, "action");
  cJSON* j_idx = cJSON_GetObjectItem(root, "index");
  std::string action = cJSON_IsString(j_act) ? j_act->valuestring : "";
  int idx = cJSON_IsNumber(j_idx) ? j_idx->valueint : -1;
  cJSON_Delete(root);

  auto& sm = SsidManager::GetInstance();
  httpd_resp_set_type(req, "application/json; charset=utf-8");

  if (action == "switch") {
    if (idx < 0 || idx >= static_cast<int>(sm.GetSsidList().size())) {
      httpd_resp_sendstr(req, "{\"success\":false,\"message\":\"Index Wi-Fi không hợp lệ\"}");
      return ESP_OK;
    }
    sm.SetDefaultSsid(idx);
    httpd_resp_sendstr(req, "{\"success\":true,\"message\":\"Đang chuyển sang Wi-Fi đã chọn...\"}");
    ScheduleDelayedReboot(1000);
    return ESP_OK;
  }
  if (action == "remove") {
    if (idx < 0 || idx >= static_cast<int>(sm.GetSsidList().size())) {
      httpd_resp_sendstr(req, "{\"success\":false,\"message\":\"Index Wi-Fi không hợp lệ\"}");
      return ESP_OK;
    }
    sm.RemoveSsid(idx);
    httpd_resp_sendstr(req, "{\"success\":true,\"message\":\"Đã xóa Wi-Fi khỏi danh sách.\"}");
    return ESP_OK;
  }
  if (action == "config_ap") {
    Settings settings("wifi", true);
    settings.SetInt("force_ap", 1);
    httpd_resp_sendstr(req, "{\"success\":true,\"message\":\"Đang mở chế độ phát Wi-Fi cấu hình Xiaozhi-XXXX...\"}");
    ScheduleDelayedReboot(1000);
    return ESP_OK;
  }

  httpd_resp_sendstr(req, "{\"success\":false,\"message\":\"Hành động không hợp lệ\"}");
  return ESP_OK;
}

namespace {

const char* kManifestJson = R"JSON({
  "name": "Xiaozhi Control",
  "short_name": "Xiaozhi",
  "start_url": "/",
  "display": "standalone",
  "background_color": "#070b1a",
  "theme_color": "#070b1a"
})JSON";

const char* kDashboardHtml = R"HTML(<!DOCTYPE html>
<html lang="vi">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width,initial-scale=1,maximum-scale=1,user-scalable=no">
<meta name="theme-color" content="#070b1a">
<link rel="manifest" href="/manifest.json">
<title>Xiaozhi Control</title>
<style>
:root{--bg:#070b1a;--card:#111834;--soft:#0b1128;--bd:#23305c;--acc:#00d4b4;--blue:#3b82f6;--red:#ef4444;--warn:#f59e0b;--txt:#eef2ff;--mut:#94a3b8}
*{box-sizing:border-box;-webkit-tap-highlight-color:transparent}
body{margin:0;background:var(--bg);color:var(--txt);font-family:system-ui,-apple-system,sans-serif;padding-bottom:74px}
header{position:sticky;top:0;z-index:10;background:rgba(7,11,26,.92);backdrop-filter:blur(10px);border-bottom:1px solid var(--bd);padding:12px 16px;display:flex;align-items:center;justify-content:space-between}
.brand{font-weight:700;font-size:16px;letter-spacing:.2px}
.pill{font-size:12px;padding:4px 10px;border-radius:999px;background:#0d2a2a;color:var(--acc);border:1px solid #134e4a;display:flex;align-items:center;gap:6px}
.dot{width:7px;height:7px;border-radius:50%;background:var(--acc)}
.dot.off{background:var(--red)}
main{max-width:500px;margin:0 auto;padding:14px}
.tab{display:none}.tab.active{display:block}
.card{background:var(--card);border:1px solid var(--bd);border-radius:14px;padding:14px;margin-bottom:12px}
.title{font-size:14px;font-weight:700;color:#cbd5e1;margin:0 0 10px;display:flex;justify-content:space-between;align-items:center}
.grid{display:grid;grid-template-columns:1fr 1fr;gap:10px}
.stat{background:var(--soft);border:1px solid #1d284d;border-radius:10px;padding:10px}
.stat .k{font-size:11px;color:var(--mut)}.stat .v{font-size:15px;font-weight:700;margin-top:3px;word-break:break-all}
input{width:100%;padding:11px 12px;margin:5px 0;border-radius:10px;border:1px solid #2e3d6e;background:var(--soft);color:#fff;font-size:14px}
button{border:0;border-radius:10px;padding:10px 14px;font-weight:600;font-size:13px;cursor:pointer}
.bp{background:var(--acc);color:#04131c;width:100%}.bs{background:var(--blue);color:#fff}.bd{background:var(--red);color:#fff}.bw{background:var(--warn);color:#111;width:100%}.bg{background:#1e293b;color:#e2e8f0}
.row{display:flex;gap:8px;align-items:center}
.slider{width:100%;accent-color:var(--acc);height:6px;margin:10px 0}
.chips{display:grid;grid-template-columns:1fr 1fr;gap:8px}
.item{display:flex;align-items:center;justify-content:space-between;gap:8px;padding:10px;border-radius:10px;background:var(--soft);margin-bottom:8px;border:1px solid #1e2952}
.badge{font-size:11px;padding:2px 6px;border-radius:6px;background:#064e3b;color:#34d399;margin-left:6px}
.toast{position:fixed;bottom:78px;left:50%;transform:translateX(-50%);background:#1e293b;color:#f8fafc;border:1px solid var(--acc);padding:8px 14px;border-radius:999px;font-size:12px;display:none;z-index:20;max-width:90%;text-align:center}
nav{position:fixed;bottom:0;left:0;right:0;height:62px;background:#0b1124;border-top:1px solid var(--bd);display:grid;grid-template-columns:repeat(4,1fr);z-index:15}
nav button{background:none;color:var(--mut);border-radius:0;display:flex;flex-direction:column;align-items:center;justify-content:center;gap:2px;font-size:11px;padding:4px}
nav button.active{color:var(--acc)}
.ico{font-size:17px;line-height:1}
</style>
</head>
<body>
<header>
  <div class="brand">Xiaozhi Control</div>
  <div class="pill"><span class="dot" id="dot"></span><span id="st">Đang kết nối...</span></div>
</header>
<main>
  <section id="t-home" class="tab active">
    <div class="card">
      <div class="title"><span>Trạng thái trực tiếp</span><span id="ip" style="font-size:12px;color:var(--mut)"></span></div>
      <div class="grid">
        <div class="stat"><div class="k">Wi-Fi</div><div class="v" id="ssid">-</div></div>
        <div class="stat"><div class="k">Sóng (RSSI)</div><div class="v" id="rssi">-</div></div>
        <div class="stat"><div class="k">RAM nội trống</div><div class="v" id="ram">-</div></div>
        <div class="stat"><div class="k">Âm lượng</div><div class="v" id="volv">-</div></div>
      </div>
    </div>
    <div class="card" id="np-card" style="display:none">
      <div class="title"><span>Đang phát</span><button class="bd" style="padding:6px 10px" onclick="ctrl({action:'stop_media'})">Dừng</button></div>
      <div id="np-title" style="font-weight:700;font-size:15px"></div>
      <div id="np-artist" style="font-size:13px;color:var(--mut);margin-top:2px"></div>
    </div>
    <div class="card">
      <div class="title"><span>Điều chỉnh âm lượng</span><span id="volp">70%</span></div>
      <input class="slider" id="vol" type="range" min="0" max="100" value="70" oninput="$('volp').textContent=this.value+'%'" onchange="ctrl({action:'set_volume',volume:+this.value})">
      <div class="row">
        <button class="bg" style="flex:1" onclick="setVol(0)">Tắt tiếng</button>
        <button class="bg" style="flex:1" onclick="setVol(50)">50%</button>
        <button class="bg" style="flex:1" onclick="setVol(70)">70%</button>
        <button class="bg" style="flex:1" onclick="setVol(85)">85%</button>
      </div>
    </div>
  </section>

  <section id="t-media" class="tab">
    <div class="card">
      <div class="title"><span>Mở nhạc nhanh</span></div>
      <input id="song" placeholder="Tên bài hát (vd: Hồng Nhan, Nơi Này Có Anh)">
      <input id="artist" placeholder="Ca sĩ (tùy chọn)">
      <div class="row" style="margin-top:6px">
        <button class="bp" style="flex:2" onclick="playSong()">Phát nhạc</button>
        <button class="bd" style="flex:1" onclick="ctrl({action:'stop_media'})">Dừng</button>
      </div>
    </div>
    <div class="card">
      <div class="title"><span>Radio Việt Nam & Chill (1 chạm)</span></div>
      <div class="chips">
        <button class="bg" onclick="playRadio('VOV1')">VOV1 Thời sự</button>
        <button class="bg" onclick="playRadio('VOV2')">VOV2 Văn hóa</button>
        <button class="bg" onclick="playRadio('VOV3')">VOV3 Âm nhạc</button>
        <button class="bg" onclick="playRadio('HANOI90')">FM Hà Nội 90</button>
        <button class="bg" onclick="playRadio('HANOI96')">FM Hà Nội 96</button>
        <button class="bg" onclick="playRadio('RFI_VN')">RFI Tiếng Việt</button>
        <button class="bg" onclick="playRadio('MRADIO')">M Radio VN</button>
        <button class="bg" onclick="playRadio('LOFI')">Lofi Chill 24/7</button>
        <button class="bg" onclick="playRadio('GROOVE')">Groove Salad</button>
        <button class="bg" onclick="playRadio('LOVE_CAFE')">Love Songs Cafe</button>
      </div>
    </div>
    <div class="card">
      <div class="title"><span>Phát link Radio / MP3 tùy chọn</span></div>
      <input id="rurl" placeholder="https://... (link stream MP3 hoặc AAC)">
      <button class="bs" style="width:100%;margin-top:6px" onclick="playUrl()">Phát từ URL</button>
    </div>
  </section>

  <section id="t-wifi" class="tab">
    <div class="card">
      <div class="title"><span>Wi-Fi đã lưu</span><button class="bg" style="padding:5px 10px" onclick="loadWifi()">Làm mới</button></div>
      <div id="wlist"></div>
    </div>
    <div class="card">
      <div class="title"><span>Thêm Wi-Fi mới (2.4GHz)</span></div>
      <input id="wssid" placeholder="Tên Wi-Fi (SSID)">
      <input id="wpwd" type="password" placeholder="Mật khẩu Wi-Fi">
      <button class="bp" style="margin-top:6px" onclick="addWifi()">Lưu & Kết nối ngay</button>
      <button class="bw" style="margin-top:8px" onclick="wifiAct('config_ap',-1)">Mở AP cấu hình (Xiaozhi-XXXX)</button>
    </div>
  </section>

  <section id="t-sys" class="tab">
    <div class="card">
      <div class="title"><span>Hệ thống & Cập nhật</span></div>
      <div class="row" style="margin-bottom:10px">
        <button class="bs" style="flex:1" onclick="location.href='/ota'">Cập nhật Firmware OTA</button>
        <button class="bg" style="flex:1" onclick="location.href='/assets'">Cập nhật Assets</button>
      </div>
      <button class="bd" style="width:100%" onclick="if(confirm('Khởi động lại robot?'))ctrl({action:'reboot'})">Khởi động lại Robot</button>
    </div>
  </section>
</main>
<div class="toast" id="toast"></div>
<nav>
  <button class="active" onclick="go('home',this)"><span class="ico">&#9673;</span><span>Tổng quan</span></button>
  <button onclick="go('media',this)"><span class="ico">&#9835;</span><span>Nhạc</span></button>
  <button onclick="go('wifi',this);loadWifi()"><span class="ico">&#9678;</span><span>Wi-Fi</span></button>
  <button onclick="go('sys',this)"><span class="ico">&#9881;</span><span>Hệ thống</span></button>
</nav>
<script>
const $ = id => document.getElementById(id);
let toastT;
function msg(t){ const el=$('toast'); el.textContent=t; el.style.display='block'; clearTimeout(toastT); toastT=setTimeout(()=>el.style.display='none',2800); }
function go(name,btn){
  document.querySelectorAll('.tab').forEach(e=>e.classList.remove('active'));
  document.querySelectorAll('nav button').forEach(e=>e.classList.remove('active'));
  $('t-'+name).classList.add('active'); btn.classList.add('active');
}
async function ctrl(payload){
  try{
    const r = await fetch('/api/control',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(payload)});
    const d = await r.json(); msg(d.message || (d.success?'Xong':'Lỗi')); poll();
  }catch(e){ msg('Mất kết nối tới robot'); }
}
function setVol(v){ $('vol').value=v; $('volp').textContent=v+'%'; ctrl({action:'set_volume',volume:v}); }
function playSong(){
  const song=$('song').value.trim(), artist=$('artist').value.trim();
  if(!song){ msg('Nhập tên bài hát trước'); return; }
  ctrl({action:'play_music',song,artist});
}
function playRadio(station){ ctrl({action:'play_radio',station}); }
function playUrl(){
  const url=$('rurl').value.trim();
  if(!url){ msg('Dán link stream vào trước'); return; }
  ctrl({action:'play_radio_url',url});
}
async function poll(){
  try{
    const r = await fetch('/api/status'); const d = await r.json();
    $('dot').classList.remove('off');
    $('st').textContent = d.is_playing ? 'Đang phát nhạc' : (d.state_label || 'Online');
    $('ip').textContent = d.ip || '';
    $('ssid').textContent = d.ssid || '-';
    $('rssi').textContent = (d.rssi!==undefined?d.rssi+' dBm':'-');
    $('ram').textContent = (d.free_sram_kb!==undefined?d.free_sram_kb+' KB':'-');
    $('volv').textContent = d.volume+'%';
    if(document.activeElement!==$('vol')){ $('vol').value=d.volume; $('volp').textContent=d.volume+'%'; }
    if(d.is_playing){
      $('np-card').style.display='block';
      $('np-title').textContent = d.song_title || 'Đang phát âm thanh';
      $('np-artist').textContent = d.song_artist || '';
    } else { $('np-card').style.display='none'; }
  }catch(e){ $('dot').classList.add('off'); $('st').textContent='Mất kết nối'; }
}
async function loadWifi(){
  try{
    const r = await fetch('/wifi/list'); const d = await r.json();
    const box = $('wlist'); box.innerHTML = '';
    (d.ssids||[]).forEach(it=>{
      const row=document.createElement('div'); row.className='item';
      const l=document.createElement('div'); l.textContent=it.ssid;
      if(it.is_current){ const b=document.createElement('span'); b.className='badge'; b.textContent='Đang dùng'; l.appendChild(b); }
      const rt=document.createElement('div'); rt.className='row';
      const b1=document.createElement('button'); b1.className='bs'; b1.textContent='Kết nối'; b1.onclick=()=>wifiAct('switch',it.index);
      const b2=document.createElement('button'); b2.className='bd'; b2.textContent='Xóa'; b2.onclick=()=>wifiAct('remove',it.index);
      rt.append(b1,b2); row.append(l,rt); box.appendChild(row);
    });
  }catch(e){ msg('Không tải được danh sách Wi-Fi'); }
}
async function addWifi(){
  const ssid=$('wssid').value.trim(), password=$('wpwd').value;
  if(!ssid){ msg('Nhập tên Wi-Fi'); return; }
  const r=await fetch('/wifi/add',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({ssid,password,connect:true})});
  const d=await r.json(); msg(d.message||'Đã lưu');
}
async function wifiAct(action,index){
  const r=await fetch('/wifi/action',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({action,index})});
  const d=await r.json(); msg(d.message||'Xong');
  if(d.success && action==='remove') loadWifi();
}
poll(); setInterval(poll, 2500);
</script>
</body>
</html>)HTML";

const char* DeviceStateLabel(DeviceState st) {
  switch (st) {
    case kDeviceStateIdle: return "Sẵn sàng";
    case kDeviceStateListening: return "Đang lắng nghe";
    case kDeviceStateSpeaking: return "Đang nói";
    case kDeviceStateConnecting: return "Đang kết nối";
    case kDeviceStateStarting: return "Đang khởi động";
    case kDeviceStateUpgrading: return "Đang cập nhật";
    case kDeviceStateActivating: return "Đang kích hoạt";
    default: return "Online";
  }
}

}  // namespace

esp_err_t OtaServer::HandleDashboardGet(httpd_req_t* req) {
  httpd_resp_set_type(req, "text/html; charset=utf-8");
  httpd_resp_sendstr(req, kDashboardHtml);
  return ESP_OK;
}

esp_err_t OtaServer::HandleManifestGet(httpd_req_t* req) {
  httpd_resp_set_type(req, "application/manifest+json; charset=utf-8");
  httpd_resp_sendstr(req, kManifestJson);
  return ESP_OK;
}

esp_err_t OtaServer::HandleApiStatusGet(httpd_req_t* req) {
  auto& app = Application::GetInstance();
  auto& board = Board::GetInstance();
  auto& wifi = WifiStation::GetInstance();
  auto* codec = board.GetAudioCodec();
  auto* display = board.GetDisplay();
  auto* music = app.GetMusic();

  DeviceState st = app.GetDeviceState();
  bool playing = app.IsMediaPlaying();
  int volume = codec ? codec->output_volume() : 70;
  size_t free_sram_kb = heap_caps_get_free_size(MALLOC_CAP_INTERNAL) / 1024;
  size_t min_free_sram_kb = heap_caps_get_minimum_free_size(MALLOC_CAP_INTERNAL) / 1024;
  int64_t uptime_s = esp_timer_get_time() / 1000000LL;
  const char* rst_str = "UNKNOWN";
  switch (esp_reset_reason()) {
    case ESP_RST_POWERON: rst_str = "POWERON"; break;
    case ESP_RST_EXT: rst_str = "EXT"; break;
    case ESP_RST_SW: rst_str = "SW"; break;
    case ESP_RST_PANIC: rst_str = "PANIC"; break;
    case ESP_RST_INT_WDT: rst_str = "INT_WDT"; break;
    case ESP_RST_TASK_WDT: rst_str = "TASK_WDT"; break;
    case ESP_RST_WDT: rst_str = "WDT"; break;
    case ESP_RST_DEEPSLEEP: rst_str = "DEEPSLEEP"; break;
    case ESP_RST_BROWNOUT: rst_str = "BROWNOUT"; break;
    case ESP_RST_SDIO: rst_str = "SDIO"; break;
    case ESP_RST_USB: rst_str = "USB"; break;
    default: break;
  }
  int bat_level = -1;
  bool bat_charging = false;
  bool bat_discharging = false;
  bool bat_ok = board.GetBatteryLevel(bat_level, bat_charging, bat_discharging);

  cJSON* root = cJSON_CreateObject();
  cJSON_AddNumberToObject(root, "state", static_cast<int>(st));
  cJSON_AddStringToObject(root, "state_label", DeviceStateLabel(st));
  cJSON_AddStringToObject(root, "ssid", wifi.GetSsid().c_str());
  cJSON_AddStringToObject(root, "ip", wifi.GetIpAddress().c_str());
  cJSON_AddNumberToObject(root, "rssi", wifi.GetRssi());
  cJSON_AddNumberToObject(root, "free_sram_kb", static_cast<int>(free_sram_kb));
  cJSON_AddNumberToObject(root, "min_free_sram_kb", static_cast<int>(min_free_sram_kb));
  cJSON_AddNumberToObject(root, "uptime_s", static_cast<double>(uptime_s));
  cJSON_AddStringToObject(root, "reset_reason", rst_str);
  cJSON_AddNumberToObject(root, "volume", volume);
  cJSON_AddBoolToObject(root, "battery_supported", bat_ok);
  cJSON_AddNumberToObject(root, "battery_level", bat_level);
  cJSON_AddBoolToObject(root, "battery_charging", bat_charging);
  cJSON_AddBoolToObject(root, "is_playing", playing);
  cJSON_AddStringToObject(root, "song_title", (music && playing) ? music->GetTitle().c_str() : "");
  cJSON_AddStringToObject(root, "song_artist", (music && playing) ? music->GetArtist().c_str() : "");
  cJSON_AddNumberToObject(root, "song_position_ms", (music && playing) ? static_cast<double>(music->GetPositionMs()) : 0);
  cJSON_AddNumberToObject(root, "song_duration_ms", (music && playing) ? static_cast<double>(music->GetDurationMs()) : 0);
  cJSON_AddStringToObject(root, "eye_style", display ? display->GetEyeStyle() : "");
  cJSON_AddStringToObject(root, "display_mode", display ? display->GetDisplayMode() : "");
  cJSON_AddStringToObject(root, "clock_style", display ? display->GetClockStyle() : "");
  cJSON_AddStringToObject(root, "screen_type", (display && display->width() >= 200) ? "lcd" : "oled");
  cJSON_AddNumberToObject(root, "screen_width", display ? display->width() : 0);
  cJSON_AddNumberToObject(root, "screen_height", display ? display->height() : 0);
  auto* bl = board.GetBacklight();
  int brightness_val = bl ? static_cast<int>(bl->brightness()) : (display ? display->GetBrightness() : 80);
  cJSON_AddNumberToObject(root, "brightness", brightness_val);
  auto* led = board.GetLed();
  cJSON_AddBoolToObject(root, "led_enabled", led ? led->IsEnabled() : false);

  char* out = cJSON_PrintUnformatted(root);
  httpd_resp_set_type(req, "application/json; charset=utf-8");
  httpd_resp_sendstr(req, out ? out : "{}");
  if (out) free(out);
  cJSON_Delete(root);
  return ESP_OK;
}

esp_err_t OtaServer::HandleApiControlPost(httpd_req_t* req) {
  std::string body = ReadJsonBody(req);
  cJSON* root = cJSON_Parse(body.c_str());
  httpd_resp_set_type(req, "application/json; charset=utf-8");
  if (!root) {
    httpd_resp_sendstr(req, "{\"success\":false,\"message\":\"JSON không hợp lệ\"}");
    return ESP_OK;
  }
  cJSON* j_act = cJSON_GetObjectItem(root, "action");
  std::string action = cJSON_IsString(j_act) ? j_act->valuestring : "";

  if (action == "set_volume") {
    cJSON* j_vol = cJSON_GetObjectItem(root, "volume");
    int vol = cJSON_IsNumber(j_vol) ? std::clamp(j_vol->valueint, 0, 100) : 70;
    cJSON_Delete(root);
    auto* codec = Board::GetInstance().GetAudioCodec();
    if (codec) codec->SetOutputVolume(vol);
    char resp[96];
    snprintf(resp, sizeof(resp), "{\"success\":true,\"message\":\"Âm lượng: %d%%\"}", vol);
    httpd_resp_sendstr(req, resp);
    return ESP_OK;
  }

  if (action == "stop_media") {
    cJSON_Delete(root);
    xTaskCreate(
        [](void*) {
          Application::GetInstance().StopAllMedia();
          vTaskDelete(nullptr);
        },
        "web_stop", 4096, nullptr, 5, nullptr);
    httpd_resp_sendstr(req, "{\"success\":true,\"message\":\"Đã dừng phát nhạc/radio\"}");
    return ESP_OK;
  }

  if (action == "play_music") {
    cJSON* j_song = cJSON_GetObjectItem(root, "song");
    cJSON* j_art = cJSON_GetObjectItem(root, "artist");
    std::string song = cJSON_IsString(j_song) ? j_song->valuestring : "";
    std::string artist = cJSON_IsString(j_art) ? j_art->valuestring : "";
    cJSON_Delete(root);
    if (song.empty()) {
      httpd_resp_sendstr(req, "{\"success\":false,\"message\":\"Thiếu tên bài hát\"}");
      return ESP_OK;
    }
    struct MusicArgs {
      std::string song;
      std::string artist;
    };
    auto* args = new MusicArgs{song, artist};
    if (xTaskCreateWithCaps(
            [](void* p) {
              auto* a = static_cast<MusicArgs*>(p);
              Application::GetInstance().PlayMusic(a->song, a->artist);
              delete a;
              vTaskDeleteWithCaps(nullptr);
            },
            "web_music", 8192, args, 5, nullptr, MALLOC_CAP_SPIRAM | MALLOC_CAP_8BIT) != pdPASS &&
        xTaskCreate(
            [](void* p) {
              auto* a = static_cast<MusicArgs*>(p);
              Application::GetInstance().PlayMusic(a->song, a->artist);
              delete a;
              vTaskDelete(nullptr);
            },
            "web_music", 6144, args, 5, nullptr) != pdPASS) {
      delete args;
      httpd_resp_sendstr(req, "{\"success\":false,\"message\":\"Không tạo được tác vụ phát nhạc\"}");
      return ESP_OK;
    }
    httpd_resp_sendstr(req, "{\"success\":true,\"message\":\"Đang tìm và mở bài hát...\"}");
    return ESP_OK;
  }

  if (action == "play_radio") {
    cJSON* j_st = cJSON_GetObjectItem(root, "station");
    std::string station = cJSON_IsString(j_st) ? j_st->valuestring : "";
    cJSON_Delete(root);
    if (station.empty()) {
      httpd_resp_sendstr(req, "{\"success\":false,\"message\":\"Thiếu tên kênh radio\"}");
      return ESP_OK;
    }
    auto* st_arg = new std::string(station);
    if (xTaskCreate(
            [](void* p) {
              auto* s = static_cast<std::string*>(p);
              Application::GetInstance().PlayRadio(*s);
              delete s;
              vTaskDelete(nullptr);
            },
            "web_radio", 8192, st_arg, 5, nullptr) != pdPASS) {
      delete st_arg;
      httpd_resp_sendstr(req, "{\"success\":false,\"message\":\"Không tạo được tác vụ radio\"}");
      return ESP_OK;
    }
    httpd_resp_sendstr(req, "{\"success\":true,\"message\":\"Đang mở kênh Radio...\"}");
    return ESP_OK;
  }

  if (action == "play_radio_url") {
    cJSON* j_url = cJSON_GetObjectItem(root, "url");
    std::string url = cJSON_IsString(j_url) ? j_url->valuestring : "";
    cJSON_Delete(root);
    if (url.empty()) {
      httpd_resp_sendstr(req, "{\"success\":false,\"message\":\"Thiếu URL stream\"}");
      return ESP_OK;
    }
    auto* url_arg = new std::string(url);
    if (xTaskCreate(
            [](void* p) {
              auto* u = static_cast<std::string*>(p);
              Application::GetInstance().PlayRadioUrl(*u, "Custom Stream");
              delete u;
              vTaskDelete(nullptr);
            },
            "web_rurl", 8192, url_arg, 5, nullptr) != pdPASS) {
      delete url_arg;
      httpd_resp_sendstr(req, "{\"success\":false,\"message\":\"Không tạo được tác vụ phát URL\"}");
      return ESP_OK;
    }
    httpd_resp_sendstr(req, "{\"success\":true,\"message\":\"Đang mở luồng âm thanh...\"}");
    return ESP_OK;
  }

  if (action == "set_eye_style") {
    cJSON* j_style = cJSON_GetObjectItem(root, "style");
    std::string style = cJSON_IsString(j_style) ? j_style->valuestring : "";
    cJSON_Delete(root);
    auto* display = Board::GetInstance().GetDisplay();
    if (!display || !display->SetEyeStyle(style.c_str())) {
      httpd_resp_sendstr(req, "{\"success\":false,\"message\":\"Kiểu mắt không hợp lệ (otto hoặc pika)\"}");
      return ESP_OK;
    }
    const char* applied = display->GetEyeStyle();
    char resp[128];
    snprintf(resp, sizeof(resp), "{\"success\":true,\"eye_style\":\"%s\",\"message\":\"Đã đổi kiểu mắt: %s\"}",
             applied, applied);
    httpd_resp_sendstr(req, resp);
    return ESP_OK;
  }

  if (action == "set_display_mode") {
    cJSON* j_mode = cJSON_GetObjectItem(root, "mode");
    std::string mode = cJSON_IsString(j_mode) ? j_mode->valuestring : "";
    cJSON_Delete(root);
    auto* display = Board::GetInstance().GetDisplay();
    if (!display || !display->SetDisplayMode(mode.c_str())) {
      httpd_resp_sendstr(req, "{\"success\":false,\"message\":\"Chế độ hiển thị không hợp lệ (face hoặc wechat)\"}");
      return ESP_OK;
    }
    const char* applied = display->GetDisplayMode();
    char resp[128];
    snprintf(resp, sizeof(resp), "{\"success\":true,\"display_mode\":\"%s\",\"message\":\"Đã đổi chế độ màn hình: %s\"}",
             applied, applied);
    httpd_resp_sendstr(req, resp);
    return ESP_OK;
  }

  if (action == "set_clock_style") {
    cJSON* j_style = cJSON_GetObjectItem(root, "style");
    std::string style = cJSON_IsString(j_style) ? j_style->valuestring : "";
    cJSON_Delete(root);
    auto* display = Board::GetInstance().GetDisplay();
    if (!display || !display->SetClockStyle(style.c_str())) {
      httpd_resp_sendstr(req, "{\"success\":false,\"message\":\"Mẫu đồng hồ không hợp lệ (bot, braun, chrono, swiss, orbit, retro, 0-5)\"}");
      return ESP_OK;
    }
    const char* applied = display->GetClockStyle();
    const char* mode = display->GetDisplayMode();
    char resp[160];
    snprintf(resp, sizeof(resp), "{\"success\":true,\"display_mode\":\"%s\",\"clock_style\":\"%s\",\"message\":\"Mặt đồng hồ: %s\"}",
             mode ? mode : "clock", applied ? applied : "", applied ? applied : "");
    httpd_resp_sendstr(req, resp);
    return ESP_OK;
  }

  if (action == "set_brightness") {
    cJSON* j_br = cJSON_GetObjectItem(root, "brightness");
    int pct = cJSON_IsNumber(j_br) ? std::clamp(j_br->valueint, 0, 100) : 80;
    cJSON_Delete(root);
    auto& board = Board::GetInstance();
    auto* display = board.GetDisplay();
    auto* bl = board.GetBacklight();
    bool ok = false;
    if (display && display->SetBrightness(pct)) {
      ok = true;
    } else if (bl) {
      bl->SetBrightness(static_cast<uint8_t>(pct), true);
      ok = true;
    }
    if (!ok) {
      httpd_resp_sendstr(req, "{\"success\":false,\"message\":\"Không thể chỉnh độ sáng màn hình\"}");
      return ESP_OK;
    }
    char resp[128];
    snprintf(resp, sizeof(resp), "{\"success\":true,\"brightness\":%d,\"message\":\"Độ sáng màn hình: %d%%\"}",
             pct, pct);
    httpd_resp_sendstr(req, resp);
    return ESP_OK;
  }

  if (action == "set_led") {
    cJSON* j_en = cJSON_GetObjectItem(root, "enabled");
    bool enabled = cJSON_IsBool(j_en) ? cJSON_IsTrue(j_en) : false;
    cJSON_Delete(root);
    auto* led = Board::GetInstance().GetLed();
    if (!led) {
      httpd_resp_sendstr(req, "{\"success\":false,\"message\":\"Board không hỗ trợ LED RGB\"}");
      return ESP_OK;
    }
    led->SetEnabled(enabled);
    char resp[128];
    snprintf(resp, sizeof(resp), "{\"success\":true,\"led_enabled\":%s,\"message\":\"Đèn RGB: %s\"}",
             enabled ? "true" : "false", enabled ? "BẬT" : "TẮT");
    httpd_resp_sendstr(req, resp);
    return ESP_OK;
  }

  if (action == "set_ota_url") {
    cJSON* j_url = cJSON_GetObjectItem(root, "url");
    std::string url = cJSON_IsString(j_url) ? j_url->valuestring : "";
    cJSON_Delete(root);
    Settings wifi_settings("wifi", true);
    if (url.empty()) {
      wifi_settings.EraseKey("ota_url");
      httpd_resp_sendstr(req, "{\"success\":true,\"ota_url\":\"\",\"message\":\"Đã chuyển về Xiaozhi Cloud mặc định, đang khởi động lại...\"}");
    } else {
      wifi_settings.SetString("ota_url", url);
      httpd_resp_sendstr(req, "{\"success\":true,\"message\":\"Đã chuyển sang Server giọng Hải Đăng cục bộ, đang khởi động lại...\"}");
    }
    ScheduleDelayedReboot(1200);
    return ESP_OK;
  }

  if (action == "reboot") {
    cJSON_Delete(root);
    httpd_resp_sendstr(req, "{\"success\":true,\"message\":\"Robot đang khởi động lại...\"}");
    ScheduleDelayedReboot(1000);
    return ESP_OK;
  }

  cJSON_Delete(root);
  httpd_resp_sendstr(req, "{\"success\":false,\"message\":\"Lệnh không hỗ trợ\"}");
  return ESP_OK;
}

}  // namespace ota