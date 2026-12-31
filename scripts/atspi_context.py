#!/usr/bin/env python3
"""Fast, time-bounded AT-SPI2 context collector with Collection fast-path and caret-aware reading."""

import subprocess
import time
from collections import deque

# Shell/overlay processes with windows that never hold user typing context.
SKIP_APPS = {
    "agy_voice_ui.py",
    "speech_languages_dialog.py",
    "plasmashell",
    "kwin",
    "kwin_wayland",
    "kwin_x11",
}


_A11Y_ENABLED_CACHE: str | None = None
_ATSPI_TIMEOUT_SET: bool = False


def check_a11y_enabled(use_cache: bool = True) -> str:
    global _A11Y_ENABLED_CACHE
    if use_cache and _A11Y_ENABLED_CACHE is not None:
        return _A11Y_ENABLED_CACHE
    try:
        out = subprocess.check_output(
            [
                "gdbus",
                "call",
                "--session",
                "--dest",
                "org.a11y.Bus",
                "--object-path",
                "/org/a11y/bus",
                "--method",
                "org.freedesktop.DBus.Properties.Get",
                "org.a11y.Status",
                "IsEnabled",
            ],
            text=True,
            timeout=0.3,
            stderr=subprocess.DEVNULL,
        ).strip()
        if "true" in out.lower():
            _A11Y_ENABLED_CACHE = out
        return out
    except Exception as e:
        return f"unknown ({type(e).__name__})"


