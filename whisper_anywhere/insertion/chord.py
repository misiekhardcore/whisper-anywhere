import subprocess
from abc import ABC, abstractmethod

CTRL_KEYCODE = 29
SHIFT_KEYCODE = 42
ALT_KEYCODE = 56
V_KEYCODE = 47


class ChordError(Exception):
    """The chord injector is missing or refused the chord."""


class PasteChord(ABC):
    """Sends the paste chord: Ctrl+V, Ctrl+Shift+V in a terminal, or Ctrl+Alt+V in VS Code."""

    TOOL: str

    @abstractmethod
    def send(self, terminal: bool = False, vscode: bool = False) -> None:
        """Send the chord; raises ``ChordError``."""

    def _run(self, command: list[str]) -> None:
        try:
            result = subprocess.run(
                command,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        except FileNotFoundError as exc:
            raise ChordError(
                f"{self.TOOL} not found — install it: sudo apt install {self.TOOL}"
            ) from exc
        if result.returncode != 0:
            raise ChordError(self._failure_message(result.returncode))

    def _failure_message(self, returncode: int) -> str:
        return f"{self.TOOL} failed (exit {returncode})"


class YdotoolChord(PasteChord):
    TOOL = "ydotool"

    def __init__(self) -> None:
        self._legacy = not self._has_version_flag()

    @staticmethod
    def _has_version_flag() -> bool:
        """True for ydotool 1.x, which accepts --version and code:state keys."""
        try:
            result = subprocess.run(
                ["ydotool", "--version"],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        except OSError:
            return False
        return result.returncode == 0

    def send(self, terminal: bool = False, vscode: bool = False) -> None:
        if self._legacy:
            # ydotool 0.1.x (the apt package) uses key names, not code:state.
            if vscode:
                keys = "ctrl+alt+v"
            elif terminal:
                keys = "ctrl+shift+v"
            else:
                keys = "ctrl+v"
            self._run(["ydotool", "key", keys])
            return
        if vscode:
            sequence = [CTRL_KEYCODE, ALT_KEYCODE, V_KEYCODE]
        elif terminal:
            sequence = [CTRL_KEYCODE, SHIFT_KEYCODE, V_KEYCODE]
        else:
            sequence = [CTRL_KEYCODE, V_KEYCODE]
        pressed = [f"{key}:1" for key in sequence]
        released = [f"{key}:0" for key in reversed(sequence)]
        self._run(["ydotool", "key", *pressed, *released])

    def _failure_message(self, returncode: int) -> str:
        if self._legacy:
            return (
                f"ydotool key failed (exit {returncode}) — "
                "is /dev/uinput writable? (add your user to the 'input' group)"
            )
        return (
            f"ydotool key failed (exit {returncode}) — "
            "is ydotool.service running? (systemctl --user status ydotool)"
        )


class WtypeChord(PasteChord):
    TOOL = "wtype"

    def send(self, terminal: bool = False, vscode: bool = False) -> None:
        if vscode:
            command = [
                "wtype",
                "-M",
                "ctrl",
                "-M",
                "alt",
                "-k",
                "v",
                "-m",
                "alt",
                "-m",
                "ctrl",
            ]
        elif terminal:
            command = [
                "wtype",
                "-M",
                "ctrl",
                "-M",
                "shift",
                "-k",
                "v",
                "-m",
                "shift",
                "-m",
                "ctrl",
            ]
        else:
            command = ["wtype", "-M", "ctrl", "-k", "v", "-m", "ctrl"]
        self._run(command)
