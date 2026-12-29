#include <errno.h>
#include <fcntl.h>
#include <signal.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/un.h>
#include <sys/wait.h>
#include <unistd.h>

#include <cctype>
#include <cstdlib>
#include <cstring>
#include <fstream>
#include <memory>
#include <string>
#include <vector>

#include <fcitx-utils/capabilityflags.h>
#include <fcitx-utils/event.h>
#include <fcitx-utils/eventloopinterface.h>
#include <fcitx-utils/key.h>
#include <fcitx-utils/log.h>
#include <fcitx-utils/utf8.h>
#include <fcitx/addonfactory.h>
#include <fcitx/addoninstance.h>
#include <fcitx/addonmanager.h>
#include <fcitx/event.h>
#include <fcitx/inputcontext.h>
#include <fcitx/inputpanel.h>
#include <fcitx/instance.h>
#include <fcitx/surroundingtext.h>
#include <fcitx/text.h>
#include <fcitx-module/wayland/wayland_public.h>

#include "wayland_overlay.h"

namespace {

std::string homeDir() {
    const char *h = std::getenv("HOME");
    return h ? std::string(h) : std::string("/tmp");
}

std::string runtimeDir() {
    const char *r = std::getenv("XDG_RUNTIME_DIR");
    return (r && *r) ? std::string(r) : std::string("/tmp");
}

std::string dataDir() {
    const char *xdg = std::getenv("XDG_DATA_HOME");
    if (xdg && *xdg) {
        return std::string(xdg) + "/fcitx5-agy-voice";
    }
    return homeDir() + "/.local/share/fcitx5-agy-voice";
}

std::string configDir() { return homeDir() + "/.config/fcitx5-agy-voice"; }

std::string controlSocketPath() { return runtimeDir() + "/fcitx5-agy-voice.sock"; }

std::string backendScriptPath() {
    const char *envPath = std::getenv("FCITX5_AGY_VOICE_BACKEND");
    if (envPath && *envPath) {
        return std::string(envPath);
    }
    return dataDir() + "/scripts/agy_voice_backend.py";
}

struct AddonStrings {
    const char *startFailed;
    const char *listeningHint;
    const char *commFailed;
    const char *processing;
    const char *finalizing;
    const char *backendExited;
    const char *voiceErrorPrefix;
};

const AddonStrings &addonStrings(UiLang lang) {
    static constexpr AddonStrings kTable[] = {
        /* En */ {
            "Failed to start voice backend",
            "🎤 Listening... (Space/Enter: Done · Esc: Cancel)",
            "Failed to communicate with voice backend",
            "Processing…",
            "🎤 Finalizing...",
            "Voice backend exited",
            "Voice error: ",
        },
        /* Zh */ {
            "Antigravity 语音后端启动失败",
            "🎤 录音中... (空格/回车 结束 / Esc 取消)",
            "Antigravity 语音后端通信失败",
            "处理中…",
            "🎤 正在完成识别...",
            "Antigravity 语音后端已退出",
            "语音错误: ",
        },
        /* Es */ {
            "No se pudo iniciar el servicio de voz",
            "🎤 Escuchando... (Espacio/Enter: Listo · Esc: Cancelar)",
            "Error al comunicarse con el servicio de voz",
            "Procesando…",
            "🎤 Finalizando...",
            "El servicio de voz se detuvo",
            "Error de voz: ",
        },
        /* Ja */ {
            "音声バックエンドの起動に失敗しました",
            "🎤 聞き取り中... (Space/Enter: 完了 · Esc: キャンセル)",
            "音声バックエンドとの通信に失敗しました",
            "処理中…",
            "🎤 認識を完了しています...",
            "音声バックエンドが終了しました",
            "音声エラー: ",
        },
        /* Ru */ {
            "Не удалось запустить службу голосового ввода",
            "🎤 Слушаю... (Пробел/Enter: Готово · Esc: Отмена)",
            "Ошибка связи со службой голосового ввода",
            "Обработка…",
            "🎤 Завершение распознавания...",
            "Служба голосового ввода завершилась",
            "Ошибка голоса: ",
        },
    };
    size_t idx = static_cast<size_t>(lang);
    return kTable[idx < 5 ? idx : 0];
}

UiLang matchUiLang(const std::string &raw, bool &matched) {
    std::string s;
    s.reserve(raw.size());
    for (unsigned char c : raw) {
        if (c == ':') {
            break;
        }
        s.push_back(static_cast<char>(std::tolower(c)));
    }
    matched = true;
    if (s.rfind("zh", 0) == 0) return UiLang::Zh;
    if (s.rfind("es", 0) == 0) return UiLang::Es;
    if (s.rfind("ja", 0) == 0 || s.rfind("jp", 0) == 0) return UiLang::Ja;
    if (s.rfind("ru", 0) == 0) return UiLang::Ru;
    if (s.rfind("en", 0) == 0) return UiLang::En;
    matched = false;
    return UiLang::En;
}

UiLang resolveUiLang(const std::string &overrideLang) {
    bool ok = false;
    if (!overrideLang.empty() && overrideLang != "auto") {
        UiLang l = matchUiLang(overrideLang, ok);
        if (ok) {
            return l;
        }
    }
    for (const char *key : {"LC_ALL", "LC_MESSAGES", "LANGUAGE", "LANG"}) {
        const char *val = std::getenv(key);
        if (val && *val) {
            return matchUiLang(val, ok);
        }
    }
    return UiLang::En;
}

std::string escapeField(const std::string &s) {
    std::string out;
    out.reserve(s.size());
    for (char c : s) {
        if (c == '\\') {
            out += "\\\\";
        } else if (c == '\t') {
            out += "\\t";
        } else if (c == '\n') {
            out += "\\n";
        } else if (c == '\r') {
            out += "\\r";
        } else {
            out += c;
        }
    }
    return out;
}

std::string unescapeField(const std::string &s) {
    std::string out;
    out.reserve(s.size());
    for (size_t i = 0; i < s.size(); ++i) {
        if (s[i] == '\\' && i + 1 < s.size()) {
            char n = s[++i];
            if (n == 't') {
                out += '\t';
            } else if (n == 'n') {
                out += '\n';
            } else if (n == 'r') {
                out += '\r';
            } else {
                out += n;
            }
        } else {
            out += s[i];
        }
    }
    return out;
}

std::string trim(const std::string &s) {
    size_t a = 0;
    while (a < s.size() && (s[a] == ' ' || s[a] == '\t' || s[a] == '\r' || s[a] == '\n')) {
        ++a;
    }
    size_t b = s.size();
    while (b > a && (s[b - 1] == ' ' || s[b - 1] == '\t' || s[b - 1] == '\r' || s[b - 1] == '\n')) {
        --b;
    }
    return s.substr(a, b - a);
}

std::string readJsonStringField(const std::string &path, const std::string &key) {
    std::ifstream f(path);
    if (!f) {
        return {};
    }
    std::string content((std::istreambuf_iterator<char>(f)), std::istreambuf_iterator<char>());
    std::string needle = "\"" + key + "\"";
    size_t pos = content.find(needle);
    if (pos == std::string::npos) {
        return {};
    }
    pos = content.find(':', pos + needle.size());
    if (pos == std::string::npos) {
        return {};
    }
    pos = content.find('"', pos + 1);
    if (pos == std::string::npos) {
        return {};
    }
    size_t end = content.find('"', pos + 1);
    if (end == std::string::npos) {
        return {};
    }
    return content.substr(pos + 1, end - pos - 1);
}

bool readJsonBoolField(const std::string &path, const std::string &key, bool defaultVal) {
    std::ifstream f(path);
    if (!f) {
        return defaultVal;
    }
    std::string content((std::istreambuf_iterator<char>(f)), std::istreambuf_iterator<char>());
    std::string needle = "\"" + key + "\"";
    size_t pos = content.find(needle);
    if (pos == std::string::npos) {
        return defaultVal;
    }
    pos = content.find(':', pos + needle.size());
    if (pos == std::string::npos) {
        return defaultVal;
    }
    ++pos;
    while (pos < content.size() &&
           (content[pos] == ' ' || content[pos] == '\t' || content[pos] == '\r' ||
            content[pos] == '\n')) {
        ++pos;
    }
    if (content.compare(pos, 4, "true") == 0) {
        return true;
    }
    if (content.compare(pos, 5, "false") == 0) {
        return false;
    }
    return defaultVal;
}

double readJsonDoubleField(const std::string &path, const std::string &key, double defaultVal) {
    std::ifstream f(path);
    if (!f) {
        return defaultVal;
    }
    std::string content((std::istreambuf_iterator<char>(f)), std::istreambuf_iterator<char>());
    std::string needle = "\"" + key + "\"";
    size_t pos = content.find(needle);
    if (pos == std::string::npos) {
        return defaultVal;
    }
    pos = content.find(':', pos + needle.size());
    if (pos == std::string::npos) {
        return defaultVal;
    }
    ++pos;
    while (pos < content.size() &&
           (content[pos] == ' ' || content[pos] == '\t' || content[pos] == '\r' ||
            content[pos] == '\n')) {
        ++pos;
    }
    char *endPtr = nullptr;
    double val = std::strtod(content.c_str() + pos, &endPtr);
    if (endPtr == content.c_str() + pos) {
        return defaultVal;
    }
    return val;
}

class AgyVoiceAddon : public fcitx::AddonInstance {
public:
    explicit AgyVoiceAddon(fcitx::Instance *instance) : instance_(instance) {
        loadConfig();
        setupWaylandOverlay();
        setupControlSocket();

        connections_.emplace_back(instance_->watchEvent(
            fcitx::EventType::InputContextKeyEvent,
            fcitx::EventWatcherPhase::PreInputMethod,
            [this](fcitx::Event &event) {
                auto &keyEvent = static_cast<fcitx::KeyEvent &>(event);
                handleKeyEvent(keyEvent);
            }));

        connections_.emplace_back(instance_->watchEvent(
            fcitx::EventType::InputContextFocusIn,
            fcitx::EventWatcherPhase::Default,
            [this](fcitx::Event &event) {
                auto &icEvent = static_cast<fcitx::InputContextEvent &>(event);
                if (auto *ic = icEvent.inputContext()) {
                    lastFocusedIC_ = ic->watch();
                }
            }));

        FCITX_INFO() << "AgyVoiceAddon loaded, hotkey=" << triggerKey_.toString();
    }

