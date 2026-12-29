#include "wayland_overlay.h"

#include <cairo/cairo.h>
#include <fcntl.h>
#include <linux/input-event-codes.h>
#include <pango/pangocairo.h>
#include <sys/mman.h>
#include <unistd.h>

#include <algorithm>
#include <cmath>
#include <cstdint>
#include <cstring>

#ifdef HAVE_EXT_BACKGROUND_EFFECT
#include "ext-background-effect-v1-client-protocol.h"
#endif
#ifdef HAVE_WLR_LAYER_SHELL
#include "xdg-shell-client-protocol.h"
#define namespace wl_namespace
#include "wlr-layer-shell-unstable-v1-client-protocol.h"
#undef namespace
#endif
#include "fractional-scale-v1-client-protocol.h"
#include "input-method-unstable-v1-client-protocol.h"
#include "viewporter-client-protocol.h"

namespace {

constexpr double kPi = 3.14159265358979323846;

// Zero-initialized guard assigned as wl_surface user_data so that fcitx5's classicui
// WaylandPointer::enter reads nullptr for WlSurface::userData() and returns cleanly
// instead of dereferencing nullptr.
alignas(16) uint8_t gZeroSurfaceGuard[256] = {};

int createShmFile(size_t size) {
    int fd = memfd_create("agy-voice-overlay", MFD_CLOEXEC);
    if (fd < 0) {
        return -1;
    }
    if (ftruncate(fd, static_cast<off_t>(size)) < 0) {
        close(fd);
        return -1;
    }
    return fd;
}

void drawRoundedRect(cairo_t *cr, double x, double y, double w, double h, double r) {
    r = std::min(r, std::min(w, h) * 0.5);
    cairo_new_sub_path(cr);
    cairo_arc(cr, x + w - r, y + r, r, -kPi * 0.5, 0.0);
    cairo_arc(cr, x + w - r, y + h - r, r, 0.0, kPi * 0.5);
    cairo_arc(cr, x + r, y + h - r, r, kPi * 0.5, kPi);
    cairo_arc(cr, x + r, y + r, r, kPi, kPi * 1.5);
    cairo_close_path(cr);
}

size_t utf8CharCount(const std::string &s) {
    size_t n = 0;
    for (unsigned char c : s) {
        if ((c & 0xC0) != 0x80) {
            ++n;
        }
    }
    return n;
}

std::string utf8TailChars(const std::string &s, size_t maxChars) {
    size_t total = utf8CharCount(s);
    if (total <= maxChars) {
        return s;
    }
    size_t skip = total - maxChars;
    size_t pos = 0;
    while (pos < s.size() && skip > 0) {
        ++pos;
        while (pos < s.size() && (static_cast<unsigned char>(s[pos]) & 0xC0) == 0x80) {
            ++pos;
        }
        --skip;
    }
    return "…" + s.substr(pos);
}

struct ShmBuffer {
    wl_buffer *buffer = nullptr;
    void *data = nullptr;
    size_t size = 0;
};

struct OverlayStrings {
    const char *listening;
    const char *processing;
    const char *done;
    const char *cancel;
    const char *charsSuffix;
    const char *opticalRef;
};

const OverlayStrings &overlayStrings(UiLang lang) {
    static constexpr OverlayStrings kTable[] = {
        /* En */ {"Listening…", "Processing…", "Done", "Cancel", " chars", "Hx"},
        /* Zh */ {"聆听中…", "处理中…", "完成", "取消", " 字", "中"},
        /* Es */ {"Escuchando…", "Procesando…", "Listo", "Cancelar", " car.", "Hx"},
        /* Ja */ {"聞き取り中…", "処理中…", "完了", "キャンセル", " 文字", "中"},
        /* Ru */ {"Слушаю…", "Обработка…", "Готово", "Отмена", " симв.", "Нх"},
    };
    size_t idx = static_cast<size_t>(lang);
    return kTable[idx < 5 ? idx : 0];
}

} // namespace

WaylandCaretOverlay::~WaylandCaretOverlay() { cleanupDisplay(); }

void WaylandCaretOverlay::setCallbacks(std::function<void()> onDone,
                                       std::function<void()> onCancel) {
    onDone_ = std::move(onDone);
    onCancel_ = std::move(onCancel);
}

void WaylandCaretOverlay::onRegistryGlobal(void *data, wl_registry *registry, uint32_t name,
                                           const char *interface, uint32_t version) {
    auto *self = static_cast<WaylandCaretOverlay *>(data);
    if (std::strcmp(interface, wl_compositor_interface.name) == 0) {
        self->compositor_ = static_cast<wl_compositor *>(
            wl_registry_bind(registry, name, &wl_compositor_interface, std::min(version, 4u)));
    } else if (std::strcmp(interface, wl_shm_interface.name) == 0) {
        self->shm_ = static_cast<wl_shm *>(
            wl_registry_bind(registry, name, &wl_shm_interface, 1u));
    } else if (std::strcmp(interface, wl_seat_interface.name) == 0 && !self->seat_) {
        self->seat_ = static_cast<wl_seat *>(
            wl_registry_bind(registry, name, &wl_seat_interface, std::min(version, 5u)));
        static const wl_seat_listener kSeatListener = {
            WaylandCaretOverlay::onSeatCapabilities,
            WaylandCaretOverlay::onSeatName,
        };
        wl_seat_add_listener(self->seat_, &kSeatListener, self);
    } else if (std::strcmp(interface, zwp_input_panel_v1_interface.name) == 0) {
        self->inputPanel_ = static_cast<zwp_input_panel_v1 *>(
            wl_registry_bind(registry, name, &zwp_input_panel_v1_interface, 1u));
    } else if (std::strcmp(interface, wp_viewporter_interface.name) == 0) {
        self->viewporter_ = static_cast<wp_viewporter *>(
            wl_registry_bind(registry, name, &wp_viewporter_interface, 1u));
    } else if (std::strcmp(interface, wp_fractional_scale_manager_v1_interface.name) == 0) {
        self->fracScaleMgr_ = static_cast<wp_fractional_scale_manager_v1 *>(
            wl_registry_bind(registry, name, &wp_fractional_scale_manager_v1_interface, 1u));
#ifdef HAVE_EXT_BACKGROUND_EFFECT
    } else if (std::strcmp(interface, ext_background_effect_manager_v1_interface.name) == 0) {
        self->bgEffectMgr_ = static_cast<ext_background_effect_manager_v1 *>(
            wl_registry_bind(registry, name, &ext_background_effect_manager_v1_interface, 1u));
#endif
#ifdef HAVE_WLR_LAYER_SHELL
    } else if (std::strcmp(interface, zwlr_layer_shell_v1_interface.name) == 0 &&
               !self->layerShell_) {
        self->layerShell_ = static_cast<zwlr_layer_shell_v1 *>(
            wl_registry_bind(registry, name, &zwlr_layer_shell_v1_interface,
                             std::min(version, 4u)));
#endif
    }
}

