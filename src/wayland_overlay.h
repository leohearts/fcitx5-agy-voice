#ifndef AGY_VOICE_WAYLAND_OVERLAY_H
#define AGY_VOICE_WAYLAND_OVERLAY_H

#include <wayland-client.h>

#include <functional>
#include <string>

struct zwp_input_panel_v1;
struct zwp_input_panel_surface_v1;
struct wp_viewporter;
struct wp_viewport;
struct wp_fractional_scale_manager_v1;
struct wp_fractional_scale_v1;
struct ext_background_effect_manager_v1;
struct ext_background_effect_surface_v1;
struct zwlr_layer_shell_v1;
struct zwlr_layer_surface_v1;

enum class UiLang { En = 0, Zh, Es, Ja, Ru };

class WaylandCaretOverlay {
public:
    WaylandCaretOverlay() = default;
    ~WaylandCaretOverlay();

    void setCallbacks(std::function<void()> onDone, std::function<void()> onCancel);
    void attachDisplay(wl_display *display);
    void detachDisplay(wl_display *display);

    bool isAvailable() const;
    bool isCaretFollow() const;
    void setAppearance(double opacity, bool blur);
    void setLanguage(UiLang lang);

    void showRecording(const std::string &text);
    void showMini(const std::string &label, bool isError = false);
    void hide();

private:
    enum class Mode { Hidden, Recording, Mini };
    enum class HoverBtn { None, Done, Cancel };

    struct Rect {
        double x = 0, y = 0, w = 0, h = 0;
        bool contains(double px, double py) const {
            return w > 0 && h > 0 && px >= x && px <= x + w && py >= y && py <= y + h;
        }
    };

    void cleanupSurface();
    void cleanupDisplay();
    void renderCurrent();
    void ensureSurface();
    void applyInputAndBlur(int pad, int cardW, int cardH, int radius, bool clickable);
    void updateHover(double x, double y);

    static void onRegistryGlobal(void *data, wl_registry *registry, uint32_t name,
                                 const char *interface, uint32_t version);
    static void onRegistryRemove(void *data, wl_registry *registry, uint32_t name);
    static void onPreferredScale(void *data, wp_fractional_scale_v1 *scale, uint32_t scale120);
    static void onBufferRelease(void *data, wl_buffer *buffer);
    static void onLayerConfigure(void *data, zwlr_layer_surface_v1 *surf, uint32_t serial,
                                 uint32_t width, uint32_t height);
    static void onLayerClosed(void *data, zwlr_layer_surface_v1 *surf);

    static void onSeatCapabilities(void *data, wl_seat *seat, uint32_t caps);
    static void onSeatName(void *data, wl_seat *seat, const char *name);

    static void onPointerEnter(void *data, wl_pointer *pointer, uint32_t serial,
                               wl_surface *surface, wl_fixed_t sx, wl_fixed_t sy);
    static void onPointerLeave(void *data, wl_pointer *pointer, uint32_t serial,
                               wl_surface *surface);
    static void onPointerMotion(void *data, wl_pointer *pointer, uint32_t time,
                                wl_fixed_t sx, wl_fixed_t sy);
    static void onPointerButton(void *data, wl_pointer *pointer, uint32_t serial, uint32_t time,
                                uint32_t button, uint32_t state);
    static void onPointerAxis(void *data, wl_pointer *pointer, uint32_t time, uint32_t axis,
                              wl_fixed_t value);
    static void onPointerFrame(void *data, wl_pointer *pointer);
    static void onPointerAxisSource(void *data, wl_pointer *pointer, uint32_t source);
    static void onPointerAxisStop(void *data, wl_pointer *pointer, uint32_t time, uint32_t axis);
    static void onPointerAxisDiscrete(void *data, wl_pointer *pointer, uint32_t axis,
                                      int32_t discrete);

    static void onTouchDown(void *data, wl_touch *touch, uint32_t serial, uint32_t time,
                            wl_surface *surface, int32_t id, wl_fixed_t x, wl_fixed_t y);
    static void onTouchUp(void *data, wl_touch *touch, uint32_t serial, uint32_t time, int32_t id);
    static void onTouchMotion(void *data, wl_touch *touch, uint32_t time, int32_t id,
                              wl_fixed_t x, wl_fixed_t y);
    static void onTouchFrame(void *data, wl_touch *touch);
    static void onTouchCancel(void *data, wl_touch *touch);
    static void onTouchShape(void *data, wl_touch *touch, int32_t id, wl_fixed_t major,
                             wl_fixed_t minor);
    static void onTouchOrientation(void *data, wl_touch *touch, int32_t id,
                                   wl_fixed_t orientation);

    void scrollBy(double deltaY);

    std::function<void()> onDone_;
    std::function<void()> onCancel_;

    wl_display *display_ = nullptr;
    wl_registry *registry_ = nullptr;
    wl_compositor *compositor_ = nullptr;
    wl_shm *shm_ = nullptr;
    wl_seat *seat_ = nullptr;
    wl_pointer *pointer_ = nullptr;
    wl_touch *touch_ = nullptr;
    zwp_input_panel_v1 *inputPanel_ = nullptr;
    zwlr_layer_shell_v1 *layerShell_ = nullptr;
    wp_viewporter *viewporter_ = nullptr;
    wp_fractional_scale_manager_v1 *fracScaleMgr_ = nullptr;
    ext_background_effect_manager_v1 *bgEffectMgr_ = nullptr;

    wl_surface *surface_ = nullptr;
    zwp_input_panel_surface_v1 *panelSurface_ = nullptr;
    zwlr_layer_surface_v1 *layerSurface_ = nullptr;
    bool layerConfigured_ = false;
    int layerW_ = 0;
    int layerH_ = 0;
    wp_viewport *viewport_ = nullptr;
    wp_fractional_scale_v1 *fracScale_ = nullptr;
    ext_background_effect_surface_v1 *bgEffect_ = nullptr;

    uint32_t scale120_ = 120;
    double opacity_ = 0.75;
    bool blur_ = true;
    UiLang lang_ = UiLang::En;

    Mode mode_ = Mode::Hidden;
    bool miniIsError_ = false;
    std::string text_;
    int sessionMaxCardW_ = 0;
    int sessionMaxCardH_ = 0;

    double scrollOffset_ = 0.0;
    double maxScroll_ = 0.0;
    bool autoScrollBottom_ = true;

    bool pointerOver_ = false;
    bool pointerDragging_ = false;
    double pointerDragLastY_ = 0.0;
    double pointerX_ = -1.0;
    double pointerY_ = -1.0;
    HoverBtn hoverBtn_ = HoverBtn::None;
    Rect doneBtnRect_;
    Rect cancelBtnRect_;

    bool touchActive_ = false;
    bool touchDragged_ = false;
    int32_t touchId_ = 0;
    double touchStartX_ = 0.0;
    double touchStartY_ = 0.0;
    double touchLastY_ = 0.0;
};

#endif // AGY_VOICE_WAYLAND_OVERLAY_H