    ~AgyVoiceAddon() override {
        if (recording_) {
            sendHelperLine("CANCEL\n");
        }
        finalizeTimer_.reset();
        waylandOverlay_.hide();
        wlCreatedConn_.reset();
        wlClosedConn_.reset();
        closeControlSocket();
        stopHelper();
    }

    void reloadConfig() override { loadConfig(); }

private:
    void setupWaylandOverlay() {
        waylandOverlay_.setCallbacks(
            [this]() { stopRecording(); },
            [this]() { cancelRecording(); });
        auto *wl = instance_->addonManager().addon("wayland", true);
        if (!wl) {
            return;
        }
        wlCreatedConn_ = wl->call<fcitx::IWaylandModule::addConnectionCreatedCallback>(
            [this](const std::string &, wl_display *display, fcitx::FocusGroup *) {
                waylandOverlay_.attachDisplay(display);
                waylandOverlay_.setLanguage(uiLang_);
                waylandOverlay_.setAppearance(overlayOpacity_, overlayBlur_);
            });
        wlClosedConn_ = wl->call<fcitx::IWaylandModule::addConnectionClosedCallback>(
            [this](const std::string &, wl_display *display) {
                waylandOverlay_.detachDisplay(display);
            });
    }

    bool useWaylandCaretOverlay() const {
        return showFloatingUI_ && waylandOverlay_.isAvailable();
    }