void WaylandCaretOverlay::onRegistryRemove(void *, wl_registry *, uint32_t) {}

void WaylandCaretOverlay::onSeatCapabilities(void *data, wl_seat *seat, uint32_t caps) {
    auto *self = static_cast<WaylandCaretOverlay *>(data);
    bool hasPointer = (caps & WL_SEAT_CAPABILITY_POINTER) != 0;
    if (hasPointer && !self->pointer_) {
        self->pointer_ = wl_seat_get_pointer(seat);
        static const wl_pointer_listener kPointerListener = {
            WaylandCaretOverlay::onPointerEnter,
            WaylandCaretOverlay::onPointerLeave,
            WaylandCaretOverlay::onPointerMotion,
            WaylandCaretOverlay::onPointerButton,
            WaylandCaretOverlay::onPointerAxis,
            WaylandCaretOverlay::onPointerFrame,
            WaylandCaretOverlay::onPointerAxisSource,
            WaylandCaretOverlay::onPointerAxisStop,
            WaylandCaretOverlay::onPointerAxisDiscrete,
        };
        wl_pointer_add_listener(self->pointer_, &kPointerListener, self);
    } else if (!hasPointer && self->pointer_) {
        wl_pointer_destroy(self->pointer_);
        self->pointer_ = nullptr;
        self->pointerOver_ = false;
        self->pointerDragging_ = false;
        self->hoverBtn_ = HoverBtn::None;
    }

    bool hasTouch = (caps & WL_SEAT_CAPABILITY_TOUCH) != 0;
    if (hasTouch && !self->touch_) {
        self->touch_ = wl_seat_get_touch(seat);
        static const wl_touch_listener kTouchListener = {
            WaylandCaretOverlay::onTouchDown,
            WaylandCaretOverlay::onTouchUp,
            WaylandCaretOverlay::onTouchMotion,
            WaylandCaretOverlay::onTouchFrame,
            WaylandCaretOverlay::onTouchCancel,
            WaylandCaretOverlay::onTouchShape,
            WaylandCaretOverlay::onTouchOrientation,
        };
        wl_touch_add_listener(self->touch_, &kTouchListener, self);
    } else if (!hasTouch && self->touch_) {
        wl_touch_destroy(self->touch_);
        self->touch_ = nullptr;
        self->touchActive_ = false;
        self->touchDragged_ = false;
    }
}

void WaylandCaretOverlay::onSeatName(void *, wl_seat *, const char *) {}

void WaylandCaretOverlay::scrollBy(double deltaY) {
    if (mode_ != Mode::Recording || maxScroll_ <= 0.0) {
        return;
    }
    double next = std::clamp(scrollOffset_ + deltaY, 0.0, maxScroll_);
    if (std::abs(next - scrollOffset_) < 0.25) {
        return;
    }
    scrollOffset_ = next;
    autoScrollBottom_ = (scrollOffset_ >= maxScroll_ - 4.0);
    renderCurrent();
}

void WaylandCaretOverlay::updateHover(double x, double y) {
    pointerX_ = x;
    pointerY_ = y;
    HoverBtn next = HoverBtn::None;
    if (pointerOver_ && mode_ == Mode::Recording) {
        if (doneBtnRect_.contains(x, y)) {
            next = HoverBtn::Done;
        } else if (cancelBtnRect_.contains(x, y)) {
            next = HoverBtn::Cancel;
        }
    }
    if (next != hoverBtn_) {
        hoverBtn_ = next;
        if (mode_ == Mode::Recording) {
            renderCurrent();
        }
    }
}

void WaylandCaretOverlay::onPointerEnter(void *data, wl_pointer *, uint32_t, wl_surface *surface,
                                         wl_fixed_t sx, wl_fixed_t sy) {
    auto *self = static_cast<WaylandCaretOverlay *>(data);
    bool clickable =
        (self->mode_ == Mode::Recording) || (self->mode_ == Mode::Mini && self->miniIsError_);
    if (surface != self->surface_ || !clickable) {
        self->pointerOver_ = false;
        return;
    }
    self->pointerOver_ = true;
    if (self->mode_ == Mode::Recording) {
        self->updateHover(wl_fixed_to_double(sx), wl_fixed_to_double(sy));
    }
}

void WaylandCaretOverlay::onPointerLeave(void *data, wl_pointer *, uint32_t, wl_surface *surface) {
    auto *self = static_cast<WaylandCaretOverlay *>(data);
    if (surface != self->surface_) {
        return;
    }
    self->pointerOver_ = false;
    self->pointerDragging_ = false;
    self->pointerX_ = -1.0;
    self->pointerY_ = -1.0;
    if (self->hoverBtn_ != HoverBtn::None) {
        self->hoverBtn_ = HoverBtn::None;
        if (self->mode_ == Mode::Recording) {
            self->renderCurrent();
        }
    }
}

void WaylandCaretOverlay::onPointerMotion(void *data, wl_pointer *, uint32_t, wl_fixed_t sx,
                                          wl_fixed_t sy) {
    auto *self = static_cast<WaylandCaretOverlay *>(data);
    if (!self->pointerOver_) {
        return;
    }
    if (self->mode_ == Mode::Mini && self->miniIsError_) {
        self->hide();
        return;
    }
    if (self->mode_ != Mode::Recording) {
        return;
    }
    double x = wl_fixed_to_double(sx);
    double y = wl_fixed_to_double(sy);
    if (self->pointerDragging_) {
        double dy = y - self->pointerDragLastY_;
        self->pointerDragLastY_ = y;
        self->pointerX_ = x;
        self->pointerY_ = y;
        self->scrollBy(-dy);
        return;
    }
    self->updateHover(x, y);
}

