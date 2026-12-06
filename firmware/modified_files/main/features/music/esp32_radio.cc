/**
 * @file esp32_radio.cc
 * @brief Internet radio player  supports AAC and MP3 streams.
 *
 * Inherits AudioStreamPlayer for streaming, decoding and playback.
 * Adds: preset station list, station search, volume per station,
 *       decoder type auto-detection.
 */

#include "esp32_radio.h"
#include "board.h"
#include "audio/audio_codec.h"

#include <esp_log.h>
#include <algorithm>
#include <cctype>

static const char* TAG = "Esp32Radio";

/* ================================================================== */
/*  Constructor / Destructor                                          */
/* ================================================================== */

Esp32Radio::Esp32Radio()
    : AudioStreamPlayer(),
      station_name_displayed_(false),
      current_station_volume_(RADIO_DEFAULT_VOLUME)
{
}

Esp32Radio::~Esp32Radio()
{
    ESP_LOGI(TAG, "Destroying Esp32Radio");
    Stop();
    ESP_LOGI(TAG, "Esp32Radio destroyed");
}

void Esp32Radio::Initialize(AudioCodec* codec)
{
    if (codec) {
        SetAudioCodec(codec);
    }
    InitializeRadioStations();
    ESP_LOGI(TAG, "Radio player initialised with %d stations (codec=%s)",
             (int)radio_stations_.size(), codec ? "direct" : "app-pipeline");
}

/* ================================================================== */
/*  Station presets                                                    */
/* ================================================================== */

void Esp32Radio::InitializeRadioStations()
{
    /* === VOV - National channels (verified live direct AAC+) === */
    radio_stations_["VOV1"]         = RadioStation("VOV 1 - Thời sự",            "http://media.kythuatvov.vn:7001/;",                                   "Tin tức & thời sự quốc gia",        "News/Talk",     4.5f);
    radio_stations_["VOV2"]         = RadioStation("VOV 2 - Văn hóa",            "http://media.kythuatvov.vn:7003/;",                                   "Văn hóa - giáo dục - xã hội",       "Culture",       4.0f);
    radio_stations_["VOV3"]         = RadioStation("VOV 3 - Âm nhạc",            "http://media.kythuatvov.vn:7005/;",                                   "Nhạc & giải trí tổng hợp",          "Music",         4.4f);
    radio_stations_["VOV5"]         = RadioStation("VOV 5 - Đối ngoại",          "http://media.kythuatvov.vn:7007/;",                                   "Kênh tiếng Việt & quốc tế",         "International", 4.1f);

    /* === Vietnam FM & Entertainment (verified live) === */
    radio_stations_["HANOI90"]      = RadioStation("FM Hà Nội 90 MHz",           "http://14.162.146.90:8000/HANOI90",                                   "Đài Phát thanh Hà Nội 90 MHz",      "News/Music",    4.5f);
    radio_stations_["HANOI96"]      = RadioStation("FM Hà Nội 96 MHz",           "http://222.252.21.96:8000/HANOI96",                                   "Đài Phát thanh Hà Nội 96 MHz",      "News/Music",    4.5f);
    radio_stations_["RFI_VN"]       = RadioStation("RFI Tiếng Việt",             "https://rfienvietnamien64k.ice.infomaniak.ch/rfienvietnamien-64.mp3", "Tin tức quốc tế tiếng Việt",        "News",          4.4f);
    radio_stations_["MRADIO"]       = RadioStation("M Radio Giải Trí VN",        "https://stream-37.zeno.fm/4q7y9hvkp2zuv",                             "Âm nhạc & giải trí Việt Nam",       "Music",         4.5f);
    radio_stations_["HANOI_INDIE"]  = RadioStation("Hà Nội Community Radio",     "https://ha-noi-community-radio.radiocult.fm/stream",                  "Nhạc Indie & điện tử Hà Nội",       "Indie",         4.2f);

    /* === Lofi, Chill & International 24/7 (verified live) === */
    radio_stations_["LOFI"]         = RadioStation("Lofi Chill 24/7",            "https://play.streamafrica.net/lofiradio",                             "Nhạc Lofi tập trung & thư giãn",    "Lofi",          4.5f);
    radio_stations_["GROOVE"]       = RadioStation("SomaFM Groove Salad",        "http://ice1.somafm.com/groovesalad-128-aac",                          "Chillout & Downtempo không lời",    "Chill",         4.5f);
    radio_stations_["AMBIENT"]      = RadioStation("SomaFM Ambient",             "http://ice1.somafm.com/dronezone-128-aac",                            "Nhạc nền thư giãn sâu",             "Ambient",       4.2f);
    radio_stations_["LOVE_CAFE"]    = RadioStation("Love Songs Cafe",            "http://listen.57fm.com/lscafe",                                       "Tình khúc nhẹ nhàng 24/7",          "Easy",          4.4f);
    radio_stations_["ASIA_8090"]    = RadioStation("Asia 80s & 90s",             "https://kcradio.asia/stream/80s90s",                                  "Nhạc châu Á thập niên 80-90",       "Retro",         4.3f);

    ESP_LOGI(TAG, "Initialised %d radio stations", (int)radio_stations_.size());
}

