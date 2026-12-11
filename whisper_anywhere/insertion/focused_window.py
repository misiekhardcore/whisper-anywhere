import json
import re
import subprocess
from abc import ABC, abstractmethod
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from time import monotonic
from typing import Callable

# The whole query is bounded by this, across both probes, so a compositor that
# does not answer quickly can never hold up insertion for long.
QUERY_TIMEOUT_SECONDS = 0.5

# Window classes of terminal emulators, matched case-insensitively against the
# focused window's class and title.
TERMINAL_NAMES = frozenset(
    {
        "alacritty",
        "com.mitchellh.ghostty",
        "foot",
        "ghostty",
        "gnome-terminal",
        "gnome-terminal-server",
        "hyper",
        "kgx",
        "kitty",
        "konsole",
        "lxterminal",
        "org.gnome.console",
        "org.gnome.terminal",
        "org.wezfurlong.wezterm",
        "qterminal",
        "rxvt",
        "sakura",
        "st",
        "tabby",
        "terminal",
        "terminator",
        "terminology",
        "termite",
        "tilix",
        "urxvt",
        "uxterm",
        "wezterm",
        "xfce4-terminal",
        "xterm",
    }
)

# Window classes of VS Code, whose integrated terminal needs a dedicated chord.
VSCODE_NAMES = frozenset({"com.microsoft.vscode", "com.microsoft.vscode-insiders"})


def vscode_terminal_chord_installed() -> bool:
    """True when VS Code has the Ctrl+Alt+V binding that pastes into the terminal."""
    for path in (
        Path.home() / ".config/Code/User/keybindings.json",
        Path.home() / ".config/Code - Insiders/User/keybindings.json",
    ):
        try:
            content = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        if '"ctrl+alt+v"' in content and "workbench.action.terminal.paste" in content:
            return True
    return False


class WindowKind(Enum):
    """Which paste chord a focused window needs."""

    VSCODE = "vscode"
    TERMINAL = "terminal"
    OTHER = "other"


class FocusedWindowQuery(ABC):
    """Classifies the focused window so insertion can pick a paste chord."""

    @abstractmethod
    def is_terminal(self) -> bool:
        """True for a recognisable terminal; unknown answers read as False."""

    def kind(self) -> WindowKind:
        """The paste target, defaulting to the terminal/other distinction."""
        return WindowKind.TERMINAL if self.is_terminal() else WindowKind.OTHER


@dataclass(frozen=True)
class WindowIdentity:
    window_class: str | None
    title: str | None


def classify_window(identity: WindowIdentity) -> WindowKind:
    for name in (identity.window_class, identity.title):
        if not name:
            continue
        lowered = name.strip().lower()
        if lowered in VSCODE_NAMES:
            return WindowKind.VSCODE
        if lowered in TERMINAL_NAMES:
            return WindowKind.TERMINAL
    return WindowKind.OTHER


def _identity(window_class: object, title: object) -> WindowIdentity | None:
    """Both fields are optional; an answer with neither is not an answer."""
    if not isinstance(window_class, str) and not isinstance(title, str):
        return None
    return WindowIdentity(
        window_class if isinstance(window_class, str) else None,
        title if isinstance(title, str) else None,
    )


_X11_ACTIVE_ID_RE = re.compile(r"window id # (0x[0-9a-fA-F]+)")
_X11_QUOTED_RE = re.compile(r'"([^"]*)"')


def _parse_active_window_id(output: str) -> str | None:
    match = _X11_ACTIVE_ID_RE.search(output)
    if match is None:
        return None
    window_id = match.group(1)
    return window_id if int(window_id, 16) else None


def _parse_wm_class(output: str) -> WindowIdentity | None:
    names = _X11_QUOTED_RE.findall(output)
    if not names:
        return None
    return _identity(names[-1], None)


@dataclass(frozen=True)
class _Probe:
    command: tuple[str, ...]
    parse: Callable[[str], WindowIdentity | None]


def _parse_hyprctl(output: str) -> WindowIdentity | None:
    answer = json.loads(output)
    if not isinstance(answer, dict):
        return None
    return _identity(answer.get("class"), answer.get("title"))


def _focused_sway_node(node: object) -> dict | None:
    if not isinstance(node, dict):
        return None
    if node.get("focused") is True:
        return node
    children = list(node.get("nodes") or []) + list(node.get("floating_nodes") or [])
    for child in children:
        focused = _focused_sway_node(child)
        if focused is not None:
            return focused
    return None


def _parse_swaymsg(output: str) -> WindowIdentity | None:
    focused = _focused_sway_node(json.loads(output))
    if focused is None:
        return None
    properties = focused.get("window_properties")
    if not isinstance(properties, dict):
        properties = {}
    return _identity(
        focused.get("app_id") or properties.get("class"), focused.get("name")
    )


_PROBES: tuple[_Probe, ...] = (
    _Probe(("hyprctl", "activewindow", "-j"), _parse_hyprctl),
    _Probe(("swaymsg", "-t", "get_tree"), _parse_swaymsg),
)


class CompositorWindowQuery(FocusedWindowQuery):
    """Asks `hyprctl`, then `swaymsg`, what the focused window is."""

    def kind(self) -> WindowKind:
        deadline = monotonic() + QUERY_TIMEOUT_SECONDS
        for probe in _PROBES:
            remaining = deadline - monotonic()
            if remaining <= 0:
                return WindowKind.OTHER
            identity = self._ask(probe, remaining)
            if identity is not None:
                return self._window_kind(identity)
        identity = self._x11_identity(deadline)
        if identity is None:
            return WindowKind.OTHER
        return self._window_kind(identity)

    @staticmethod
    def _window_kind(identity: WindowIdentity) -> WindowKind:
        kind = classify_window(identity)
        if kind is WindowKind.VSCODE and not vscode_terminal_chord_installed():
            return WindowKind.TERMINAL
        return kind

    def is_terminal(self) -> bool:
        return self.kind() is not WindowKind.OTHER

    def _x11_identity(self, deadline: float) -> WindowIdentity | None:
        remaining = deadline - monotonic()
        if remaining <= 0:
            return None
        active = self._ask_output(("xprop", "-root", "_NET_ACTIVE_WINDOW"), remaining)
        if active is None:
            return None
        window_id = _parse_active_window_id(active)
        if window_id is None:
            return None
        remaining = deadline - monotonic()
        if remaining <= 0:
            return None
        wm_class = self._ask_output(("xprop", "-id", window_id, "WM_CLASS"), remaining)
        if wm_class is None:
            return None
        return _parse_wm_class(wm_class)

    @staticmethod
    def _ask(probe: _Probe, timeout: float) -> WindowIdentity | None:
        output = CompositorWindowQuery._ask_output(probe.command, timeout)
        if output is None:
            return None
        try:
            return probe.parse(output)
        except (json.JSONDecodeError, AttributeError, KeyError, TypeError, ValueError):
            return None

    @staticmethod
    def _ask_output(command: tuple[str, ...], timeout: float) -> str | None:
        try:
            result = subprocess.run(
                list(command),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                text=True,
                timeout=timeout,
            )
        except (OSError, subprocess.TimeoutExpired):
            return None
        if result.returncode != 0:
            return None
        return result.stdout