    bool useNativeFcitxPanel() const {
        if (!showFloatingUI_) {
            return true;
        }
        if (waylandOverlay_.isAvailable()) {
            return false;
        }
        // On Wayland compositors without input_panel_v1 or wlr_layer_shell_v1 (e.g. GNOME Mutter),
        // agy_voice_ui.py renders a non-focus-stealing XWayland override-redirect pill when DISPLAY
        // is available; only fall back to Fcitx5's native InputPanel on pure Wayland without XWayland.
        const char *wlDisp = std::getenv("WAYLAND_DISPLAY");
        const char *xDisp = std::getenv("DISPLAY");
        return (wlDisp && *wlDisp) && !(xDisp && *xDisp);
    }

    void loadConfig() {
        triggerKey_ = fcitx::Key("Control+Alt+M");
        std::string settingsPath = configDir() + "/settings.json";
        showFloatingUI_ = readJsonBoolField(settingsPath, "show_floating_ui", true);
        overlayOpacity_ = readJsonDoubleField(settingsPath, "overlay_opacity", 0.92);
        overlayBlur_ = readJsonBoolField(settingsPath, "overlay_blur", false);
        uiLang_ = resolveUiLang(trim(readJsonStringField(settingsPath, "language")));
        waylandOverlay_.setLanguage(uiLang_);
        waylandOverlay_.setAppearance(overlayOpacity_, overlayBlur_);
        if (!showFloatingUI_) {
            waylandOverlay_.hide();
        }
        std::string hk = trim(readJsonStringField(settingsPath, "hotkey"));
        if (hk.empty()) {
            std::ifstream f(configDir() + "/hotkey");
            std::string line;
            if (f && std::getline(f, line)) {
                hk = trim(line);
            }
        }
        if (!hk.empty()) {
            fcitx::Key parsed(hk);
            if (parsed.isValid()) {
                triggerKey_ = parsed;
            }
        }
    }