void WaylandCaretOverlay::onPointerButton(void *data, wl_pointer *, uint32_t, uint32_t,
                                          uint32_t button, uint32_t state) {
    auto *self = static_cast<WaylandCaretOverlay *>(data);
    if (button != BTN_LEFT) {
        return;
    }
    if (state == WL_POINTER_BUTTON_STATE_RELEASED) {
        self->pointerDragging_ = false;
        return;
    }
    if (!self->pointerOver_) {
        return;
    }
    if (self->mode_ == Mode::Mini && self->miniIsError_) {
        self->hide();
        return;
    }
    if (self->mode_ != Mode::Recording) {
        return;
    }
    if (self->doneBtnRect_.contains(self->pointerX_, self->pointerY_)) {
        self->pointerOver_ = false;
        self->pointerDragging_ = false;
        self->hoverBtn_ = HoverBtn::None;
        if (self->onDone_) {
            self->onDone_();
        }
    } else if (self->cancelBtnRect_.contains(self->pointerX_, self->pointerY_)) {
        self->pointerOver_ = false;
        self->pointerDragging_ = false;
        self->hoverBtn_ = HoverBtn::None;
        if (self->onCancel_) {
            self->onCancel_();
        }
    } else if (self->maxScroll_ > 0.0) {
        self->pointerDragging_ = true;
        self->pointerDragLastY_ = self->pointerY_;
    }
}

void WaylandCaretOverlay::onPointerAxis(void *data, wl_pointer *, uint32_t, uint32_t axis,
                                        wl_fixed_t value) {
    auto *self = static_cast<WaylandCaretOverlay *>(data);
    if (!self->pointerOver_) {
        return;
    }
    if (self->mode_ == Mode::Mini && self->miniIsError_) {
        self->hide();
        return;
    }
    if (self->mode_ != Mode::Recording) {
        return;
    }
    if (axis == WL_POINTER_AXIS_VERTICAL_SCROLL) {
        self->scrollBy(wl_fixed_to_double(value) * 1.4);
    }
}
void WaylandCaretOverlay::onPointerFrame(void *, wl_pointer *) {}
void WaylandCaretOverlay::onPointerAxisSource(void *, wl_pointer *, uint32_t) {}
void WaylandCaretOverlay::onPointerAxisStop(void *, wl_pointer *, uint32_t, uint32_t) {}
void WaylandCaretOverlay::onPointerAxisDiscrete(void *, wl_pointer *, uint32_t, int32_t) {}

void WaylandCaretOverlay::onTouchDown(void *data, wl_touch *, uint32_t, uint32_t,
                                      wl_surface *surface, int32_t id, wl_fixed_t x,
                                      wl_fixed_t y) {
    auto *self = static_cast<WaylandCaretOverlay *>(data);
    if (surface != self->surface_) {
        return;
    }
    if (self->mode_ == Mode::Mini && self->miniIsError_) {
        self->hide();
        return;
    }
    if (self->mode_ != Mode::Recording || self->touchActive_) {
        return;
    }
    double tx = wl_fixed_to_double(x);
    double ty = wl_fixed_to_double(y);
    self->touchActive_ = true;
    self->touchDragged_ = false;
    self->touchId_ = id;
    self->touchStartX_ = tx;
    self->touchStartY_ = ty;
    self->touchLastY_ = ty;

    HoverBtn next = HoverBtn::None;
    if (self->doneBtnRect_.contains(tx, ty)) {
        next = HoverBtn::Done;
    } else if (self->cancelBtnRect_.contains(tx, ty)) {
        next = HoverBtn::Cancel;
    }
    if (next != self->hoverBtn_) {
        self->hoverBtn_ = next;
        self->renderCurrent();
    }
}

void WaylandCaretOverlay::onTouchMotion(void *data, wl_touch *, uint32_t, int32_t id,
                                        wl_fixed_t, wl_fixed_t y) {
    auto *self = static_cast<WaylandCaretOverlay *>(data);
    if (!self->touchActive_ || id != self->touchId_ || self->mode_ != Mode::Recording) {
        return;
    }
    double ty = wl_fixed_to_double(y);
    double dy = ty - self->touchLastY_;
    self->touchLastY_ = ty;
    if (!self->touchDragged_ && std::abs(ty - self->touchStartY_) > 5.0) {
        self->touchDragged_ = true;
        if (self->hoverBtn_ != HoverBtn::None) {
            self->hoverBtn_ = HoverBtn::None;
            self->renderCurrent();
        }
    }
    if (self->touchDragged_) {
        self->scrollBy(-dy);
    }
}

void WaylandCaretOverlay::onTouchUp(void *data, wl_touch *, uint32_t, uint32_t, int32_t id) {
    auto *self = static_cast<WaylandCaretOverlay *>(data);
    if (!self->touchActive_ || id != self->touchId_) {
        return;
    }
    bool dragged = self->touchDragged_;
    double tx = self->touchStartX_;
    double ty = self->touchStartY_;
    self->touchActive_ = false;
    self->touchDragged_ = false;
    self->hoverBtn_ = HoverBtn::None;

    if (!dragged && self->mode_ == Mode::Recording) {
        if (self->doneBtnRect_.contains(tx, ty)) {
            if (self->onDone_) {
                self->onDone_();
            }
            return;
        }
        if (self->cancelBtnRect_.contains(tx, ty)) {
            if (self->onCancel_) {
                self->onCancel_();
            }
            return;
        }
        self->renderCurrent();
    }
}

void WaylandCaretOverlay::onTouchFrame(void *, wl_touch *) {}

void WaylandCaretOverlay::onTouchCancel(void *data, wl_touch *) {
    auto *self = static_cast<WaylandCaretOverlay *>(data);
    self->touchActive_ = false;
    self->touchDragged_ = false;
    if (self->hoverBtn_ != HoverBtn::None) {
        self->hoverBtn_ = HoverBtn::None;
        if (self->mode_ == Mode::Recording) {
            self->renderCurrent();
        }
    }
}

void WaylandCaretOverlay::onTouchShape(void *, wl_touch *, int32_t, wl_fixed_t, wl_fixed_t) {}
void WaylandCaretOverlay::onTouchOrientation(void *, wl_touch *, int32_t, wl_fixed_t) {}

void WaylandCaretOverlay::onPreferredScale(void *data, wp_fractional_scale_v1 *,
                                           uint32_t scale120) {
    auto *self = static_cast<WaylandCaretOverlay *>(data);
    if (scale120 >= 60 && scale120 <= 600 && scale120 != self->scale120_) {
        self->scale120_ = scale120;
        if (self->mode_ != Mode::Hidden) {
            self->renderCurrent();
        }
    }
}

void WaylandCaretOverlay::onBufferRelease(void *data, wl_buffer *buffer) {
    auto *sb = static_cast<ShmBuffer *>(data);
    wl_buffer_destroy(buffer);
    if (sb) {
        if (sb->data && sb->size > 0) {
            munmap(sb->data, sb->size);
        }
        delete sb;
    }
}