/* ================================================================== */
/*  Decoder-type heuristic                                            */
/* ================================================================== */

AudioDecoderType Esp32Radio::GuessDecoderType(const std::string& url) const
{
    std::string lower = url;
    std::transform(lower.begin(), lower.end(), lower.begin(), ::tolower);

    /* Known AAC/AAC+ hosts */
    if (lower.find("vovmedia.vn") != std::string::npos ||
        lower.find("kythuatvov.vn") != std::string::npos ||
        lower.find("somafm.com") != std::string::npos ||
        lower.find("4q7y9hvkp2zuv") != std::string::npos ||
        lower.find(".aac") != std::string::npos ||
        lower.find("-aac") != std::string::npos ||
        lower.find("aacp") != std::string::npos ||
        lower.find("aac+") != std::string::npos) {
        return AudioDecoderType::AAC;
    }

    /* Known MP3 hosts and extensions */
    if (lower.find(".mp3") != std::string::npos ||
        lower.find("hanoi90") != std::string::npos ||
        lower.find("hanoi96") != std::string::npos ||
        lower.find("lofiradio") != std::string::npos ||
        lower.find("lscafe") != std::string::npos ||
        lower.find("kcradio.asia") != std::string::npos ||
        lower.find("radiocult.fm") != std::string::npos) {
        return AudioDecoderType::MP3;
    }

    /* Default to MP3 for generic Icecast/Shoutcast streams */
    ESP_LOGW(TAG, "Cannot determine stream type from URL, defaulting to MP3");
    return AudioDecoderType::MP3;
}

/* ================================================================== */
/*  PlayStation  find station by name/key                            */
/* ================================================================== */

bool Esp32Radio::PlayStation(const std::string& station_name)
{
    ESP_LOGI(TAG, "PlayRadio: %s", station_name.c_str());

    std::string lower_input = station_name;
    std::transform(lower_input.begin(), lower_input.end(), lower_input.begin(), ::tolower);

    /* 1) Search by display name (partial, case-insensitive) */
    for (const auto& kv : radio_stations_) {
        std::string lower_name = kv.second.name;
        std::transform(lower_name.begin(), lower_name.end(), lower_name.begin(), ::tolower);

        if (lower_name.find(lower_input) != std::string::npos ||
            lower_input.find(lower_name) != std::string::npos) {
            ESP_LOGI(TAG, "Matched display name: '%s' -> %s (vol=%.1f)",
                     station_name.c_str(), kv.second.name.c_str(), kv.second.volume);
            current_station_volume_ = kv.second.volume;
            return PlayUrl(kv.second.url, kv.second.name);
        }
    }

    /* 2) Exact key match */
    auto it = radio_stations_.find(station_name);
    if (it != radio_stations_.end()) {
        current_station_volume_ = it->second.volume;
        return PlayUrl(it->second.url, it->second.name);
    }

    /* 3) Key match (case-insensitive) */
    for (const auto& kv : radio_stations_) {
        std::string lower_key = kv.first;
        std::transform(lower_key.begin(), lower_key.end(), lower_key.begin(), ::tolower);
        if (lower_key == lower_input) {
            current_station_volume_ = kv.second.volume;
            return PlayUrl(kv.second.url, kv.second.name);
        }
    }

    /* 4) Vietnamese phonetic / keyword matching */
    static const std::vector<std::pair<std::string, std::string>> keyword_map = {
        {"tây nguyên", "VOV4_TAYNGUYEN"},
        {"tay nguyen", "VOV4_TAYNGUYEN"},
        {"giao thông", "VOV_GT_HN"},
        {"mê kông"   , "VOV_MEKONG"},
        {"mekong"    , "VOV_MEKONG"},
    };

    for (const auto& pair : keyword_map) {
        if (lower_input.find(pair.first) != std::string::npos) {
            auto found = radio_stations_.find(pair.second);
            if (found != radio_stations_.end()) {
                current_station_volume_ = found->second.volume;
                return PlayUrl(found->second.url, found->second.name);
            }
        }
    }

    /* 5) VOV + number shorthand */
    if (lower_input.find("vov") != std::string::npos) {
        for (char c = '1'; c <= '5'; ++c) {
            if (lower_input.find(c) != std::string::npos) {
                std::string key = "VOV" + std::string(1, c);
                auto found = radio_stations_.find(key);
                if (found != radio_stations_.end()) {
                    current_station_volume_ = found->second.volume;
                    return PlayUrl(found->second.url, found->second.name);
                }
            }
        }
        /* Default to VOV1 for generic "vov" */
        auto vov1 = radio_stations_.find("VOV1");
        if (vov1 != radio_stations_.end()) {
            current_station_volume_ = vov1->second.volume;
            return PlayUrl(vov1->second.url, vov1->second.name);
        }
    }

    ESP_LOGE(TAG, "Station not found: '%s'", station_name.c_str());
    return false;
}