    void setupControlSocket() {
        closeControlSocket();
        std::string path = controlSocketPath();
        sockaddr_un addr{};
        addr.sun_family = AF_UNIX;
        if (path.size() >= sizeof(addr.sun_path)) {
            return;
        }
        std::strncpy(addr.sun_path, path.c_str(), sizeof(addr.sun_path) - 1);

        // Never unlink a control socket that is actively served by another running fcitx5 instance.
        int probe = socket(AF_UNIX, SOCK_STREAM | SOCK_NONBLOCK | SOCK_CLOEXEC, 0);
        if (probe >= 0) {
            bool alive = (connect(probe, reinterpret_cast<sockaddr *>(&addr), sizeof(addr)) == 0 ||
                          errno == EINPROGRESS || errno == EAGAIN);
            close(probe);
            if (alive) {
                return;
            }
        }
        unlink(path.c_str());

        int fd = socket(AF_UNIX, SOCK_STREAM | SOCK_NONBLOCK | SOCK_CLOEXEC, 0);
        if (fd < 0) {
            return;
        }
        if (bind(fd, reinterpret_cast<sockaddr *>(&addr), sizeof(addr)) != 0 ||
            listen(fd, 8) != 0) {
            close(fd);
            return;
        }
        chmod(path.c_str(), 0600);
        struct stat st {};
        ctrlSockInode_ = (stat(path.c_str(), &st) == 0) ? st.st_ino : 0;
        ctrlFd_ = fd;
        ctrlEvent_ = instance_->eventLoop().addIOEvent(
            ctrlFd_, fcitx::IOEventFlag::In,
            [this](fcitx::EventSourceIO *, int, fcitx::IOEventFlags) {
                onControlReadable();
                return true;
            });
    }

    void closeControlSocket() {
        ctrlEvent_.reset();
        if (ctrlFd_ >= 0) {
            close(ctrlFd_);
            ctrlFd_ = -1;
            std::string path = controlSocketPath();
            struct stat st {};
            if (ctrlSockInode_ == 0 ||
                (stat(path.c_str(), &st) == 0 && st.st_ino == ctrlSockInode_)) {
                unlink(path.c_str());
            }
            ctrlSockInode_ = 0;
        }
    }