void WaylandCaretOverlay::attachDisplay(wl_display *display) {
    if (!display) {
        return;
    }
    if (display_ && isAvailable()) {
        return;
    }

    cleanupDisplay();
    display_ = display;
    registry_ = wl_display_get_registry(display_);
    if (!registry_) {
        display_ = nullptr;
        return;
    }

    static const wl_registry_listener kRegListener = {
        WaylandCaretOverlay::onRegistryGlobal,
        WaylandCaretOverlay::onRegistryRemove,
    };
    wl_registry_add_listener(registry_, &kRegListener, this);
    // Do NOT call wl_display_roundtrip() here: attachDisplay() runs during Fcitx5's
    // AddonManager::load(), where synchronous dispatch can re-enter WaylandIM activation
    // before Instance::initialize() completes. Fcitx5's Wayland loop dispatches globals
    // and seat capabilities asynchronously right after startup.
    wl_display_flush(display_);
}

void WaylandCaretOverlay::detachDisplay(wl_display *display) {
    if (display_ == display) {
        cleanupDisplay();
    }
}

bool WaylandCaretOverlay::isAvailable() const {
    return display_ && compositor_ && shm_ && (inputPanel_ != nullptr || layerShell_ != nullptr);
}

bool WaylandCaretOverlay::isCaretFollow() const {
    return isAvailable() && inputPanel_ != nullptr;
}

void WaylandCaretOverlay::onLayerConfigure(void *data, zwlr_layer_surface_v1 *surf,
                                           uint32_t serial, uint32_t, uint32_t) {
#ifdef HAVE_WLR_LAYER_SHELL
    auto *self = static_cast<WaylandCaretOverlay *>(data);
    zwlr_layer_surface_v1_ack_configure(surf, serial);
    bool first = !self->layerConfigured_;
    self->layerConfigured_ = true;
    if (first && self->mode_ != Mode::Hidden && self->surface_) {
        self->renderCurrent();
    }
#else
    (void)data;
    (void)surf;
    (void)serial;
#endif
}

void WaylandCaretOverlay::onLayerClosed(void *data, zwlr_layer_surface_v1 *) {
    auto *self = static_cast<WaylandCaretOverlay *>(data);
    self->cleanupSurface();
}

void WaylandCaretOverlay::setAppearance(double opacity, bool blur) {
    opacity_ = std::clamp(opacity, 0.35, 1.0);
    blur_ = blur;
    if (mode_ != Mode::Hidden && isAvailable()) {
        renderCurrent();
    }
}

void WaylandCaretOverlay::setLanguage(UiLang lang) {
    lang_ = lang;
    if (mode_ != Mode::Hidden && isAvailable()) {
        renderCurrent();
    }
}

void WaylandCaretOverlay::ensureSurface() {
    if (surface_ || !isAvailable()) {
        return;
    }
    surface_ = wl_compositor_create_surface(compositor_);
    if (!surface_) {
        return;
    }
    wl_surface_set_user_data(surface_, gZeroSurfaceGuard);

    if (inputPanel_) {
        panelSurface_ = zwp_input_panel_v1_get_input_panel_surface(inputPanel_, surface_);
        if (panelSurface_) {
            zwp_input_panel_surface_v1_set_overlay_panel(panelSurface_);
        }
    }
#ifdef HAVE_WLR_LAYER_SHELL
    else if (layerShell_) {
        layerConfigured_ = false;
        layerW_ = 0;
        layerH_ = 0;
        layerSurface_ = zwlr_layer_shell_v1_get_layer_surface(
            layerShell_, surface_, nullptr, ZWLR_LAYER_SHELL_V1_LAYER_OVERLAY,
            "fcitx5-agy-voice");
        if (layerSurface_) {
            static const zwlr_layer_surface_v1_listener kLayerListener = {
                WaylandCaretOverlay::onLayerConfigure,
                WaylandCaretOverlay::onLayerClosed,
            };
            zwlr_layer_surface_v1_add_listener(layerSurface_, &kLayerListener, this);
            zwlr_layer_surface_v1_set_anchor(layerSurface_, ZWLR_LAYER_SURFACE_V1_ANCHOR_BOTTOM);
            zwlr_layer_surface_v1_set_margin(layerSurface_, 0, 0, 18, 0);
            zwlr_layer_surface_v1_set_exclusive_zone(layerSurface_, 0);
            zwlr_layer_surface_v1_set_keyboard_interactivity(
                layerSurface_, ZWLR_LAYER_SURFACE_V1_KEYBOARD_INTERACTIVITY_NONE);
        }
    }
#endif

    if (viewporter_) {
        viewport_ = wp_viewporter_get_viewport(viewporter_, surface_);
    }
    if (fracScaleMgr_) {
        fracScale_ = wp_fractional_scale_manager_v1_get_fractional_scale(fracScaleMgr_, surface_);
        static const wp_fractional_scale_v1_listener kScaleListener = {
            WaylandCaretOverlay::onPreferredScale,
        };
        wp_fractional_scale_v1_add_listener(fracScale_, &kScaleListener, this);
    }
#ifdef HAVE_EXT_BACKGROUND_EFFECT
    if (bgEffectMgr_) {
        bgEffect_ = ext_background_effect_manager_v1_get_background_effect(bgEffectMgr_, surface_);
    }
#endif
}

void WaylandCaretOverlay::applyInputAndBlur(int pad, int cardW, int cardH, int radius,
                                            bool clickable) {
    if (!compositor_ || !surface_) {
        return;
    }
    wl_region *inputReg = wl_compositor_create_region(compositor_);
    if (clickable) {
        // Only the card interior receives pointer events.
        wl_region_add(inputReg, pad, pad, cardW, cardH);
    }
    wl_surface_set_input_region(surface_, inputReg);
    wl_region_destroy(inputReg);

#ifdef HAVE_EXT_BACKGROUND_EFFECT
    if (bgEffect_) {
        if (blur_ && cardW > 4 && cardH > 4) {
            wl_region *blurReg = wl_compositor_create_region(compositor_);
            // Build a tight rounded-rectangle scanline region whose outer corners stay
            // strictly inside the card's rounded border while leaving no unblurred gap
            // under the frosted interior.
            const int r = std::clamp(radius, 0, std::min(cardW, cardH) / 2);
            const double rf = static_cast<double>(r);

            for (int row = 1; row < r; ++row) {
                const double dyCenter = rf - (static_cast<double>(row) + 0.5);
                const double span = std::sqrt(std::max(0.0, (rf - 0.3) * (rf - 0.3) - dyCenter * dyCenter));
                int inset = std::clamp(static_cast<int>(std::ceil(rf - span - 0.5)), 1, cardW / 2);
                // Guarantee the outer-most pixel corner never protrudes past the rounded border.
                while (inset < r &&
                       std::hypot(rf - static_cast<double>(inset),
                                  rf - static_cast<double>(row)) > rf + 0.15) {
                    ++inset;
                }
                const int rw = cardW - 2 * inset;
                if (rw > 0) {
                    wl_region_add(blurReg, pad + inset, pad + row, rw, 1);
                    wl_region_add(blurReg, pad + inset, pad + cardH - 1 - row, rw, 1);
                }
            }
            if (cardH > 2 * r) {
                wl_region_add(blurReg, pad + 1, pad + r, cardW - 2, cardH - 2 * r);
            }

            ext_background_effect_surface_v1_set_blur_region(bgEffect_, blurReg);
            wl_region_destroy(blurReg);
        } else {
            ext_background_effect_surface_v1_set_blur_region(bgEffect_, nullptr);
        }
    }
#else
    (void)radius;
#endif
}