/* ================================================================== */
/*  PlayUrl                                                           */
/* ================================================================== */

bool Esp32Radio::PlayUrl(const std::string& radio_url, const std::string& station_name)
{
    if (radio_url.empty()) {
        ESP_LOGE(TAG, "Radio URL is empty");
        return false;
    }

    ESP_LOGI(TAG, "PlayUrl: %s (%s)",
             station_name.empty() ? "Custom URL" : station_name.c_str(),
             radio_url.c_str());

    Stop();

    current_station_url_  = radio_url;
    current_station_name_ = station_name.empty() ? "Custom Radio" : station_name;
    station_name_displayed_ = false;

    if (current_station_volume_ <= 0.0f) {
        current_station_volume_ = RADIO_DEFAULT_VOLUME;
    }
    SetVolume(current_station_volume_);

    /* Auto-detect decoder type */
    AudioDecoderType dtype = GuessDecoderType(radio_url);
    ESP_LOGI(TAG, "Using decoder: %s", (dtype == AudioDecoderType::AAC) ? "AAC" : "MP3");

    return StartStream(radio_url, dtype);
}

/* ================================================================== */
/*  Stop                                                              */
/* ================================================================== */

bool Esp32Radio::Stop()
{
    if (!IsPlaying() && !IsDownloading()) {
        return true;
    }

    ESP_LOGI(TAG, "Stopping radio");
    return StopStream();
}

/* ================================================================== */
/*  GetStationList                                                    */
/* ================================================================== */

std::vector<std::string> Esp32Radio::GetStationList() const
{
    std::vector<std::string> list;
    list.reserve(radio_stations_.size());
    for (const auto& kv : radio_stations_) {
        list.push_back(kv.first + " - " + kv.second.name);
    }
    return list;
}

/* ================================================================== */
/*  AudioStreamPlayer hooks                                           */
/* ================================================================== */

void Esp32Radio::OnStreamInfoReady(int sample_rate, int bits_per_sample, int channels, int bitrate, int frame_size)
{
    ESP_LOGI(TAG, "Stream info: %s, %d Hz, %d bit, %d ch, %d kbps, %d frame size",
             current_station_name_.c_str(), sample_rate, bits_per_sample, channels, bitrate, frame_size);
}

void Esp32Radio::OnDisplayReady()
{
    /* Display is now handled externally via Application callbacks */
    ESP_LOGD(TAG, "Display ready for station: %s", current_station_name_.c_str());
    station_name_displayed_ = true;
}

bool Esp32Radio::OnPlaybackFinishedAndContinue()
{
    ESP_LOGI(TAG, "Radio playback finished");
    return false;
}
