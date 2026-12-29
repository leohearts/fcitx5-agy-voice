#!/usr/bin/env python3
"""Fast, time-bounded AT-SPI2 context collector with Collection fast-path and caret-aware reading."""

import subprocess
import time
from collections import deque

# Background desktop daemons that never hold user typing context.
SKIP_APPS = {
    "xembedsniproxy",
    "gmenudbusmenuproxy",
    "kaccess",
    "xwaylandvideobridge",
    "xdg-desktop-portal-gtk",
    "xdg-desktop-portal-kde",
    "polkit-kde-authentication-agent-1",
    "kwalletd",
    "ksecretd",
    "org_kde_powerdevil",
    "kalendarac",
    "kded6",
    "baloorunner",
    "baloo_idle_monitor",
    "discover.notifier",
    "kdeconnect.daemon",
    "ActivityManager",
    "solaar",
    "kwin",
    "plasmashell",
    "agy_voice_ui.py",
}


def check_a11y_enabled() -> str:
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


def _read_node_text(Atspi, node, max_chars: int = 360, caret_aware: bool = True) -> str:
    """Safely extract text via Atspi.Text (avoids deprecated Accessible.get_text)."""
    try:
        ti = node.get_text_iface()
        if ti is not None:
            nc = Atspi.Text.get_character_count(ti)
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
                        after = max_chars - before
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


GENERIC_PLACEHOLDERS = {
    "write a message...",
    "write a message",
    "type a message...",
    "type a message",
    "send a message...",
    "message...",
    "search...",
    "search",
}


def _strip_bidi(text: str) -> str:
    return "".join(ch for ch in text if ch not in "\u200e\u200f\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069")