    void onControlReadable() {
        while (ctrlFd_ >= 0) {
            int cfd = accept4(ctrlFd_, nullptr, nullptr, SOCK_CLOEXEC);
            if (cfd < 0) {
                if (errno == EAGAIN || errno == EWOULDBLOCK) {
                    break;
                }
                if (errno == EINTR) {
                    continue;
                }
                break;
            }
            char buf[256];
            ssize_t n = read(cfd, buf, sizeof(buf) - 1);
            std::string reply = "OK\n";
            if (n > 0) {
                buf[n] = '\0';
                std::string cmd = trim(buf);
                if (cmd == "TOGGLE") {
                    if (!recording_) {
                        startRecording(resolveTargetIC());
                    } else {
                        stopRecording();
                    }
                } else if (cmd == "START") {
                    if (!recording_) {
                        startRecording(resolveTargetIC());
                    }
                } else if (cmd == "STOP") {
                    if (recording_) {
                        stopRecording();
                    }
                } else if (cmd == "CANCEL") {
                    if (recording_) {
                        cancelRecording();
                    }
                } else if (cmd == "RELOAD") {
                    loadConfig();
                } else if (cmd == "STATUS") {
                    reply = recording_ ? "RECORDING\n" : (finalizing_ ? "FINALIZING\n" : "IDLE\n");
                } else if (cmd == "OVERLAY") {
                    if (showFloatingUI_ && waylandOverlay_.isCaretFollow()) {
                        reply = "WAYLAND_CARET\n";
                    } else if (showFloatingUI_ && waylandOverlay_.isAvailable()) {
                        reply = "WAYLAND_LAYER\n";
                    } else {
                        reply = "NONE\n";
                    }
                } else {
                    reply = "UNKNOWN\n";
                }
            }
            ssize_t ignored = write(cfd, reply.data(), reply.size());
            (void)ignored;
            close(cfd);
        }
    }

    fcitx::InputContext *resolveTargetIC() {
        if (auto *ic = instance_->lastFocusedInputContext()) {
            return ic;
        }
        if (auto *ic = lastFocusedIC_.get()) {
            if (ic->hasFocus()) {
                return ic;
            }
        }
        if (auto *ic = activeIC_.get()) {
            if (ic->hasFocus()) {
                return ic;
            }
        }
        return nullptr;
    }

    void handleKeyEvent(fcitx::KeyEvent &event) {
        if (event.isRelease()) {
            return;
        }
        auto *ic = event.inputContext();
        if (!ic) {
            return;
        }
        if (event.key().check(triggerKey_)) {
            event.filterAndAccept();
            if (!recording_) {
                startRecording(ic);
            } else {
                stopRecording();
            }
            return;
        }
        if (!recording_) {
            return;
        }
        if (event.key().check(fcitx::Key(FcitxKey_space)) ||
            event.key().check(fcitx::Key(FcitxKey_Return)) ||
            event.key().check(fcitx::Key(FcitxKey_KP_Enter))) {
            event.filterAndAccept();
            stopRecording();
            return;
        }
        if (event.key().check(fcitx::Key(FcitxKey_Escape))) {
            event.filterAndAccept();
            cancelRecording();
            return;
        }
    }