void WaylandCaretOverlay::cleanupSurface() {
    pointerOver_ = false;
    pointerDragging_ = false;
    touchActive_ = false;
    touchDragged_ = false;
    hoverBtn_ = HoverBtn::None;
    doneBtnRect_ = {};
    cancelBtnRect_ = {};

#ifdef HAVE_EXT_BACKGROUND_EFFECT
    if (bgEffect_) {
        ext_background_effect_surface_v1_destroy(bgEffect_);
        bgEffect_ = nullptr;
    }
#endif
    if (viewport_) {
        wp_viewport_destroy(viewport_);
        viewport_ = nullptr;
    }
    if (fracScale_) {
        wp_fractional_scale_v1_destroy(fracScale_);
        fracScale_ = nullptr;
    }
    if (panelSurface_) {
        zwp_input_panel_surface_v1_destroy(panelSurface_);
        panelSurface_ = nullptr;
    }
#ifdef HAVE_WLR_LAYER_SHELL
    if (layerSurface_) {
        zwlr_layer_surface_v1_destroy(layerSurface_);
        layerSurface_ = nullptr;
    }
    layerConfigured_ = false;
    layerW_ = 0;
    layerH_ = 0;
#endif
    if (surface_) {
        wl_surface_destroy(surface_);
        surface_ = nullptr;
    }
    if (display_) {
        wl_display_flush(display_);
    }
}

void WaylandCaretOverlay::cleanupDisplay() {
    mode_ = Mode::Hidden;
    text_.clear();
    cleanupSurface();
    if (touch_) {
        wl_touch_destroy(touch_);
        touch_ = nullptr;
    }
    if (pointer_) {
        wl_pointer_destroy(pointer_);
        pointer_ = nullptr;
    }
    if (seat_) {
        wl_seat_destroy(seat_);
        seat_ = nullptr;
    }
#ifdef HAVE_EXT_BACKGROUND_EFFECT
    if (bgEffectMgr_) {
        ext_background_effect_manager_v1_destroy(bgEffectMgr_);
        bgEffectMgr_ = nullptr;
    }
#endif
    if (fracScaleMgr_) {
        wp_fractional_scale_manager_v1_destroy(fracScaleMgr_);
        fracScaleMgr_ = nullptr;
    }
    if (viewporter_) {
        wp_viewporter_destroy(viewporter_);
        viewporter_ = nullptr;
    }
    if (inputPanel_) {
        zwp_input_panel_v1_destroy(inputPanel_);
        inputPanel_ = nullptr;
    }
#ifdef HAVE_WLR_LAYER_SHELL
    if (layerShell_) {
        zwlr_layer_shell_v1_destroy(layerShell_);
        layerShell_ = nullptr;
    }
#endif
    if (shm_) {
        wl_shm_destroy(shm_);
        shm_ = nullptr;
    }
    if (compositor_) {
        wl_compositor_destroy(compositor_);
        compositor_ = nullptr;
    }
    if (registry_) {
        wl_registry_destroy(registry_);
        registry_ = nullptr;
    }
    display_ = nullptr;
}

void WaylandCaretOverlay::showRecording(const std::string &text) {
    if (!isAvailable()) {
        return;
    }
    if (mode_ != Mode::Recording || text.empty()) {
        sessionMaxCardW_ = 0;
        sessionMaxCardH_ = 0;
        scrollOffset_ = 0.0;
        maxScroll_ = 0.0;
        autoScrollBottom_ = true;
    }
    mode_ = Mode::Recording;
    text_ = text;
    ensureSurface();
    renderCurrent();
}

void WaylandCaretOverlay::showMini(const std::string &label, bool isError) {
    if (!isAvailable()) {
        return;
    }
    sessionMaxCardW_ = 0;
    sessionMaxCardH_ = 0;
    scrollOffset_ = 0.0;
    maxScroll_ = 0.0;
    autoScrollBottom_ = true;
    mode_ = Mode::Mini;
    miniIsError_ = isError;
    text_ = label.empty() ? std::string(overlayStrings(lang_).processing) : label;
    pointerOver_ = false;
    pointerDragging_ = false;
    touchActive_ = false;
    touchDragged_ = false;
    hoverBtn_ = HoverBtn::None;
    doneBtnRect_ = {};
    cancelBtnRect_ = {};
    ensureSurface();
    renderCurrent();
}

void WaylandCaretOverlay::hide() {
    sessionMaxCardW_ = 0;
    sessionMaxCardH_ = 0;
    scrollOffset_ = 0.0;
    maxScroll_ = 0.0;
    autoScrollBottom_ = true;
    mode_ = Mode::Hidden;
    text_.clear();
    cleanupSurface();
}

