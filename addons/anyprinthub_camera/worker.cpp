// One isolated receive-only SDK connection. The parent owns its lifetime and pipes.
#include <agora_service.h>
#include <agora_rtc_conn.h>
#include <agora_local_user.h>
#include <atomic>
#include <csignal>
#include <cstdio>
#include <cstring>
#include <iostream>
#include <mutex>
#include <string>
#include <unistd.h>

namespace {
std::atomic<bool> failed{false};
volatile std::sig_atomic_t stopping = 0;
std::mutex output;
uint32_t publisher = 0;
std::string target_uid;
bool started = false;
FILE *video = nullptr;

int frame(AGORA_HANDLE, uid_t uid, const uint8_t *data, size_t len,
          const encoded_video_frame_info *info) {
    std::lock_guard<std::mutex> guard(output);
    if (!uid || (publisher && uid != publisher)) return 0;
    if (!data || len < 4 || len > 4 * 1024 * 1024 || !info || info->codec_type != 2 ||
        data[0] || data[1] || (data[2] != 1 && (data[2] || data[3] != 1))) {
        failed = true; // Only Annex B H.264. Never fall back to raw decoding.
        return 0;
    }
    if (!started) {
        publisher = uid;
        fputc(1, video); // First valid access unit. The muxer timestamps arrivals.
        started = true;
    }
    if (fwrite(data, 1, len, video) != len || fflush(video)) failed = true;
    return !failed;
}

int run(bool check) {
    // All values arrive through a private anonymous pipe, never argv or environment.
    std::string app, channel, token, user, device, key, mode, salt;
    for (auto *value : {&app, &channel, &token, &user, &device, &key, &mode, &salt}) {
        if (!std::getline(std::cin, *value) || value->empty() || value->size() > 8192) return 2;
    }
    if ((mode != "7" && mode != "8") || salt.size() != 64) return 2;
    publisher = static_cast<uint32_t>(std::stoul(device));
    if (publisher) target_uid = device;
    encryption_config encryption{};
    encryption.encryption_mode = std::stoi(mode);
    encryption.encryption_key = key.c_str();
    for (size_t i = 0; i < 32; ++i)
        encryption.encryption_kdf_salt[i] = std::stoul(salt.substr(2*i, 2), nullptr, 16);

    agora_service_config config{};
    config.enable_video = 1;
    config.app_id = app.c_str();
    config.channel_profile = 1; // Live broadcast
    config.area_code = 0xffffffff;
    config.log_level = 0;
    config.log_file_path = "/dev/null";
    config.data_dir = config.config_dir = ".";
    auto service = agora_service_create();
    if (!service || agora_service_initialize(service, &config)) return 3;
    rtc_conn_config settings{};
    settings.channel_profile = 1;
    // Match the visible live host used by the browser. Never publish tracks.
    settings.client_role_type = 1;
    auto conn = agora_rtc_conn_create(service, &settings);
    if (!conn || agora_rtc_conn_enable_encryption(conn, 1, &encryption)) return 4;
    auto local = agora_rtc_conn_get_local_user(conn);
    video_encoded_frame_observer callbacks{};
    callbacks.on_encoded_video_frame = frame;
    auto observer = agora_video_encoded_frame_observer_create(&callbacks);
    if (!local || !observer || agora_local_user_register_video_encoded_frame_observer(local, observer)) return 5;

    rtc_conn_observer events{};
    events.on_connected = [](AGORA_HANDLE connection, const rtc_conn_info*, int) {
        video_subscription_options options{};
        options.encoded_frame_only = 1;
        auto target = agora_rtc_conn_get_local_user(connection);
        if (!target || (target_uid.empty()
                ? agora_local_user_subscribe_all_video(target, &options)
                : agora_local_user_subscribe_video(target, target_uid.c_str(), &options))) failed = true;
    };
    events.on_connection_failure = [](AGORA_HANDLE, const rtc_conn_info*, int) { failed = true; };
    events.on_encryption_error = [](AGORA_HANDLE, int) { failed = true; };
    events.on_disconnected = events.on_connection_failure;
    if (agora_rtc_conn_register_observer(conn, &events)) return 6;
    if (!check) {
        if (agora_rtc_conn_connect(conn, token.c_str(), channel.c_str(), user.c_str())) return 7;
        while (!stopping && !failed) usleep(100000);
        agora_rtc_conn_disconnect(conn);
    }
    agora_rtc_conn_unregister_observer(conn);
    agora_local_user_unregister_video_encoded_frame_observer(local, observer);
    agora_video_encoded_frame_observer_destroy(observer);
    agora_rtc_conn_destroy(conn);
    agora_service_release(service);
    return 0;
}
} // namespace

int main(int argc, char **argv) {
    video = fdopen(dup(STDOUT_FILENO), "wb");
    if (!video || !freopen("/dev/null", "w", stdout)) return 1;
    std::signal(SIGPIPE, SIG_IGN);
    std::signal(SIGTERM, [](int) { stopping = 1; });
    try {
        return run(argc == 2 && !strcmp(argv[1], "--check"));
    } catch (...) {
        return 8;
    }
}