    bool ensureHelper() {
        if (helperPid_ > 0 && inFd_ >= 0 && outFd_ >= 0) {
            int status = 0;
            pid_t r = waitpid(helperPid_, &status, WNOHANG);
            if (r == 0) {
                return true;
            }
            stopHelper();
        }

        int inPipe[2] = {-1, -1};
        int outPipe[2] = {-1, -1};
        if (pipe(inPipe) != 0) {
            return false;
        }
        if (pipe(outPipe) != 0) {
            close(inPipe[0]);
            close(inPipe[1]);
            return false;
        }

        pid_t pid = fork();
        if (pid < 0) {
            close(inPipe[0]);
            close(inPipe[1]);
            close(outPipe[0]);
            close(outPipe[1]);
            return false;
        }

        if (pid == 0) {
            dup2(inPipe[0], STDIN_FILENO);
            dup2(outPipe[1], STDOUT_FILENO);
            close(inPipe[0]);
            close(inPipe[1]);
            close(outPipe[0]);
            close(outPipe[1]);
            std::string script = backendScriptPath();
            const char *argv[] = {"python3", "-u", script.c_str(), nullptr};
            execvp("python3", const_cast<char *const *>(argv));
            _exit(127);
        }

        close(inPipe[0]);
        close(outPipe[1]);
        fcntl(inPipe[1], F_SETFD, FD_CLOEXEC);
        fcntl(outPipe[0], F_SETFD, FD_CLOEXEC);
        int flags = fcntl(outPipe[0], F_GETFL, 0);
        if (flags >= 0) {
            fcntl(outPipe[0], F_SETFL, flags | O_NONBLOCK);
        }

        helperPid_ = pid;
        inFd_ = inPipe[1];
        outFd_ = outPipe[0];
        readBuf_.clear();

        ioEvent_ = instance_->eventLoop().addIOEvent(
            outFd_,
            fcitx::IOEventFlags{fcitx::IOEventFlag::In, fcitx::IOEventFlag::Hup,
                                fcitx::IOEventFlag::Err},
            [this](fcitx::EventSourceIO *, int, fcitx::IOEventFlags) {
                onHelperReadable();
                return true;
            });
        return true;
    }

    void stopHelper() {
        ioEvent_.reset();
        if (inFd_ >= 0) {
            close(inFd_);
            inFd_ = -1;
        }
        if (outFd_ >= 0) {
            close(outFd_);
            outFd_ = -1;
        }
        if (helperPid_ > 0) {
            kill(helperPid_, SIGTERM);
            waitpid(helperPid_, nullptr, WNOHANG);
            helperPid_ = -1;
        }
        readBuf_.clear();
    }

    bool sendHelperLine(const std::string &line) {
        if (inFd_ < 0) {
            return false;
        }
        const char *p = line.data();
        size_t rem = line.size();
        while (rem > 0) {
            ssize_t n = write(inFd_, p, rem);
            if (n < 0) {
                if (errno == EINTR) {
                    continue;
                }
                return false;
            }
            p += n;
            rem -= static_cast<size_t>(n);
        }
        return true;
    }

    void startRecording(fcitx::InputContext *ic) {
        if (!ensureHelper()) {
            if (ic) {
                instance_->showCustomInputMethodInformation(ic, addonStrings(uiLang_).startFailed);
            }
            return;
        }
        if (ic) {
            activeIC_ = ic->watch();
        } else {
            activeIC_.unwatch();
        }
        recording_ = true;
        finalizing_ = false;
        finalizeTimer_.reset();

        if (useWaylandCaretOverlay()) {
            waylandOverlay_.showRecording("");
        } else if (ic && useNativeFcitxPanel()) {
            updateStatusUI(ic, addonStrings(uiLang_).listeningHint);
        }

        std::string pre, post;
        if (ic) {
            const auto &st = ic->surroundingText();
            if (st.isValid()) {
                const std::string &full = st.text();
                size_t bytePos = fcitx::utf8::ncharByteLength(full.begin(), st.cursor());
                if (bytePos <= full.size()) {
                    pre = full.substr(0, bytePos);
                    post = full.substr(bytePos);
                }
            }
        }

        std::string cmd = "START\t" + escapeField(pre) + "\t" + escapeField(post) + "\n";
        if (!sendHelperLine(cmd)) {
            waylandOverlay_.hide();
            if (ic && useNativeFcitxPanel()) {
                clearUI(ic);
                instance_->showCustomInputMethodInformation(ic, addonStrings(uiLang_).commFailed);
            }
            recording_ = false;
            stopHelper();
        }
    }