def ensure_a11y_enabled() -> bool:
    """Enable toolkit-level AT-SPI2 via D-Bus and GSettings without starting Orca."""
    if "true" in check_a11y_enabled().lower():
        return True
    ok = False
    try:
        r = subprocess.run(
            [
                "gdbus",
                "call",
                "--session",
                "--dest",
                "org.a11y.Bus",
                "--object-path",
                "/org/a11y/bus",
                "--method",
                "org.freedesktop.DBus.Properties.Set",
                "org.a11y.Status",
                "IsEnabled",
                "<true>",
            ],
            timeout=1.0,
            check=False,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        if r.returncode == 0:
            ok = True
    except Exception:
        pass
    try:
        r = subprocess.run(
            [
                "gsettings",
                "set",
                "org.gnome.desktop.interface",
                "toolkit-accessibility",
                "true",
            ],
            timeout=1.0,
            check=False,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        if r.returncode == 0:
            ok = True
    except Exception:
        pass
    return ok


def _read_node_text(
    Atspi, node, max_chars: int = 360, caret_aware: bool = True, editable_hint: bool = False
) -> str:
    """Safely extract text via Atspi.Text (avoids deprecated Accessible.get_text and password fields)."""
    try:
        if node.get_role() == Atspi.Role.PASSWORD_TEXT:
            return ""
    except Exception:
        pass
    try:
        ti = node.get_text_iface()
        if ti is not None:
            nc = Atspi.Text.get_character_count(ti)
            if nc == 0:
                if editable_hint:
                    return ""
                try:
                    st = node.get_state_set()
                    if st and st.contains(Atspi.StateType.EDITABLE):
                        return ""
                except Exception:
                    pass
            if nc > 0:
                start = 0
                end = min(nc, max_chars)
                if caret_aware:
                    try:
                        caret = Atspi.Text.get_caret_offset(ti)
                    except Exception:
                        caret = -1
                    if 0 <= caret <= nc:
                        before = (max_chars * 2) // 3
                        start = max(0, caret - before)
                        end = min(nc, start + max_chars)
                        if end - start < max_chars and start > 0:
                            start = max(0, end - max_chars)
                    else:
                        start = max(0, nc - max_chars)
                        end = nc
                raw = Atspi.Text.get_text(ti, start, end) or ""
                cleaned = raw.replace("\ufffc", " ")
                return " ".join(cleaned.split())
    except Exception:
        pass
    try:
        name = (node.get_name() or "").replace("\ufffc", " ")
        return " ".join(name.split())
    except Exception:
        return ""


def _get_rect(Atspi, node) -> tuple[int, int, int, int] | None:
    try:
        comp = node.get_component_iface()
        if comp is not None:
            r = comp.get_extents(Atspi.CoordType.WINDOW)
            if r.width > 0 and r.height > 0:
                return (r.x, r.y, r.width, r.height)
    except Exception:
        pass
    return None


def _rank_list_node(
    Atspi, node, focus_rect: tuple[int, int, int, int] | None
) -> tuple[int, int, int] | None:
    """Rank visible LIST containers by geometry (prefer column overlapping focus, then largest area)."""
    rect = _get_rect(Atspi, node)
    if rect is None:
        return (0, 0, node.get_child_count())
    x, y, w, h = rect
    if w < 80 or h < 48:
        return None
    aligned = 0
    if focus_rect is not None:
        fx, _fy, fw, _fh = focus_rect
        overlap_x = max(0, min(x + w, fx + fw) - max(x, fx))
        if overlap_x > min(w, fw) // 3:
            aligned = 1
    return (aligned, w * h, node.get_child_count())


def _query_collection(Atspi, col, states_list, roles_list, limit: int):
    st = Atspi.StateSet()
    for s in states_list:
        st.add(s)
    st_type = Atspi.CollectionMatchType.ALL if states_list else Atspi.CollectionMatchType.NONE
    role_type = Atspi.CollectionMatchType.ANY if roles_list else Atspi.CollectionMatchType.NONE
    rule = Atspi.MatchRule.new(
        st,
        st_type,
        {},
        Atspi.CollectionMatchType.NONE,
        roles_list,
        role_type,
        [],
        Atspi.CollectionMatchType.NONE,
        False,
    )
    return col.get_matches(rule, Atspi.CollectionSortOrder.CANONICAL, limit, True)


def _strip_bidi(text: str) -> str:
    return "".join(ch for ch in text if ch not in "\u200e\u200f\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069")


def _trim_utf8_prefix(text: str, max_bytes: int) -> str:
    if max_bytes <= 0 or not text:
        return ""
    raw = text.encode("utf-8")
    if len(raw) <= max_bytes:
        return text
    return raw[:max_bytes].decode("utf-8", errors="ignore")


def collect_active_window_context_debug(
    max_chars: int = 800, timeout_ms: int = 650, max_bytes: int = 1800
) -> dict:
    """Return extracted text plus full diagnostic metadata for debugging AT-SPI2 coverage."""
    t0 = time.monotonic()
    info: dict = {
        "a11y_is_enabled": check_a11y_enabled(),
        "active_app": "",
        "active_window": "",
        "nodes_visited": 0,
        "text": "",
        "elapsed_ms": 0.0,
        "error": "",
    }
    if max_chars <= 0:
        return info
    try:
        import gi

        gi.require_version("Atspi", "2.0")
        from gi.repository import Atspi
    except Exception as e:
        info["error"] = f"Atspi import failed: {e}"
        info["elapsed_ms"] = round((time.monotonic() - t0) * 1000.0, 1)
        return info

    global _ATSPI_TIMEOUT_SET
    if not _ATSPI_TIMEOUT_SET:
        try:
            # Cap per-call/app AT-SPI D-Bus timeouts (default is 800ms/15s, which blows past our scan deadline).
            Atspi.set_timeout(120, 400)
        except Exception:
            pass
        _ATSPI_TIMEOUT_SET = True

    deadline = time.monotonic() + (timeout_ms / 1000.0)
    try:
        desktop = Atspi.get_desktop(0)
        if not desktop:
            info["error"] = "Atspi.get_desktop(0) returned None"
            info["elapsed_ms"] = round((time.monotonic() - t0) * 1000.0, 1)
            return info
        # Without a GLib main loop, libatspi never receives cache invalidation signals and keeps stale
        # CHILDREN/STATES in RAM forever across scans in long-lived worker processes.
        desktop.clear_cache()
    except Exception as e:
        info["error"] = f"get_desktop error: {e}"
        info["elapsed_ms"] = round((time.monotonic() - t0) * 1000.0, 1)
        return info

    active_win = None
    active_app_name = ""
    try:
        app_count = desktop.get_child_count()
        for i in range(app_count):
            if active_win is not None or time.monotonic() > deadline:
                break
            try:
                app = desktop.get_child_at_index(i)
                if not app:
                    continue
                aname = app.get_name() or "(unnamed)"
                if aname in SKIP_APPS:
                    continue
                win_count = app.get_child_count()
                if win_count == 0:
                    continue
                for j in range(win_count):
                    if time.monotonic() > deadline:
                        break
                    try:
                        win = app.get_child_at_index(j)
                        if not win:
                            continue
                        states = win.get_state_set()
                        if (
                            states
                            and not states.contains(Atspi.StateType.DEFUNCT)
                            and (
                                states.contains(Atspi.StateType.ACTIVE)
                                or states.contains(Atspi.StateType.FOCUSED)
                            )
                        ):
                            active_win = win
                            active_app_name = aname
                            break
                    except Exception:
                        continue
            except Exception:
                continue
    except Exception as e:
        info["error"] = f"app scan error: {e}"
        info["elapsed_ms"] = round((time.monotonic() - t0) * 1000.0, 1)
        return info

    if active_win is None:
        info["elapsed_ms"] = round((time.monotonic() - t0) * 1000.0, 1)
        return info

    info["active_app"] = active_app_name
    snippets: list[str] = []
    seen: set[str] = set()
    total = 0
    total_bytes = 0
    visited = 0

    def has_budget() -> bool:
        return total < max_chars and (max_bytes <= 0 or total_bytes < max_bytes)

    def add_snippet(raw: str, prefix: str = "", target_list: list[str] | None = None) -> bool:
        nonlocal total, total_bytes
        body = " ".join(_strip_bidi(raw).replace("\ufffc", " ").split())
        if len(body) < 2 or body in seen:
            return has_budget()
        seen.add(body)
        text = f"{prefix}{body}" if prefix else body
        rem_chars = max_chars - total
        if rem_chars <= 0:
            return False
        if len(text) > rem_chars:
            text = text[:rem_chars]
        if max_bytes > 0:
            rem_bytes = max_bytes - total_bytes
            if rem_bytes <= 0:
                return False
            text = _trim_utf8_prefix(text, rem_bytes)
            if not text:
                return False
        (target_list if target_list is not None else snippets).append(text)
        total += len(text) + 1
        total_bytes += len(text.encode("utf-8")) + 1
        return has_budget()

    try:
        win_title = " ".join(_strip_bidi(active_win.get_name() or "").split())
        info["active_window"] = win_title
        short_title = (win_title[:79] + "…") if len(win_title) > 80 else win_title
        if short_title:
            if active_app_name:
                add_snippet(short_title, prefix=f"[{active_app_name}] ")
            else:
                add_snippet(short_title)
            seen.add(win_title)
    except Exception:
        pass

    text_roles = [
        Atspi.Role.ENTRY,
        Atspi.Role.TEXT,
        Atspi.Role.PARAGRAPH,
        Atspi.Role.HEADING,
        Atspi.Role.STATIC,
        Atspi.Role.LABEL,
        Atspi.Role.LIST_ITEM,
        Atspi.Role.TERMINAL,
    ]
    text_role_set = set(text_roles) | {Atspi.Role.DOCUMENT_WEB, Atspi.Role.DOCUMENT_FRAME}

    # Fast path: Atspi.Collection (used by Firefox, Chromium, Qt6/Kate, GTK, etc.)
    col = None
    try:
        col = active_win.get_collection_iface()
    except Exception:
        col = None

    if col is not None and time.monotonic() < deadline:
        focus_rect: tuple[int, int, int, int] | None = None
        focus_rank: tuple[int, int] | None = None  # (is_editable, -area)

        # 1) Currently SHOWING + FOCUSED element (prioritizes the active input box / editor).
        try:
            for fn in _query_collection(
                Atspi, col, [Atspi.StateType.SHOWING, Atspi.StateType.FOCUSED], [], 4
            ):
                visited += 1
                rect = _get_rect(Atspi, fn)
                if rect is not None:
                    is_ed = 0
                    try:
                        fst = fn.get_state_set()
                        if fst and fst.contains(Atspi.StateType.EDITABLE):
                            is_ed = 1
                    except Exception:
                        pass
                    cand_rank = (is_ed, -(rect[2] * rect[3]))
                    if focus_rank is None or cand_rank > focus_rank:
                        focus_rank = cand_rank
                        focus_rect = rect
                txt = _read_node_text(Atspi, fn, max_chars=420, caret_aware=True)
                if txt:
                    add_snippet(txt, prefix="[focused] ")
        except Exception:
            pass

        # 2) Currently SHOWING + EDITABLE controls (editors, chat boxes, text inputs).
        found_editable = False
        if has_budget() and time.monotonic() < deadline:
            try:
                for en in _query_collection(
                    Atspi, col, [Atspi.StateType.SHOWING, Atspi.StateType.EDITABLE], [], 6
                ):
                    found_editable = True
                    visited += 1
                    txt = _read_node_text(
                        Atspi, en, max_chars=420, caret_aware=True, editable_hint=True
                    )
                    if txt and not add_snippet(txt, prefix="[input] "):
                        break
            except Exception:
                pass

        # 3) Active SHOWING web documents / terminals (Firefox, Chromium, Konsole).
        has_doc = False
        if has_budget() and time.monotonic() < deadline:
            try:
                docs = _query_collection(
                    Atspi,
                    col,
                    [Atspi.StateType.SHOWING],
                    [
                        Atspi.Role.DOCUMENT_WEB,
                        Atspi.Role.DOCUMENT_FRAME,
                        Atspi.Role.TERMINAL,
                    ],
                    3,
                )
                for doc in docs:
                    if not has_budget() or time.monotonic() >= deadline:
                        break
                    drole = doc.get_role()
                    if drole == Atspi.Role.TERMINAL:
                        has_doc = True
                        visited += 1
                        txt = _read_node_text(Atspi, doc, max_chars=max_chars - total, caret_aware=True)
                        if txt:
                            add_snippet(txt)
                        continue
                    has_doc = True
                    dcol = doc.get_collection_iface()
                    if dcol is None:
                        continue
                    if not found_editable:
                        try:
                            for en in _query_collection(
                                Atspi,
                                dcol,
                                [Atspi.StateType.SHOWING, Atspi.StateType.EDITABLE],
                                [],
                                4,
                            ):
                                visited += 1
                                txt = _read_node_text(
                                    Atspi, en, max_chars=360, caret_aware=True, editable_hint=True
                                )
                                if txt:
                                    add_snippet(txt, prefix="[input] ")
                        except Exception:
                            pass
                    try:
                        web_roles = [
                            Atspi.Role.HEADING,
                            Atspi.Role.PARAGRAPH,
                            Atspi.Role.TEXT,
                            Atspi.Role.STATIC,
                            Atspi.Role.ENTRY,
                        ]
                        nodes = _query_collection(
                            Atspi, dcol, [Atspi.StateType.SHOWING], web_roles, 50
                        )
                        for n in nodes:
                            visited += 1
                            if not has_budget() or time.monotonic() >= deadline:
                                break
                            txt = _read_node_text(Atspi, n, max_chars=240, caret_aware=False)
                            if txt and not add_snippet(txt):
                                break
                    except Exception:
                        pass
            except Exception:
                pass

        # 4) Native Qt/GTK content lists ranked by geometry (aligned with focus / largest area).
        if not has_doc and has_budget() and time.monotonic() < deadline:
            try:
                lists = _query_collection(
                    Atspi, col, [Atspi.StateType.SHOWING], [Atspi.Role.LIST], 8
                )
                ranked: list[tuple[tuple[int, int, int], object]] = []
                for lst in lists:
                    if lst.get_child_count() <= 1:
                        continue
                    score = _rank_list_node(Atspi, lst, focus_rect)
                    if score is not None:
                        ranked.append((score, lst))
                ranked.sort(key=lambda item: item[0], reverse=True)
                for _score, lst in ranked:
                    if not has_budget() or time.monotonic() >= deadline:
                        break
                    raw_cc = lst.get_child_count()
                    tail_list: list[str] = []
                    start_idx = max(0, raw_cc - 35)
                    for idx in range(raw_cc - 1, start_idx - 1, -1):
                        if not has_budget() or time.monotonic() >= deadline:
                            break
                        visited += 1
                        child = lst.get_child_at_index(idx)
                        if child is None:
                            continue
                        txt = _read_node_text(Atspi, child, max_chars=240, caret_aware=False)
                        if txt and not add_snippet(txt, target_list=tail_list):
                            break
                    tail_list.reverse()
                    snippets.extend(tail_list)
            except Exception:
                pass

    # Fallback BFS for native Qt/GTK apps without Collection or with remaining budget
    skip_subtree_roles = {
        Atspi.Role.MENU,
        Atspi.Role.MENU_BAR,
        Atspi.Role.MENU_ITEM,
        Atspi.Role.SCROLL_BAR,
        Atspi.Role.SEPARATOR,
        Atspi.Role.STATUS_BAR,
        Atspi.Role.PASSWORD_TEXT,
    }
    if has_budget() and time.monotonic() < deadline:
        queue = deque([active_win])
        max_nodes = 260
        bfs_visited = 0

        while queue and bfs_visited < max_nodes and has_budget() and time.monotonic() < deadline:
            node = queue.popleft()
            bfs_visited += 1
            visited += 1
            try:
                role = node.get_role()
                if role in skip_subtree_roles:
                    continue
                nst = node.get_state_set()
                if nst and not nst.contains(Atspi.StateType.VISIBLE):
                    continue
                if role in text_role_set:
                    txt = _read_node_text(Atspi, node, max_chars=320, caret_aware=True)
                    if txt and not add_snippet(txt):
                        break

                raw_cc = node.get_child_count()
                if raw_cc > 12:
                    # Collect tail items of large containers in chronological order without reversing the rest of BFS.
                    batch: list[str] = []
                    nested: list[object] = []
                    start_idx = max(0, raw_cc - 45)
                    for idx in range(raw_cc - 1, start_idx - 1, -1):
                        if not has_budget() or time.monotonic() > deadline:
                            break
                        child = node.get_child_at_index(idx)
                        if child is None:
                            continue
                        crole = child.get_role()
                        if crole in skip_subtree_roles:
                            continue
                        if crole in text_role_set:
                            visited += 1
                            txt = _read_node_text(Atspi, child, max_chars=240, caret_aware=False)
                            if txt and not add_snippet(txt, target_list=batch):
                                break
                        else:
                            nested.append(child)
                    batch.reverse()
                    snippets.extend(batch)
                    for child in reversed(nested):
                        queue.append(child)
                else:
                    for idx in range(raw_cc):
                        if time.monotonic() > deadline:
                            break
                        child = node.get_child_at_index(idx)
                        if child is not None:
                            queue.append(child)
            except Exception:
                continue

    info["nodes_visited"] = visited
    out_text = "\n".join(snippets)[:max_chars]
    if max_bytes > 0:
        out_text = _trim_utf8_prefix(out_text, max_bytes)
    info["text"] = out_text
    info["elapsed_ms"] = round((time.monotonic() - t0) * 1000.0, 1)
    return info


def collect_active_window_context(
    max_chars: int = 800, timeout_ms: int = 650, max_bytes: int = 1800
) -> str:
    return collect_active_window_context_debug(
        max_chars=max_chars, timeout_ms=timeout_ms, max_bytes=max_bytes
    )["text"]


if __name__ == "__main__":
    import json

    print(json.dumps(collect_active_window_context_debug(), ensure_ascii=False, indent=2))
