import subprocess
import time
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from whisper_anywhere.insertion import (
    ChordError,
    ClipboardError,
    ClipboardInserter,
    WaylandClipboard,
    WtypeChord,
    X11Clipboard,
    YdotoolChord,
    select_insertion,
)
from whisper_anywhere.insertion.clipboard import Clipboard, ClipboardContent
from whisper_anywhere.insertion.focused_window import WindowKind

CHORD_COMMAND: list[str] = ["ydotool", "key", "29:1", "47:1", "47:0", "29:0"]
WTYPE_CHORD_COMMAND: list[str] = ["wtype", "-M", "ctrl", "-k", "v", "-m", "ctrl"]
TERMINAL_CHORD_COMMAND: list[str] = [
    "ydotool",
    "key",
    "29:1",
    "42:1",
    "47:1",
    "47:0",
    "42:0",
    "29:0",
]
WTYPE_TERMINAL_CHORD_COMMAND: list[str] = [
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
LEGACY_CHORD_COMMAND: list[str] = ["ydotool", "key", "ctrl+v"]
LEGACY_TERMINAL_CHORD_COMMAND: list[str] = ["ydotool", "key", "ctrl+shift+v"]
VSCODE_CHORD_COMMAND: list[str] = [
    "ydotool",
    "key",
    "29:1",
    "56:1",
    "47:1",
    "47:0",
    "56:0",
    "29:0",
]
WTYPE_VSCODE_CHORD_COMMAND: list[str] = [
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
LEGACY_VSCODE_CHORD_COMMAND: list[str] = ["ydotool", "key", "ctrl+alt+v"]


def _which(*available: str):
    return lambda command: f"/usr/bin/{command}" if command in available else None


class _FakeClipboard(Clipboard):
    """Stateful clipboard: one text payload, recorded calls, scripted write failure."""

    def __init__(
        self,
        initial: str | None = "",
        fail_on_write: int | None = None,
        events: list[str] | None = None,
    ) -> None:
        self.text: str | None = initial
        self.writes: list[str] = []
        self.events: list[str] = events if events is not None else []
        self._fail_on_write = fail_on_write

    def read(self) -> ClipboardContent:
        self.events.append("read")
        return ClipboardContent(self.text)

    def write(self, text: str) -> None:
        self.writes.append(text)
        self.events.append(f"write:{text}")
        if self._fail_on_write == len(self.writes):
            raise ClipboardError("wl-copy failed (exit 1)")
        self.text = text

    def replace_externally(self, text: str | None) -> None:
        self.text = text


class _FakeChord:
    TOOL = "ydotool"

    def __init__(
        self,
        fail: bool = False,
        on_send=None,
        events: list[str] | None = None,
    ) -> None:
        self.sent: int = 0
        self.events: list[str] = events if events is not None else []
        self._fail = fail
        self._on_send = on_send
        self.terminals: list[bool] = []
        self.vscodes: list[bool] = []

    def send(self, terminal: bool = False, vscode: bool = False) -> None:
        self.terminals.append(terminal)
        self.vscodes.append(vscode)
        if self._fail:
            raise ChordError("ydotool key failed (exit 1)")
        self.sent += 1
        self.events.append("chord")
        if self._on_send is not None:
            self._on_send()


class _FakeFocusedWindow:
    def __init__(self, terminal: bool, kind: WindowKind | None = None) -> None:
        self._kind = (
            kind
            if kind is not None
            else (WindowKind.TERMINAL if terminal else WindowKind.OTHER)
        )
        self.queries: int = 0

    def is_terminal(self) -> bool:
        self.queries += 1
        return self._kind is not WindowKind.OTHER

    def kind(self) -> WindowKind:
        self.queries += 1
        return self._kind


class _FakePause:
    def __init__(self, events: list[str]) -> None:
        self.delays: list[float] = []
        self._events = events

    def __call__(self, seconds: float) -> None:
        self.delays.append(seconds)
        self._events.append("pause")


class TestClipboardInserter:
    def test_empty_text_inserts_nothing(self) -> None:
        events: list[str] = []
        clipboard: _FakeClipboard = _FakeClipboard(events=events)
        chord: _FakeChord = _FakeChord(events=events)

        delivered = ClipboardInserter(
            clipboard, chord, _FakeFocusedWindow(False), _FakePause(events)
        ).insert_text("")

        assert delivered is False
        assert clipboard.events == []
        assert chord.sent == 0

    def test_restores_the_previous_clipboard_text(self) -> None:
        events: list[str] = []
        clipboard: _FakeClipboard = _FakeClipboard("copied earlier", events=events)
        chord: _FakeChord = _FakeChord(events=events)

        delivered = ClipboardInserter(
            clipboard, chord, _FakeFocusedWindow(False), _FakePause(events)
        ).insert_text("hello")

        assert delivered is True
        assert clipboard.writes == ["hello", "copied earlier"]

    def test_restore_waits_for_the_settle_delay(self) -> None:
        events: list[str] = []
        clipboard: _FakeClipboard = _FakeClipboard("copied earlier", events=events)
        chord: _FakeChord = _FakeChord(events=events)
        pause: _FakePause = _FakePause(events)

        delivered = ClipboardInserter(
            clipboard, chord, _FakeFocusedWindow(False), pause
        ).insert_text("hello")

        assert delivered is True
        assert events == [
            "read",
            "write:hello",
            "chord",
            "pause",
            "read",
            "write:copied earlier",
        ]
        assert pause.delays == [1.0]

    def test_changed_clipboard_is_not_overwritten(self) -> None:
        events: list[str] = []
        clipboard: _FakeClipboard = _FakeClipboard("copied earlier", events=events)
        chord: _FakeChord = _FakeChord(
            events=events,
            on_send=lambda: clipboard.replace_externally("something else"),
        )

        delivered = ClipboardInserter(
            clipboard, chord, _FakeFocusedWindow(False), _FakePause(events)
        ).insert_text("hello")

        assert delivered is True
        assert clipboard.writes == ["hello"]
        assert clipboard.text == "something else"

    def test_non_text_clipboard_is_overwritten_without_restore(self) -> None:
        events: list[str] = []
        clipboard: _FakeClipboard = _FakeClipboard(None, events=events)
        chord: _FakeChord = _FakeChord(events=events)

        delivered = ClipboardInserter(
            clipboard, chord, _FakeFocusedWindow(False), _FakePause(events)
        ).insert_text("hello")

        assert delivered is True
        assert clipboard.writes == ["hello"]
        assert clipboard.text == "hello"

    def test_failed_write_sends_no_chord_and_reports(
        self, capsys: pytest.CaptureFixture[str]
    ) -> None:
        events: list[str] = []
        clipboard: _FakeClipboard = _FakeClipboard(
            "copied earlier", fail_on_write=1, events=events
        )
        chord: _FakeChord = _FakeChord(events=events)

        delivered = ClipboardInserter(
            clipboard, chord, _FakeFocusedWindow(False), _FakePause(events)
        ).insert_text("hello")

        assert delivered is False
        assert chord.sent == 0
        assert clipboard.text == "copied earlier"
        err: str = capsys.readouterr().err
        assert "Clipboard insertion failed" in err
        assert "wl-copy failed" in err

    def test_failed_chord_reports_transcript_left_on_clipboard(
        self, capsys: pytest.CaptureFixture[str]
    ) -> None:
        events: list[str] = []
        clipboard: _FakeClipboard = _FakeClipboard("copied earlier", events=events)
        chord: _FakeChord = _FakeChord(fail=True, events=events)

        delivered = ClipboardInserter(
            clipboard, chord, _FakeFocusedWindow(False), _FakePause(events)
        ).insert_text("hello")

        assert delivered is False
        assert clipboard.writes == ["hello"]
        assert clipboard.text == "hello"
        err: str = capsys.readouterr().err
        assert "Paste chord failed" in err
        assert "transcript left on the clipboard" in err

    def test_terminal_window_gets_the_terminal_chord(self) -> None:
        events: list[str] = []
        clipboard: _FakeClipboard = _FakeClipboard("copied earlier", events=events)
        chord: _FakeChord = _FakeChord(events=events)
        focused_window: _FakeFocusedWindow = _FakeFocusedWindow(True)

        delivered = ClipboardInserter(
            clipboard, chord, focused_window, _FakePause(events)
        ).insert_text("hello")

        assert delivered is True
        assert chord.terminals == [True]
        assert focused_window.queries == 1

    def test_vscode_window_gets_the_vscode_chord(self) -> None:
        events: list[str] = []
        clipboard: _FakeClipboard = _FakeClipboard("copied earlier", events=events)
        chord: _FakeChord = _FakeChord(events=events)
        focused_window: _FakeFocusedWindow = _FakeFocusedWindow(
            True, kind=WindowKind.VSCODE
        )

        delivered = ClipboardInserter(
            clipboard, chord, focused_window, _FakePause(events)
        ).insert_text("hello")

        assert delivered is True
        assert chord.terminals == [True]
        assert chord.vscodes == [True]
        assert focused_window.queries == 1

    def test_non_terminal_window_gets_the_ordinary_chord(self) -> None:
        events: list[str] = []
        clipboard: _FakeClipboard = _FakeClipboard("copied earlier", events=events)
        chord: _FakeChord = _FakeChord(events=events)

        delivered = ClipboardInserter(
            clipboard, chord, _FakeFocusedWindow(False), _FakePause(events)
        ).insert_text("hello")

        assert delivered is True
        assert chord.terminals == [False]

    def test_failed_restore_reports_and_keeps_the_transcript(
        self, capsys: pytest.CaptureFixture[str]
    ) -> None:
        events: list[str] = []
        clipboard: _FakeClipboard = _FakeClipboard(
            "copied earlier", fail_on_write=2, events=events
        )
        chord: _FakeChord = _FakeChord(events=events)

        delivered = ClipboardInserter(
            clipboard, chord, _FakeFocusedWindow(False), _FakePause(events)
        ).insert_text("hello")

        assert delivered is True
        assert chord.sent == 1
        assert "Clipboard restore failed" in capsys.readouterr().err


class TestWaylandClipboard:
    def test_write_pipes_text_to_wl_copy(self) -> None:
        with patch("subprocess.run") as run:
            run.return_value = MagicMock(returncode=0)
            WaylandClipboard().write("hello")

        call = run.call_args
        assert call.args[0] == ["wl-copy"]
        assert call.kwargs["input"] == "hello"

    def test_write_does_not_inherit_standard_streams(self) -> None:
        with patch("subprocess.run") as run:
            run.return_value = MagicMock(returncode=0)
            WaylandClipboard().write("hello")

        kwargs = run.call_args.kwargs
        assert kwargs["stdout"] is subprocess.DEVNULL
        assert kwargs["stderr"] is subprocess.DEVNULL

    def test_forked_selection_owner_cannot_hang_the_write(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        fake_wl_copy: Path = tmp_path / "wl-copy"
        fake_wl_copy.write_text(
            "#!/usr/bin/env bash\ncat >/dev/null\nsleep 3 &\nexit 0\n"
        )
        fake_wl_copy.chmod(0o755)
        monkeypatch.setenv("PATH", f"{tmp_path}:/usr/bin:/bin")

        started: float = time.monotonic()
        WaylandClipboard().write("hello")
        elapsed: float = time.monotonic() - started

        assert elapsed < 1.5, "insertion waited for the forked selection owner"

    def test_write_missing_tool_names_package(
        self, capsys: pytest.CaptureFixture[str]
    ) -> None:
        with patch("subprocess.run", side_effect=FileNotFoundError):
            with pytest.raises(ClipboardError) as exc:
                WaylandClipboard().write("hello")

        assert "sudo apt install wl-clipboard" in str(exc.value)

    def test_write_failure_raises(self) -> None:
        with patch("subprocess.run") as run:
            run.return_value = MagicMock(returncode=1)
            with pytest.raises(ClipboardError):
                WaylandClipboard().write("hello")

    def test_read_returns_text(self) -> None:
        with patch("subprocess.run") as run:
            run.side_effect = [
                MagicMock(returncode=0, stdout="text/plain\ntext/html\n"),
                MagicMock(returncode=0, stdout="hello"),
            ]
            content = WaylandClipboard().read()

        assert content.text == "hello"
        assert run.call_args_list[1].args[0] == ["wl-paste", "--no-newline"]

    def test_read_non_text_is_not_text(self) -> None:
        with patch("subprocess.run") as run:
            run.return_value = MagicMock(returncode=0, stdout="image/png\n")
            content = WaylandClipboard().read()

        assert content.text is None
        assert run.call_count == 1

    def test_read_failure_is_not_text(self) -> None:
        with patch("subprocess.run", side_effect=FileNotFoundError):
            content = WaylandClipboard().read()

        assert content.text is None

    def test_read_does_not_inherit_standard_streams(self) -> None:
        with patch("subprocess.run") as run:
            run.return_value = MagicMock(returncode=0, stdout="")
            WaylandClipboard().read()

        for call in run.call_args_list:
            assert call.kwargs["stdin"] is subprocess.DEVNULL
            assert call.kwargs["stderr"] is subprocess.DEVNULL


GTK_WRITE_PATCH = "whisper_anywhere.insertion.clipboard._write_via_gtk"


class TestX11Clipboard:
    def test_write_prefers_the_gtk_owner(self) -> None:
        with (
            patch(GTK_WRITE_PATCH, return_value=True) as via_gtk,
            patch("subprocess.run") as run,
        ):
            X11Clipboard().write("hello")

        via_gtk.assert_called_once_with("hello")
        run.assert_not_called()

    def test_write_pipes_text_to_xclip(self) -> None:
        with (
            patch(GTK_WRITE_PATCH, return_value=False),
            patch("subprocess.run") as run,
        ):
            run.return_value = MagicMock(returncode=0)
            X11Clipboard().write("hello")

        call = run.call_args
        assert call.args[0] == ["xclip", "-selection", "clipboard", "-i"]
        assert call.kwargs["input"] == "hello"

    def test_write_does_not_inherit_standard_streams(self) -> None:
        with (
            patch(GTK_WRITE_PATCH, return_value=False),
            patch("subprocess.run") as run,
        ):
            run.return_value = MagicMock(returncode=0)
            X11Clipboard().write("hello")

        kwargs = run.call_args.kwargs
        assert kwargs["stdout"] is subprocess.DEVNULL
        assert kwargs["stderr"] is subprocess.DEVNULL

    def test_read_returns_text(self) -> None:
        with patch("subprocess.run") as run:
            run.side_effect = [
                MagicMock(returncode=0, stdout="TARGETS\nUTF8_STRING\n"),
                MagicMock(returncode=0, stdout="hello"),
            ]
            content = X11Clipboard().read()

        assert content.text == "hello"
        assert run.call_args_list[0].args[0] == [
            "xclip",
            "-selection",
            "clipboard",
            "-t",
            "TARGETS",
            "-o",
        ]
        assert run.call_args_list[1].args[0] == [
            "xclip",
            "-selection",
            "clipboard",
            "-o",
        ]

    def test_read_non_text_is_not_text(self) -> None:
        with patch("subprocess.run") as run:
            run.return_value = MagicMock(returncode=0, stdout="TARGETS\nimage/png\n")
            content = X11Clipboard().read()

        assert content.text is None
        assert run.call_count == 1

    def test_read_empty_clipboard_is_not_text(self) -> None:
        with patch("subprocess.run") as run:
            run.return_value = MagicMock(returncode=1, stdout="")
            content = X11Clipboard().read()

        assert content.text is None

    def test_read_failure_is_not_text(self) -> None:
        with patch("subprocess.run", side_effect=FileNotFoundError):
            content = X11Clipboard().read()

        assert content.text is None

    def test_read_does_not_inherit_standard_streams(self) -> None:
        with patch("subprocess.run") as run:
            run.return_value = MagicMock(returncode=0, stdout="")
            X11Clipboard().read()

        for call in run.call_args_list:
            assert call.kwargs["stdin"] is subprocess.DEVNULL
            assert call.kwargs["stderr"] is subprocess.DEVNULL

    def test_write_missing_tool_names_package(self) -> None:
        with (
            patch(GTK_WRITE_PATCH, return_value=False),
            patch("subprocess.run", side_effect=FileNotFoundError),
        ):
            with pytest.raises(ClipboardError) as exc:
                X11Clipboard().write("hello")

        assert "sudo apt install xclip" in str(exc.value)

    def test_write_failure_raises(self) -> None:
        with (
            patch(GTK_WRITE_PATCH, return_value=False),
            patch("subprocess.run") as run,
        ):
            run.return_value = MagicMock(returncode=1)
            with pytest.raises(ClipboardError):
                X11Clipboard().write("hello")


class TestChords:
    def test_ydotool_sends_one_ctrl_v(self) -> None:
        with patch("subprocess.run") as run:
            run.return_value = MagicMock(returncode=0)
            YdotoolChord().send()

        call = run.call_args
        assert call.args[0] == CHORD_COMMAND
        assert call.kwargs["stdout"] is subprocess.DEVNULL
        assert call.kwargs["stderr"] is subprocess.DEVNULL

    def test_wtype_sends_one_ctrl_v(self) -> None:
        with patch("subprocess.run") as run:
            run.return_value = MagicMock(returncode=0)
            WtypeChord().send()

        assert run.call_args.args[0] == WTYPE_CHORD_COMMAND

    def test_ydotool_sends_ctrl_shift_v_for_a_terminal(self) -> None:
        with patch("subprocess.run") as run:
            run.return_value = MagicMock(returncode=0)
            YdotoolChord().send(terminal=True)

        assert run.call_args.args[0] == TERMINAL_CHORD_COMMAND

    def test_legacy_ydotool_sends_one_ctrl_v(self) -> None:
        with patch("subprocess.run") as run:
            run.side_effect = [MagicMock(returncode=1), MagicMock(returncode=0)]
            YdotoolChord().send()

        assert run.call_args.args[0] == LEGACY_CHORD_COMMAND

    def test_legacy_ydotool_sends_ctrl_shift_v_for_a_terminal(self) -> None:
        with patch("subprocess.run") as run:
            run.side_effect = [MagicMock(returncode=1), MagicMock(returncode=0)]
            YdotoolChord().send(terminal=True)

        assert run.call_args.args[0] == LEGACY_TERMINAL_CHORD_COMMAND

    def test_ydotool_sends_ctrl_alt_v_for_vscode(self) -> None:
        with patch("subprocess.run") as run:
            run.return_value = MagicMock(returncode=0)
            YdotoolChord().send(vscode=True)

        assert run.call_args.args[0] == VSCODE_CHORD_COMMAND

    def test_legacy_ydotool_sends_ctrl_alt_v_for_vscode(self) -> None:
        with patch("subprocess.run") as run:
            run.side_effect = [MagicMock(returncode=1), MagicMock(returncode=0)]
            YdotoolChord().send(vscode=True)

        assert run.call_args.args[0] == LEGACY_VSCODE_CHORD_COMMAND

    def test_wtype_sends_ctrl_alt_v_for_vscode(self) -> None:
        with patch("subprocess.run") as run:
            run.return_value = MagicMock(returncode=0)
            WtypeChord().send(vscode=True)

        assert run.call_args.args[0] == WTYPE_VSCODE_CHORD_COMMAND

    def test_wtype_sends_ctrl_shift_v_for_a_terminal(self) -> None:
        with patch("subprocess.run") as run:
            run.return_value = MagicMock(returncode=0)
            WtypeChord().send(terminal=True)

        assert run.call_args.args[0] == WTYPE_TERMINAL_CHORD_COMMAND

    def test_ydotool_missing_names_package(self) -> None:
        with patch("subprocess.run", side_effect=FileNotFoundError):
            with pytest.raises(ChordError) as exc:
                YdotoolChord().send()

        assert "sudo apt install ydotool" in str(exc.value)

    def test_ydotool_failure_points_at_service(self) -> None:
        with patch("subprocess.run") as run:
            run.side_effect = [MagicMock(returncode=0), MagicMock(returncode=1)]
            with pytest.raises(ChordError) as exc:
                YdotoolChord().send()

        assert "ydotool.service" in str(exc.value)

    def test_legacy_ydotool_failure_points_at_uinput(self) -> None:
        with patch("subprocess.run") as run:
            run.side_effect = [MagicMock(returncode=1), MagicMock(returncode=1)]
            with pytest.raises(ChordError) as exc:
                YdotoolChord().send()

        assert "/dev/uinput" in str(exc.value)

    def test_wtype_failure_raises(self) -> None:
        with patch("subprocess.run") as run:
            run.return_value = MagicMock(returncode=1)
            with pytest.raises(ChordError):
                WtypeChord().send()


class TestSelectInsertion:
    def test_wayland_with_all_tools_prefers_clipboard(self) -> None:
        selection = select_insertion(
            which=_which("wl-copy", "wl-paste", "ydotool"),
            session_type="wayland",
        )

        assert isinstance(selection.inserter, ClipboardInserter)
        assert selection.warning is None
        assert "clipboard paste" in selection.description

    def test_missing_wl_clipboard_inserts_nothing_and_names_the_package(self) -> None:
        selection = select_insertion(which=_which("ydotool"), session_type="wayland")

        assert selection.inserter is None
        assert "sudo apt install wl-clipboard" in selection.description

    def test_clipboard_chord_uses_wtype_when_ydotool_absent(self) -> None:
        selection = select_insertion(
            which=_which("wl-copy", "wl-paste", "wtype"),
            session_type="wayland",
        )

        assert isinstance(selection.inserter, ClipboardInserter)
        with patch("subprocess.run") as run:
            run.side_effect = [
                MagicMock(returncode=0, stdout="TARGETS\nimage/png\n"),
                MagicMock(returncode=0),
                MagicMock(returncode=0, stdout='{"class": "firefox", "title": ""}'),
                MagicMock(returncode=0),
            ]
            selection.inserter.insert_text("hello")

        commands: list[list[str]] = [call.args[0] for call in run.call_args_list]
        assert commands[-1] == WTYPE_CHORD_COMMAND

    def test_clipboard_chord_pastes_into_a_terminal_with_ctrl_shift_v(self) -> None:
        with patch.object(YdotoolChord, "_has_version_flag", return_value=True):
            selection = select_insertion(
                which=_which("wl-copy", "wl-paste", "ydotool"),
                session_type="wayland",
            )

        assert isinstance(selection.inserter, ClipboardInserter)
        with patch("subprocess.run") as run:
            run.side_effect = [
                MagicMock(returncode=0, stdout="TARGETS\nimage/png\n"),
                MagicMock(returncode=0),
                MagicMock(
                    returncode=0, stdout='{"class": "kitty", "title": "~/Projects"}'
                ),
                MagicMock(returncode=0),
            ]
            selection.inserter.insert_text("hello")

        commands: list[list[str]] = [call.args[0] for call in run.call_args_list]
        assert commands[-1] == TERMINAL_CHORD_COMMAND

    def test_no_chord_injector_reports_ydotool(self) -> None:
        selection = select_insertion(
            which=_which("wl-copy", "wl-paste"), session_type="wayland"
        )

        assert selection.inserter is None
        assert "sudo apt install ydotool" in selection.description

    def test_x11_session_with_xclip_prefers_clipboard(self) -> None:
        selection = select_insertion(
            which=_which("xclip", "wl-copy", "wl-paste", "ydotool"),
            session_type="x11",
        )

        assert isinstance(selection.inserter, ClipboardInserter)
        assert selection.warning is None
        assert "xclip" in selection.description

    def test_unknown_session_without_clipboard_tools_names_the_wayland_package(
        self,
    ) -> None:
        selection = select_insertion(which=_which("ydotool"), session_type="")

        assert selection.inserter is None
        assert "sudo apt install wl-clipboard" in selection.description

    def test_wayland_session_ignores_an_installed_xclip(self) -> None:
        selection = select_insertion(
            which=_which("xclip", "wl-copy", "wl-paste", "ydotool"),
            session_type="wayland",
        )

        assert isinstance(selection.inserter, ClipboardInserter)
        assert "wl-clipboard" in selection.description

    def test_missing_xclip_on_x11_inserts_nothing_and_names_the_package(self) -> None:
        selection = select_insertion(
            which=_which("wl-copy", "wl-paste", "ydotool"), session_type="x11"
        )

        assert selection.inserter is None
        assert "sudo apt install xclip" in selection.description

    def test_unknown_session_falls_back_to_the_wayland_backend(self) -> None:
        selection = select_insertion(
            which=_which("xclip", "wl-copy", "wl-paste", "ydotool"),
            session_type="tty",
        )

        assert isinstance(selection.inserter, ClipboardInserter)
        assert "wl-clipboard" in selection.description

    def test_x11_restores_the_previous_clipboard_text(self) -> None:
        with patch.object(YdotoolChord, "_has_version_flag", return_value=True):
            selection = select_insertion(
                which=_which("xclip", "ydotool"), session_type="x11"
            )

        assert isinstance(selection.inserter, ClipboardInserter)
        with patch(GTK_WRITE_PATCH, return_value=False), patch("subprocess.run") as run:
            run.side_effect = [
                MagicMock(returncode=0, stdout="TARGETS\nUTF8_STRING\n"),
                MagicMock(returncode=0, stdout="previous"),
                MagicMock(returncode=0),
                MagicMock(returncode=0, stdout='{"class": "firefox", "title": ""}'),
                MagicMock(returncode=0),
                MagicMock(returncode=0, stdout="TARGETS\nUTF8_STRING\n"),
                MagicMock(returncode=0, stdout="hello"),
                MagicMock(returncode=0),
            ]
            selection.inserter.insert_text("hello")

        commands: list[list[str]] = [call.args[0] for call in run.call_args_list]
        writes: list[list[str]] = [
            call.args[0]
            for call in run.call_args_list
            if call.args[0] == ["xclip", "-selection", "clipboard", "-i"]
        ]
        chords: list[list[str]] = [
            call.args[0] for call in run.call_args_list if call.args[0][0] == "ydotool"
        ]
        assert len(writes) == 2
        assert commands.count(["xclip", "-selection", "clipboard", "-i"]) == 2
        assert run.call_args_list[2].kwargs["input"] == "hello"
        assert run.call_args_list[7].kwargs["input"] == "previous"
        assert chords == [["ydotool", "key", "29:1", "47:1", "47:0", "29:0"]]

    def test_x11_changed_clipboard_is_not_restored(self) -> None:
        selection = select_insertion(
            which=_which("xclip", "ydotool"), session_type="x11"
        )

        assert isinstance(selection.inserter, ClipboardInserter)
        with patch(GTK_WRITE_PATCH, return_value=False), patch("subprocess.run") as run:
            run.side_effect = [
                MagicMock(returncode=0, stdout="TARGETS\nUTF8_STRING\n"),
                MagicMock(returncode=0, stdout="previous"),
                MagicMock(returncode=0),
                MagicMock(returncode=0, stdout='{"class": "firefox", "title": ""}'),
                MagicMock(returncode=0),
                MagicMock(returncode=0, stdout="TARGETS\nUTF8_STRING\n"),
                MagicMock(returncode=0, stdout="something else"),
            ]
            selection.inserter.insert_text("hello")

        writes: list[list[str]] = [
            call.args[0]
            for call in run.call_args_list
            if call.args[0] == ["xclip", "-selection", "clipboard", "-i"]
        ]
        assert len(writes) == 1

    def test_x11_non_text_clipboard_is_overwritten_without_restore(self) -> None:
        selection = select_insertion(
            which=_which("xclip", "ydotool"), session_type="x11"
        )

        assert isinstance(selection.inserter, ClipboardInserter)
        with patch(GTK_WRITE_PATCH, return_value=False), patch("subprocess.run") as run:
            run.side_effect = [
                MagicMock(returncode=0, stdout="TARGETS\nimage/png\n"),
                MagicMock(returncode=0),
                MagicMock(returncode=0, stdout='{"class": "firefox", "title": ""}'),
                MagicMock(returncode=0),
            ]
            selection.inserter.insert_text("hello")

        writes: list[str] = [
            call.kwargs["input"]
            for call in run.call_args_list
            if call.args[0] == ["xclip", "-selection", "clipboard", "-i"]
        ]
        assert writes == ["hello"]