    void stopRecording() {
        if (!recording_) {
            return;
        }
        recording_ = false;
        finalizing_ = true;
        if (useWaylandCaretOverlay()) {
            waylandOverlay_.showMini(addonStrings(uiLang_).processing);
            finalizeTimer_ = instance_->eventLoop().addTimeEvent(
                CLOCK_MONOTONIC, fcitx::now(CLOCK_MONOTONIC) + 6500000ULL, 0,
                [this](fcitx::EventSourceTime *, uint64_t) {
                    if (finalizing_) {
                        finalizing_ = false;
                        waylandOverlay_.hide();
                    }
                    finalizeTimer_.reset();
                    return false;
                });
        } else if (useNativeFcitxPanel()) {
            if (auto *ic = resolveTargetIC()) {
                updateStatusUI(ic, addonStrings(uiLang_).finalizing);
            }
        }
        sendHelperLine("STOP\n");
    }

    void cancelRecording() {
        recording_ = false;
        finalizing_ = false;
        finalizeTimer_.reset();
        waylandOverlay_.hide();
        if (useNativeFcitxPanel()) {
            if (auto *ic = resolveTargetIC()) {
                clearUI(ic);
            } else if (auto *ic = activeIC_.get()) {
                clearUI(ic);
            }
        }
        activeIC_.unwatch();
        sendHelperLine("CANCEL\n");
    }

    void updateStatusUI(fcitx::InputContext *ic, const std::string &status) {
        if (!ic || !useNativeFcitxPanel()) {
            return;
        }
        auto &panel = ic->inputPanel();
        panel.setAuxUp(fcitx::Text(status));
        ic->updateUserInterface(fcitx::UserInterfaceComponent::InputPanel, true);
    }

    void updatePartialUI(fcitx::InputContext *ic, const std::string &text) {
        if (!ic || !useNativeFcitxPanel()) {
            return;
        }
        auto &panel = ic->inputPanel();
        if (ic->capabilityFlags().test(fcitx::CapabilityFlag::Preedit)) {
            fcitx::Text preedit(text, fcitx::TextFormatFlag::Underline);
            preedit.setCursor(static_cast<int>(text.size()));
            panel.setClientPreedit(preedit);
            ic->updatePreedit();
        }
        panel.setAuxUp(fcitx::Text("🎤 " + text));
        ic->updateUserInterface(fcitx::UserInterfaceComponent::InputPanel, true);
    }

    void clearUI(fcitx::InputContext *ic) {
        if (!ic || !useNativeFcitxPanel()) {
            return;
        }
        ic->inputPanel().reset();
        ic->updatePreedit();
        ic->updateUserInterface(fcitx::UserInterfaceComponent::InputPanel, true);
    }

    void onHelperReadable() {
        char buf[4096];
        while (outFd_ >= 0) {
            ssize_t n = read(outFd_, buf, sizeof(buf));
            if (n > 0) {
                readBuf_.append(buf, static_cast<size_t>(n));
            } else if (n == 0) {
                if (recording_ || finalizing_) {
                    finalizeTimer_.reset();
                    waylandOverlay_.hide();
                    if (useNativeFcitxPanel()) {
                        if (auto *ic = resolveTargetIC()) {
                            clearUI(ic);
                            instance_->showCustomInputMethodInformation(
                                ic, addonStrings(uiLang_).backendExited);
                        }
                    }
                    recording_ = false;
                    finalizing_ = false;
                    activeIC_.unwatch();
                }
                stopHelper();
                return;
            } else {
                if (errno == EAGAIN || errno == EWOULDBLOCK) {
                    break;
                }
                if (errno == EINTR) {
                    continue;
                }
                stopHelper();
                return;
            }
        }

        size_t pos = 0;
        while ((pos = readBuf_.find('\n')) != std::string::npos) {
            std::string line = readBuf_.substr(0, pos);
            readBuf_.erase(0, pos + 1);
            handleHelperMessage(line);
        }
    }