def collect_active_window_context_debug(max_chars: int = 800, timeout_ms: int = 220) -> dict:
    """Return extracted text plus full diagnostic metadata for debugging AT-SPI2 coverage."""
    t0 = time.monotonic()
    info: dict = {
        "a11y_is_enabled": check_a11y_enabled(),
        "apps_seen": [],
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

    deadline = time.monotonic() + (timeout_ms / 1000.0)
    try:
        desktop = Atspi.get_desktop(0)
        if not desktop:
            info["error"] = "Atspi.get_desktop(0) returned None"
            info["elapsed_ms"] = round((time.monotonic() - t0) * 1000.0, 1)
            return info
    except Exception as e:
        info["error"] = f"get_desktop error: {e}"
        info["elapsed_ms"] = round((time.monotonic() - t0) * 1000.0, 1)
        return info

    active_win = None
    active_app_name = ""
    try:
        app_count = desktop.get_child_count()
        for i in range(app_count):
            if time.monotonic() > deadline:
                break
            app = desktop.get_child_at_index(i)
            if not app:
                continue
            win_count = app.get_child_count()
            aname = app.get_name() or "(unnamed)"
            if win_count > 0:
                info["apps_seen"].append(f"{aname}({win_count}w)")
            if active_win is not None or win_count == 0 or aname in SKIP_APPS:
                continue
            for j in range(win_count):
                if time.monotonic() > deadline:
                    break
                win = app.get_child_at_index(j)
                if not win:
                    continue
                try:
                    states = win.get_state_set()
                    if states and (
                        states.contains(Atspi.StateType.ACTIVE)
                        or states.contains(Atspi.StateType.FOCUSED)
                    ):
                        active_win = win
                        active_app_name = aname
                        break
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
    visited = 0

    def add_snippet(raw: str, prefix: str = "", target_list: list[str] | None = None) -> bool:
        nonlocal total
        body = " ".join(_strip_bidi(raw).replace("\ufffc", " ").split())
        if len(body) < 2 or body.lower() in GENERIC_PLACEHOLDERS or body in seen:
            return total < max_chars
        seen.add(body)
        text = f"{prefix}{body}" if prefix else body
        remaining = max_chars - total
        if remaining <= 0:
            return False
        if len(text) > remaining:
            text = text[:remaining]
        (target_list if target_list is not None else snippets).append(text)
        total += len(text) + 1
        return total < max_chars

    try:
        win_title = " ".join(_strip_bidi(active_win.get_name() or "").split())
        info["active_window"] = win_title
        short_title = (win_title[:79] + "…") if len(win_title) > 80 else win_title
        if active_app_name and short_title:
            add_snippet(f"[{active_app_name}] {short_title}")
        elif short_title:
            add_snippet(short_title)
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
        # 1) Currently SHOWING + FOCUSED element (skips hidden tool panels/dialogs).
        try:
            for fn in _query_collection(
                Atspi, col, [Atspi.StateType.SHOWING, Atspi.StateType.FOCUSED], [], 4
            ):
                visited += 1
                txt = _read_node_text(Atspi, fn, max_chars=420, caret_aware=True)
                if txt:
                    add_snippet(txt, prefix="[focused] ")
        except Exception:
            pass

        # 2) Currently SHOWING + EDITABLE controls (editors, chat boxes, text inputs).
        if total < max_chars and time.monotonic() < deadline:
            try:
                for en in _query_collection(
                    Atspi, col, [Atspi.StateType.SHOWING, Atspi.StateType.EDITABLE], [], 6
                ):
                    visited += 1
                    txt = _read_node_text(Atspi, en, max_chars=420, caret_aware=True)
                    if txt and not add_snippet(txt, prefix="[input] "):
                        break
            except Exception:
                pass

        # 3) Active SHOWING web document content (Firefox / Chromium / Electron tabs).
        if total < max_chars and time.monotonic() < deadline:
            try:
                docs = _query_collection(
                    Atspi,
                    col,
                    [Atspi.StateType.SHOWING],
                    [Atspi.Role.DOCUMENT_WEB, Atspi.Role.DOCUMENT_FRAME],
                    3,
                )
                for doc in docs:
                    if total >= max_chars or time.monotonic() >= deadline:
                        break
                    dcol = doc.get_collection_iface()
                    if dcol is None:
                        continue
                    try:
                        for fn in _query_collection(
                            Atspi,
                            dcol,
                            [Atspi.StateType.SHOWING, Atspi.StateType.FOCUSED],
                            [],
                            4,
                        ):
                            visited += 1
                            txt = _read_node_text(Atspi, fn, max_chars=420, caret_aware=True)
                            if txt:
                                add_snippet(txt, prefix="[input] ")
                    except Exception:
                        pass
                    try:
                        for en in _query_collection(
                            Atspi,
                            dcol,
                            [Atspi.StateType.SHOWING, Atspi.StateType.EDITABLE],
                            [],
                            4,
                        ):
                            visited += 1
                            txt = _read_node_text(Atspi, en, max_chars=360, caret_aware=True)
                            if txt:
                                add_snippet(txt, prefix="[input] ")
                    except Exception:
                        pass
                    try:
                        nodes = _query_collection(
                            Atspi, dcol, [Atspi.StateType.SHOWING], text_roles, 40
                        )
                        tail_doc: list[str] = []
                        for n in reversed(nodes):
                            visited += 1
                            if total >= max_chars or time.monotonic() >= deadline:
                                break
                            txt = _read_node_text(Atspi, n, max_chars=240, caret_aware=False)
                            if txt and not add_snippet(txt, target_list=tail_doc):
                                break
                        tail_doc.reverse()
                        snippets.extend(tail_doc)
                    except Exception:
                        pass
            except Exception:
                pass

    # Fallback BFS for apps without Collection (or when Collection returned little)
    skip_subtree_roles = {
        Atspi.Role.MENU,
        Atspi.Role.MENU_BAR,
        Atspi.Role.MENU_ITEM,
        Atspi.Role.SCROLL_BAR,
        Atspi.Role.SEPARATOR,
        Atspi.Role.STATUS_BAR,
    }
    if total < max_chars // 2 and time.monotonic() < deadline:
        queue = deque([active_win])
        max_nodes = 160
        bfs_visited = 0
        tail_bfs: list[str] = []

        while queue and bfs_visited < max_nodes and total < max_chars and time.monotonic() < deadline:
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
                    if txt and not add_snippet(txt, target_list=tail_bfs):
                        break

                raw_cc = node.get_child_count()
                if raw_cc > 12:
                    # Prefer newest/bottom items in large lists (chat logs, timelines, terminals).
                    start_idx = max(0, raw_cc - 40)
                    indices = range(raw_cc - 1, start_idx - 1, -1)
                else:
                    indices = range(raw_cc)
                for idx in indices:
                    if time.monotonic() > deadline:
                        break
                    child = node.get_child_at_index(idx)
                    if child is not None:
                        queue.append(child)
            except Exception:
                continue
        tail_bfs.reverse()
        snippets.extend(tail_bfs)

    info["nodes_visited"] = visited
    info["text"] = "\n".join(snippets)[:max_chars]
    info["elapsed_ms"] = round((time.monotonic() - t0) * 1000.0, 1)
    return info


def collect_active_window_context(max_chars: int = 800, timeout_ms: int = 220) -> str:
    return collect_active_window_context_debug(max_chars=max_chars, timeout_ms=timeout_ms)["text"]


if __name__ == "__main__":
    import json

    print(json.dumps(collect_active_window_context_debug(), ensure_ascii=False, indent=2))