void WaylandCaretOverlay::renderCurrent() {
    if (!isAvailable() || !surface_ || mode_ == Mode::Hidden) {
        return;
    }

    const double scale = viewporter_ ? (static_cast<double>(scale120_) / 120.0) : 1.0;
    const int pad = (mode_ == Mode::Mini) ? 6 : 10;

    int cardW = 100;
    int cardH = 30;
    double radius = 18.0;

    std::string displayText;
    std::string headerLeft;
    double bodyFontPx = 15.5;
    double bodyFixedLineH = 22.0;

    cairo_surface_t *tmpSurf = cairo_image_surface_create(CAIRO_FORMAT_ARGB32, 1, 1);
    cairo_t *tmpCr = cairo_create(tmpSurf);
    cairo_scale(tmpCr, scale, scale);

    cairo_font_options_t *fontOpts = cairo_font_options_create();
    cairo_font_options_set_antialias(fontOpts, CAIRO_ANTIALIAS_GRAY);
    cairo_font_options_set_hint_metrics(fontOpts, CAIRO_HINT_METRICS_OFF);
    cairo_set_font_options(tmpCr, fontOpts);

    int textBlockW = 0;
    int textBlockH = 0;
    int renderTextW = 0;
    int visibleTextH = 0;
    const int maxTextH = 204;

    const auto &uiStr = overlayStrings(lang_);

    auto measureInkWidth = [&](const char *fontStr, double px, const std::string &txt) -> double {
        PangoLayout *l = pango_cairo_create_layout(tmpCr);
        pango_cairo_context_set_font_options(pango_layout_get_context(l), fontOpts);
        PangoFontDescription *fd = pango_font_description_from_string(fontStr);
        pango_font_description_set_absolute_size(fd, px * PANGO_SCALE);
        pango_layout_set_font_description(l, fd);
        pango_layout_set_text(l, txt.c_str(), -1);
        pango_cairo_update_layout(tmpCr, l);
        PangoRectangle ink{}, log{};
        pango_layout_get_pixel_extents(l, &ink, &log);
        pango_font_description_free(fd);
        g_object_unref(l);
        return static_cast<double>(ink.width);
    };

    auto opticalMidY = [&](cairo_t *targetCr, PangoFontDescription *fd, PangoLayout *targetLayout) {
        PangoLayout *ref = pango_cairo_create_layout(targetCr);
        pango_cairo_context_set_font_options(pango_layout_get_context(ref), fontOpts);
        pango_layout_set_font_description(ref, fd);
        pango_layout_set_text(ref, uiStr.opticalRef, -1);
        pango_cairo_update_layout(targetCr, ref);
        PangoRectangle rInk{}, rLog{};
        pango_layout_get_pixel_extents(ref, &rInk, &rLog);
        double refBase = static_cast<double>(pango_layout_get_baseline(ref)) / PANGO_SCALE;
        double refMid = rInk.y + rInk.height * 0.5;
        g_object_unref(ref);
        double targetBase =
            static_cast<double>(pango_layout_get_baseline(targetLayout)) / PANGO_SCALE;
        return targetBase - (refBase - refMid);
    };

    double doneW = 52.0;
    double cancelW = 58.0;

    if (mode_ == Mode::Mini) {
        double miniW = measureInkWidth("Sans Medium", 11.5, text_);
        cardW = std::clamp(static_cast<int>(std::ceil(23.0 + miniW + 14.0)), 96, 520);
        cardH = 28;
        radius = cardH * 0.5;
    } else {
        doneW = std::max(46.0, std::ceil(measureInkWidth("Sans Medium", 11.5, uiStr.done)) + 22.0);
        cancelW = std::max(46.0, std::ceil(measureInkWidth("Sans Medium", 11.5, uiStr.cancel)) + 22.0);

        size_t chars = utf8CharCount(text_);
        headerLeft = (chars == 0) ? std::string(uiStr.listening)
                                  : (std::to_string(chars) + uiStr.charsSuffix);
        const double headerLeftW = std::ceil(measureInkWidth("Sans Medium", 11.5, headerLeft));
        const int minHeaderCardW =
            static_cast<int>(std::ceil(24.0 + headerLeftW + 18.0 + doneW + 6.0 + cancelW + 9.0));
        const int minCardW = std::max(246, minHeaderCardW);

        if (chars == 0) {
            cardW = minCardW;
            cardH = 40;
            maxScroll_ = 0.0;
            scrollOffset_ = 0.0;
            radius = 20.0;
        } else {
            displayText = utf8TailChars(text_, 1800);
            if (chars <= 48) {
                bodyFontPx = 15.5;
                bodyFixedLineH = 22.0;
            } else if (chars <= 120) {
                bodyFontPx = 14.0;
                bodyFixedLineH = 19.5;
            } else {
                bodyFontPx = 13.0;
                bodyFixedLineH = 17.5;
            }

            const int maxCardW = std::max(460, minCardW);
            const int horizPad = 24;
            const int maxTextW = maxCardW - horizPad;

            PangoLayout *layout = pango_cairo_create_layout(tmpCr);
            pango_cairo_context_set_font_options(pango_layout_get_context(layout), fontOpts);
            PangoFontDescription *fd = pango_font_description_from_string("Sans");
            pango_font_description_set_absolute_size(fd, bodyFontPx * PANGO_SCALE);
            pango_layout_set_font_description(layout, fd);
            pango_layout_set_wrap(layout, PANGO_WRAP_WORD_CHAR);
            pango_layout_set_width(layout, maxTextW * PANGO_SCALE);
            PangoAttrList *attrs = pango_attr_list_new();
            pango_attr_list_insert(
                attrs, pango_attr_line_height_new_absolute(
                           static_cast<int>(std::lround(bodyFixedLineH * PANGO_SCALE))));
            pango_layout_set_attributes(layout, attrs);
            pango_attr_list_unref(attrs);
            pango_layout_set_text(layout, displayText.c_str(), -1);
            pango_cairo_update_layout(tmpCr, layout);

            pango_layout_get_pixel_size(layout, &textBlockW, &textBlockH);
            int lineCount = pango_layout_get_line_count(layout);
            pango_font_description_free(fd);
            g_object_unref(layout);

            // Keep wrap width identical between measure and render so multi-line text never re-wraps.
            if (lineCount <= 1) {
                cardW = std::clamp(textBlockW + horizPad + 14, minCardW, maxCardW);
                renderTextW = cardW - horizPad;
            } else {
                cardW = maxCardW;
                renderTextW = maxTextW;
            }

            // Keep dimensions monotonically non-decreasing within one recording session so
            // font-size shrinkage or streaming draft revisions never cause the compositor to
            // flip the input-panel popup back and forth above/below the caret.
            cardW = std::max(cardW, sessionMaxCardW_);
            if (cardW > renderTextW + horizPad) {
                renderTextW = cardW - horizPad;
            }
            visibleTextH = std::min(textBlockH + 4, maxTextH);
            cardH = std::max(38 + visibleTextH + 10, sessionMaxCardH_);
            visibleTextH = std::max(visibleTextH, cardH - 48);
            sessionMaxCardW_ = cardW;
            sessionMaxCardH_ = cardH;
            radius = 18.0;
        }
    }

    cairo_destroy(tmpCr);
    cairo_surface_destroy(tmpSurf);

    const int logicalW = cardW + pad * 2;
    const int logicalH = cardH + pad * 2;

#ifdef HAVE_WLR_LAYER_SHELL
    if (layerSurface_) {
        if (layerW_ != logicalW || layerH_ != logicalH) {
            layerW_ = logicalW;
            layerH_ = logicalH;
            zwlr_layer_surface_v1_set_size(layerSurface_, static_cast<uint32_t>(logicalW),
                                           static_cast<uint32_t>(logicalH));
        }
        if (!layerConfigured_) {
            cairo_font_options_destroy(fontOpts);
            wl_surface_commit(surface_);
            wl_display_flush(display_);
            return;
        }
    }
#endif

    const int bufW = std::max(1, static_cast<int>(std::lround(logicalW * scale)));
    const int bufH = std::max(1, static_cast<int>(std::lround(logicalH * scale)));
    const int stride = cairo_format_stride_for_width(CAIRO_FORMAT_ARGB32, bufW);
    const size_t byteSize = static_cast<size_t>(stride) * static_cast<size_t>(bufH);

    int fd = createShmFile(byteSize);
    if (fd < 0) {
        cairo_font_options_destroy(fontOpts);
        return;
    }
    void *mem = mmap(nullptr, byteSize, PROT_READ | PROT_WRITE, MAP_SHARED, fd, 0);
    if (mem == MAP_FAILED) {
        close(fd);
        cairo_font_options_destroy(fontOpts);
        return;
    }
    std::memset(mem, 0, byteSize);

    cairo_surface_t *surf = cairo_image_surface_create_for_data(
        static_cast<unsigned char *>(mem), CAIRO_FORMAT_ARGB32, bufW, bufH, stride);
    cairo_t *cr = cairo_create(surf);
    cairo_scale(cr, static_cast<double>(bufW) / logicalW, static_cast<double>(bufH) / logicalH);
    cairo_set_font_options(cr, fontOpts);

    // When blur is enabled, use a gentler tint alpha so frosted glass stays visibly translucent.
    const double baseAlpha = blur_ ? std::clamp(opacity_ * 0.80, 0.34, 0.82) : opacity_;
    const double bgAlpha = (mode_ == Mode::Mini) ? std::min(baseAlpha, 0.72) : baseAlpha;

    // Soft multi-layer Antigravity-style ambient shadow (only visible outside card via SOURCE fill)
    if (mode_ == Mode::Mini) {
        drawRoundedRect(cr, pad - 0.5, pad + 1.0, cardW + 1.0, cardH + 1.0, radius + 0.5);
        cairo_set_source_rgba(cr, 0.06, 0.09, 0.16, 0.07);
        cairo_fill(cr);
    } else {
        const struct {
            double expand;
            double offsetY;
            double alpha;
        } shadows[] = {
            {4.0, 3.5, 0.025},
            {2.2, 2.2, 0.045},
            {0.8, 1.0, 0.065},
        };
        for (const auto &sh : shadows) {
            drawRoundedRect(cr, pad - sh.expand, pad + sh.offsetY - sh.expand * 0.5,
                            cardW + sh.expand * 2.0, cardH + sh.expand * 1.5,
                            radius + sh.expand * 0.6);
            cairo_set_source_rgba(cr, 0.06, 0.09, 0.16, sh.alpha);
            cairo_fill(cr);
        }
    }

    // Crisp anti-aliased light card with exact clean alpha
    cairo_save(cr);
    cairo_set_operator(cr, CAIRO_OPERATOR_SOURCE);
    drawRoundedRect(cr, pad, pad, cardW, cardH, radius);
    cairo_set_source_rgba(cr, 1.0, 1.0, 1.0, bgAlpha);
    cairo_fill(cr);
    cairo_restore(cr);

    // Delicate Antigravity hairline border
    drawRoundedRect(cr, pad + 0.5, pad + 0.5, cardW - 1.0, cardH - 1.0, radius - 0.5);
    if (mode_ == Mode::Mini && miniIsError_) {
        cairo_set_source_rgba(cr, 0.86, 0.22, 0.22, 0.30);
    } else {
        cairo_set_source_rgba(cr, 0.06, 0.09, 0.16, mode_ == Mode::Mini ? 0.10 : 0.11);
    }
    cairo_set_line_width(cr, 1.0);
    cairo_stroke(cr);

    if (mode_ == Mode::Mini) {
        doneBtnRect_ = {};
        cancelBtnRect_ = {};

        const double cy = pad + cardH * 0.5;
        cairo_arc(cr, pad + 14.0, cy, 3.0, 0.0, 2.0 * kPi);
        if (miniIsError_) {
            cairo_set_source_rgba(cr, 0.86, 0.22, 0.22, 0.92);
        } else {
            cairo_set_source_rgba(cr, 0.23, 0.51, 0.96, 0.85);
        }
        cairo_fill(cr);

        PangoLayout *layout = pango_cairo_create_layout(cr);
        pango_cairo_context_set_font_options(pango_layout_get_context(layout), fontOpts);
        PangoFontDescription *fd = pango_font_description_from_string("Sans Medium");
        pango_font_description_set_absolute_size(fd, 11.5 * PANGO_SCALE);
        pango_layout_set_font_description(layout, fd);
        pango_layout_set_width(layout, (cardW - 35) * PANGO_SCALE);
        pango_layout_set_ellipsize(layout, PANGO_ELLIPSIZE_END);
        pango_layout_set_text(layout, text_.c_str(), -1);
        pango_cairo_update_layout(cr, layout);
        PangoRectangle ink{}, logical{};
        pango_layout_get_pixel_extents(layout, &ink, &logical);
        double midY = opticalMidY(cr, fd, layout);
        cairo_move_to(cr, pad + 23.0 - ink.x, cy - midY);
        if (miniIsError_) {
            cairo_set_source_rgba(cr, 0.58, 0.14, 0.14, 0.95);
        } else {
            cairo_set_source_rgba(cr, 0.20, 0.25, 0.33, 0.90);
        }
        pango_cairo_show_layout(cr, layout);
        pango_font_description_free(fd);
        g_object_unref(layout);
    } else {
        const double headerCenterY = pad + (displayText.empty() ? cardH * 0.5 : 20.0);

        // Subtle red status circle
        cairo_arc(cr, pad + 15.0, headerCenterY, 3.0, 0.0, 2.0 * kPi);
        cairo_set_source_rgba(cr, 0.94, 0.27, 0.27, 0.72);
        cairo_fill(cr);

        // Left meta label (aligned by font cap-height/CJK optical midline, immune to descenders)
        PangoLayout *metaL = pango_cairo_create_layout(cr);
        pango_cairo_context_set_font_options(pango_layout_get_context(metaL), fontOpts);
        PangoFontDescription *metaFd = pango_font_description_from_string("Sans Medium");
        pango_font_description_set_absolute_size(metaFd, 11.5 * PANGO_SCALE);
        pango_layout_set_font_description(metaL, metaFd);
        pango_layout_set_text(metaL, headerLeft.c_str(), -1);
        pango_cairo_update_layout(cr, metaL);
        PangoRectangle metaInk{}, metaLog{};
        pango_layout_get_pixel_extents(metaL, &metaInk, &metaLog);
        double metaMidY = opticalMidY(cr, metaFd, metaL);
        cairo_move_to(cr, pad + 24.0 - metaInk.x, headerCenterY - metaMidY);
        cairo_set_source_rgba(cr, 0.48, 0.55, 0.64, 0.94);
        pango_cairo_show_layout(cr, metaL);
        pango_font_description_free(metaFd);
        g_object_unref(metaL);

        // Clickable pill buttons dynamically sized to fit any locale
        const double btnH = 24.0;
        const double gap = 6.0;
        const double btnY = headerCenterY - btnH * 0.5;
        const double cancelX = pad + cardW - 9.0 - cancelW;
        const double doneX = cancelX - gap - doneW;

        doneBtnRect_ = {doneX, btnY, doneW, btnH};
        cancelBtnRect_ = {cancelX, btnY, cancelW, btnH};

        auto drawPillButton = [&](const Rect &r, const char *label, bool primary, bool hovered) {
            drawRoundedRect(cr, r.x, r.y, r.w, r.h, r.h * 0.5);
            if (primary) {
                cairo_set_source_rgba(cr, 0.15, 0.39, 0.92, hovered ? 0.25 : 0.13);
            } else {
                cairo_set_source_rgba(cr, 0.06, 0.09, 0.16, hovered ? 0.12 : 0.055);
            }
            cairo_fill_preserve(cr);
            if (primary) {
                cairo_set_source_rgba(cr, 0.15, 0.39, 0.92, hovered ? 0.42 : 0.24);
            } else {
                cairo_set_source_rgba(cr, 0.58, 0.64, 0.72, hovered ? 0.45 : 0.28);
            }
            cairo_set_line_width(cr, 1.0);
            cairo_stroke(cr);

            PangoLayout *bl = pango_cairo_create_layout(cr);
            pango_cairo_context_set_font_options(pango_layout_get_context(bl), fontOpts);
            PangoFontDescription *bfd = pango_font_description_from_string("Sans Medium");
            pango_font_description_set_absolute_size(bfd, 11.5 * PANGO_SCALE);
            pango_layout_set_font_description(bl, bfd);
            pango_layout_set_text(bl, label, -1);
            pango_cairo_update_layout(cr, bl);
            PangoRectangle bInk{}, bLog{};
            pango_layout_get_pixel_extents(bl, &bInk, &bLog);
            double btnMidY = opticalMidY(cr, bfd, bl);
            cairo_move_to(cr, r.x + r.w * 0.5 - (bInk.x + bInk.width * 0.5),
                          r.y + r.h * 0.5 - btnMidY);
            if (primary) {
                cairo_set_source_rgba(cr, 0.11, 0.31, 0.85, 0.96);
            } else {
                cairo_set_source_rgba(cr, 0.30, 0.36, 0.46, 0.92);
            }
            pango_cairo_show_layout(cr, bl);
            pango_font_description_free(bfd);
            g_object_unref(bl);
        };

        drawPillButton(doneBtnRect_, uiStr.done, true, hoverBtn_ == HoverBtn::Done);
        drawPillButton(cancelBtnRect_, uiStr.cancel, false, hoverBtn_ == HoverBtn::Cancel);

        if (!displayText.empty()) {
            PangoLayout *body = pango_cairo_create_layout(cr);
            pango_cairo_context_set_font_options(pango_layout_get_context(body), fontOpts);
            PangoFontDescription *bodyFd = pango_font_description_from_string("Sans");
            pango_font_description_set_absolute_size(bodyFd, bodyFontPx * PANGO_SCALE);
            pango_layout_set_font_description(body, bodyFd);
            pango_layout_set_wrap(body, PANGO_WRAP_WORD_CHAR);
            pango_layout_set_width(body, renderTextW * PANGO_SCALE);
            PangoAttrList *attrs = pango_attr_list_new();
            pango_attr_list_insert(
                attrs, pango_attr_line_height_new_absolute(
                           static_cast<int>(std::lround(bodyFixedLineH * PANGO_SCALE))));
            pango_layout_set_attributes(body, attrs);
            pango_attr_list_unref(attrs);
            pango_layout_set_text(body, displayText.c_str(), -1);
            pango_cairo_update_layout(cr, body);

            int actualW = 0, actualH = 0;
            pango_layout_get_pixel_size(body, &actualW, &actualH);
            maxScroll_ = std::max(0.0, static_cast<double>(actualH - (visibleTextH - 2)));
            if (autoScrollBottom_) {
                scrollOffset_ = maxScroll_;
            } else {
                scrollOffset_ = std::clamp(scrollOffset_, 0.0, maxScroll_);
            }

            cairo_save(cr);
            cairo_rectangle(cr, pad + 11.0, pad + 35.0, renderTextW + 4.0, visibleTextH + 2.0);
            cairo_clip(cr);
            cairo_move_to(cr, pad + 12.0, pad + 36.0 - scrollOffset_);
            cairo_set_source_rgba(cr, 0.06, 0.09, 0.16, 0.96);
            pango_cairo_show_layout(cr, body);
            cairo_restore(cr);

            pango_font_description_free(bodyFd);
            g_object_unref(body);
        }
    }

    cairo_font_options_destroy(fontOpts);
    cairo_destroy(cr);
    cairo_surface_flush(surf);
    cairo_surface_destroy(surf);

    wl_shm_pool *pool = wl_shm_create_pool(shm_, fd, static_cast<int32_t>(byteSize));
    close(fd);
    wl_buffer *buffer =
        wl_shm_pool_create_buffer(pool, 0, bufW, bufH, stride, WL_SHM_FORMAT_ARGB8888);
    wl_shm_pool_destroy(pool);

    auto *sb = new ShmBuffer{buffer, mem, byteSize};
    static const wl_buffer_listener kBufListener = {WaylandCaretOverlay::onBufferRelease};
    wl_buffer_add_listener(buffer, &kBufListener, sb);

    if (viewport_) {
        wp_viewport_set_destination(viewport_, logicalW, logicalH);
    }
    applyInputAndBlur(pad, cardW, cardH, static_cast<int>(std::lround(radius)),
                      mode_ == Mode::Recording || (mode_ == Mode::Mini && miniIsError_));
    wl_surface_attach(surface_, buffer, 0, 0);
    wl_surface_damage_buffer(surface_, 0, 0, bufW, bufH);
    wl_surface_commit(surface_);
    wl_display_flush(display_);
}