    void handleHelperMessage(const std::string &line) {
        if (line.empty()) {
            return;
        }
        size_t tab = line.find('\t');
        std::string kind = (tab == std::string::npos) ? line : line.substr(0, tab);
        std::string payload =
            (tab == std::string::npos) ? std::string() : unescapeField(line.substr(tab + 1));

        auto *ic = resolveTargetIC();
        if (kind == "STATUS") {
            if (recording_ && useNativeFcitxPanel() && ic) {
                updateStatusUI(ic, payload);
            }
        } else if (kind == "PARTIAL") {
            if (recording_) {
                if (useWaylandCaretOverlay()) {
                    waylandOverlay_.showRecording(payload);
                } else if (useNativeFcitxPanel() && ic) {
                    updatePartialUI(ic, payload);
                }
            }
        } else if (kind == "FINAL") {
            recording_ = false;
            finalizing_ = false;
            finalizeTimer_.reset();
            waylandOverlay_.hide();
            if (auto *oldIc = activeIC_.get()) {
                clearUI(oldIc);
            }
            if (ic) {
                clearUI(ic);
                if (!payload.empty()) {
                    ic->commitString(payload);
                }
            } else if (!payload.empty()) {
                sendHelperLine("CLIPBOARD\t" + escapeField(payload) + "\n");
            }
            activeIC_.unwatch();
        } else if (kind == "ERROR") {
            recording_ = false;
            finalizing_ = false;
            finalizeTimer_.reset();
            if (auto *oldIc = activeIC_.get()) {
                clearUI(oldIc);
            }
            if (useWaylandCaretOverlay()) {
                std::string errMsg =
                    payload.empty() ? std::string(addonStrings(uiLang_).voiceErrorPrefix) : payload;
                waylandOverlay_.showMini(errMsg, true);
                finalizeTimer_ = instance_->eventLoop().addTimeEvent(
                    CLOCK_MONOTONIC, fcitx::now(CLOCK_MONOTONIC) + 4000000ULL, 0,
                    [this](fcitx::EventSourceTime *, uint64_t) {
                        if (!recording_ && !finalizing_) {
                            waylandOverlay_.hide();
                        }
                        finalizeTimer_.reset();
                        return false;
                    });
            } else {
                waylandOverlay_.hide();
                if (ic && useNativeFcitxPanel()) {
                    clearUI(ic);
                    instance_->showCustomInputMethodInformation(
                        ic, std::string(addonStrings(uiLang_).voiceErrorPrefix) + payload);
                }
            }
            activeIC_.unwatch();
        }
    }

    fcitx::Instance *instance_;
    fcitx::Key triggerKey_;
    std::vector<std::unique_ptr<fcitx::HandlerTableEntry<fcitx::EventHandler>>> connections_;
    fcitx::TrackableObjectReference<fcitx::InputContext> activeIC_;
    fcitx::TrackableObjectReference<fcitx::InputContext> lastFocusedIC_;
    bool recording_ = false;
    bool finalizing_ = false;
    bool showFloatingUI_ = true;
    double overlayOpacity_ = 0.92;
    bool overlayBlur_ = false;
    UiLang uiLang_ = UiLang::En;

    WaylandCaretOverlay waylandOverlay_;
    std::unique_ptr<fcitx::HandlerTableEntry<fcitx::WaylandConnectionCreated>> wlCreatedConn_;
    std::unique_ptr<fcitx::HandlerTableEntry<fcitx::WaylandConnectionClosed>> wlClosedConn_;
    std::unique_ptr<fcitx::EventSourceTime> finalizeTimer_;

    int ctrlFd_ = -1;
    ino_t ctrlSockInode_ = 0;
    std::unique_ptr<fcitx::EventSourceIO> ctrlEvent_;

    pid_t helperPid_ = -1;
    int inFd_ = -1;
    int outFd_ = -1;
    std::string readBuf_;
    std::unique_ptr<fcitx::EventSourceIO> ioEvent_;
};

class AgyVoiceFactory : public fcitx::AddonFactory {
public:
    fcitx::AddonInstance *create(fcitx::AddonManager *manager) override {
        return new AgyVoiceAddon(manager->instance());
    }
};

} // namespace

FCITX_ADDON_FACTORY(AgyVoiceFactory)
