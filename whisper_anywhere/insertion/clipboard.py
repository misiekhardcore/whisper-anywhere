import atexit
import select
import subprocess
import sys
from abc import ABC, abstractmethod
from dataclasses import dataclass
from pathlib import Path

WL_CLIPBOARD_INSTALL = "install it: sudo apt install wl-clipboard"
XCLIP_INSTALL = "install it: sudo apt install xclip"
_READ_TIMEOUT_SECONDS = 2
_OWNER_SCRIPT: Path = Path(__file__).with_name("clipboard_owner.py")
_OWNER_READY_TIMEOUT_SECONDS = 3.0
_owner: subprocess.Popen[bytes] | None = None


def _write_via_gtk(text: str) -> bool:
    """Own the CLIPBOARD through GTK so a probe for ``image/png`` is refused
    instead of answered with our text. False when GTK is unavailable, leaving
    the caller to fall back to xclip.
    """
    global _owner
    _stop_owner()
    try:
        proc = subprocess.Popen(
            [sys.executable, str(_OWNER_SCRIPT)],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
    except OSError:
        return False
    try:
        if proc.stdin is None or proc.stdout is None:
            raise OSError
        proc.stdin.write(text.encode("utf-8"))
        proc.stdin.close()
        ready, _, _ = select.select([proc.stdout], [], [], _OWNER_READY_TIMEOUT_SECONDS)
        line = proc.stdout.readline() if ready else b""
        proc.stdout.close()
    except OSError:
        line = b""
    if line.strip() != b"READY":
        _terminate(proc)
        return False
    _owner = proc
    return True


def _stop_owner() -> None:
    global _owner
    proc, _owner = _owner, None
    if proc is not None:
        _terminate(proc)


def _terminate(proc: subprocess.Popen[bytes]) -> None:
    try:
        proc.terminate()
        proc.wait(timeout=1)
    except (OSError, subprocess.TimeoutExpired):
        try:
            proc.kill()
            proc.wait()
        except OSError:
            pass


atexit.register(_stop_owner)


class ClipboardError(Exception):
    """The clipboard tool is missing or refused the write."""


@dataclass(frozen=True)
class ClipboardContent:
    """What the clipboard currently holds; ``text`` is None for non-text payloads."""

    text: str | None


class Clipboard(ABC):
    @abstractmethod
    def read(self) -> ClipboardContent:
        """The current clipboard content; non-text and failures read as no text."""

    @abstractmethod
    def write(self, text: str) -> None:
        """Replace the clipboard with ``text``; raises ``ClipboardError``."""


class WaylandClipboard(Clipboard):
    """`wl-copy` / `wl-paste` from wl-clipboard, the Wayland backend."""

    def read(self) -> ClipboardContent:
        types: str | None = _read_detached(["wl-paste", "--list-types"])
        if types is None or "text/" not in types:
            return ClipboardContent(None)
        return ClipboardContent(_read_detached(["wl-paste", "--no-newline"]))

    def write(self, text: str) -> None:
        try:
            result = subprocess.run(
                ["wl-copy"],
                input=text,
                text=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        except FileNotFoundError as exc:
            raise ClipboardError(f"wl-copy not found — {WL_CLIPBOARD_INSTALL}") from exc
        if result.returncode != 0:
            raise ClipboardError(f"wl-copy failed (exit {result.returncode})")


class X11Clipboard(Clipboard):
    """`xclip` on the CLIPBOARD selection, the X11 backend."""

    _SELECTION: list[str] = ["xclip", "-selection", "clipboard"]

    def read(self) -> ClipboardContent:
        targets: str | None = _read_detached(self._SELECTION + ["-t", "TARGETS", "-o"])
        if targets is None or not _offers_text(targets):
            return ClipboardContent(None)
        return ClipboardContent(_read_detached(self._SELECTION + ["-o"]))

    def write(self, text: str) -> None:
        if _write_via_gtk(text):
            return
        try:
            result = subprocess.run(
                self._SELECTION + ["-i"],
                input=text,
                text=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        except FileNotFoundError as exc:
            raise ClipboardError(f"xclip not found — {XCLIP_INSTALL}") from exc
        if result.returncode != 0:
            raise ClipboardError(f"xclip failed (exit {result.returncode})")


_TEXT_TARGETS: frozenset[str] = frozenset({"UTF8_STRING", "STRING", "TEXT"})


def _offers_text(targets: str) -> bool:
    """True when the advertised selection targets include a text flavour."""
    names: set[str] = {name.strip() for name in targets.splitlines() if name.strip()}
    return any(name in _TEXT_TARGETS or name.startswith("text/") for name in names)


def _read_detached(command: list[str]) -> str | None:
    """Query the clipboard detached from our streams: a forked selection
    owner could otherwise hold an inherited pipe open forever.
    """
    try:
        result = subprocess.run(
            command,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            timeout=_READ_TIMEOUT_SECONDS,
        )
    except (FileNotFoundError, subprocess.TimeoutExpired):
        return None
    if result.returncode != 0:
        return None
    return result.stdout
