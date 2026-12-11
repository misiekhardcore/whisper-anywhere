import json
import subprocess
import time
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from whisper_anywhere.insertion.focused_window import (
    QUERY_TIMEOUT_SECONDS,
    CompositorWindowQuery,
    WindowKind,
    vscode_terminal_chord_installed,
)

HYPRCTL_COMMAND: list[str] = ["hyprctl", "activewindow", "-j"]
SWAYMSG_COMMAND: list[str] = ["swaymsg", "-t", "get_tree"]
XPROP_ACTIVE_COMMAND: list[str] = ["xprop", "-root", "_NET_ACTIVE_WINDOW"]
XPROP_TERMINAL_CLASS: str = (
    'WM_CLASS(STRING) = "gnome-terminal-server", "Gnome-terminal"\n'
)
XPROP_CHROME_CLASS: str = 'WM_CLASS(STRING) = "google-chrome", "Google-chrome"\n'


def _hyprctl_answer(window_class: str, title: str = "") -> str:
    return json.dumps({"class": window_class, "title": title})


def _sway_answer(focused_class: str, focused_title: str = "shell") -> str:
    return json.dumps(
        {
            "name": "root",
            "focused": False,
            "nodes": [
                {
                    "name": "workspace",
                    "focused": False,
                    "nodes": [
                        {
                            "name": focused_title,
                            "app_id": focused_class,
                            "focused": True,
                            "nodes": [],
                        }
                    ],
                },
            ],
        }
    )


class TestCompositorWindowQuery:
    def test_a_terminal_class_in_the_focused_window_is_a_terminal(self) -> None:
        with patch("subprocess.run") as run:
            run.return_value = MagicMock(returncode=0, stdout=_hyprctl_answer("kitty"))

            assert CompositorWindowQuery().is_terminal() is True

        assert run.call_args.args[0] == HYPRCTL_COMMAND

    def test_a_non_terminal_window_is_not_a_terminal(self) -> None:
        with patch("subprocess.run") as run:
            run.return_value = MagicMock(
                returncode=0, stdout=_hyprctl_answer("firefox", "Mozilla Firefox")
            )

            assert CompositorWindowQuery().is_terminal() is False

        assert [call.args[0] for call in run.call_args_list] == [HYPRCTL_COMMAND]

    def test_swaymsg_answers_when_hyprctl_is_missing(self) -> None:
        with patch("subprocess.run") as run:
            run.side_effect = [
                FileNotFoundError,
                MagicMock(returncode=0, stdout=_sway_answer("foot")),
            ]

            assert CompositorWindowQuery().is_terminal() is True

        assert [call.args[0] for call in run.call_args_list] == [
            HYPRCTL_COMMAND,
            SWAYMSG_COMMAND,
        ]

    def test_swaymsg_answers_when_hyprctl_fails(self) -> None:
        with patch("subprocess.run") as run:
            run.side_effect = [
                MagicMock(returncode=1, stdout=""),
                MagicMock(returncode=0, stdout=_sway_answer("firefox")),
            ]

            assert CompositorWindowQuery().is_terminal() is False

        assert run.call_args_list[-1].args[0] == SWAYMSG_COMMAND

    def test_the_focused_sway_node_is_the_one_read(self) -> None:
        with patch("subprocess.run") as run:
            run.side_effect = [
                FileNotFoundError,
                MagicMock(returncode=0, stdout=_sway_answer("kitty", "~/Projects")),
            ]

            assert CompositorWindowQuery().is_terminal() is True

    def test_a_terminal_title_alone_is_recognised(self) -> None:
        with patch("subprocess.run") as run:
            run.return_value = MagicMock(
                returncode=0, stdout=_hyprctl_answer("", "Terminal")
            )

            assert CompositorWindowQuery().is_terminal() is True

    def test_no_compositor_query_is_unknown_without_an_error(
        self, capsys: pytest.CaptureFixture[str]
    ) -> None:
        with patch("subprocess.run", side_effect=FileNotFoundError):
            assert CompositorWindowQuery().is_terminal() is False

        assert capsys.readouterr().err == ""

    def test_a_timed_out_query_is_unknown(
        self, capsys: pytest.CaptureFixture[str]
    ) -> None:
        with patch(
            "subprocess.run",
            side_effect=subprocess.TimeoutExpired("hyprctl", QUERY_TIMEOUT_SECONDS),
        ):
            assert CompositorWindowQuery().is_terminal() is False

        assert capsys.readouterr().err == ""

    def test_the_whole_query_is_bounded_by_one_timeout(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        for tool in ("hyprctl", "swaymsg"):
            script: Path = tmp_path / tool
            script.write_text("#!/usr/bin/env bash\nsleep 5\n")
            script.chmod(0o755)
        monkeypatch.setenv("PATH", f"{tmp_path}:/usr/bin:/bin")

        started: float = time.monotonic()
        assert CompositorWindowQuery().is_terminal() is False
        elapsed: float = time.monotonic() - started

        assert elapsed < QUERY_TIMEOUT_SECONDS + 0.4, "a hanging compositor stalled"

    def test_an_unparseable_answer_is_unknown(self) -> None:
        with patch("subprocess.run") as run:
            run.return_value = MagicMock(returncode=0, stdout="not json at all")

            assert CompositorWindowQuery().is_terminal() is False

    def test_a_non_object_answer_is_unknown(self) -> None:
        with patch("subprocess.run") as run:
            run.return_value = MagicMock(returncode=0, stdout="[1, 2, 3]")

            assert CompositorWindowQuery().is_terminal() is False

    def test_the_query_is_bounded_and_detached_from_our_streams(self) -> None:
        with patch("subprocess.run") as run:
            run.return_value = MagicMock(returncode=0, stdout=_hyprctl_answer("kitty"))

            CompositorWindowQuery().is_terminal()

        kwargs = run.call_args.kwargs
        assert 0 < kwargs["timeout"] <= QUERY_TIMEOUT_SECONDS
        assert kwargs["stdin"] is subprocess.DEVNULL
        assert kwargs["stderr"] is subprocess.DEVNULL

    def test_xprop_finds_a_terminal_when_no_compositor_answers(self) -> None:
        with patch("subprocess.run") as run:
            run.side_effect = [
                FileNotFoundError,
                FileNotFoundError,
                MagicMock(
                    returncode=0,
                    stdout="_NET_ACTIVE_WINDOW(WINDOW): window id # 0x3e00007\n",
                ),
                MagicMock(returncode=0, stdout=XPROP_TERMINAL_CLASS),
            ]

            assert CompositorWindowQuery().is_terminal() is True

        assert [call.args[0] for call in run.call_args_list] == [
            HYPRCTL_COMMAND,
            SWAYMSG_COMMAND,
            XPROP_ACTIVE_COMMAND,
            ["xprop", "-id", "0x3e00007", "WM_CLASS"],
        ]

    def test_xprop_non_terminal_window_is_not_a_terminal(self) -> None:
        with patch("subprocess.run") as run:
            run.side_effect = [
                FileNotFoundError,
                FileNotFoundError,
                MagicMock(
                    returncode=0,
                    stdout="_NET_ACTIVE_WINDOW(WINDOW): window id # 0x360016a\n",
                ),
                MagicMock(returncode=0, stdout=XPROP_CHROME_CLASS),
            ]

            assert CompositorWindowQuery().is_terminal() is False

    def test_xprop_without_an_active_window_is_unknown(self) -> None:
        with patch("subprocess.run") as run:
            run.side_effect = [
                FileNotFoundError,
                FileNotFoundError,
                MagicMock(
                    returncode=0,
                    stdout="_NET_ACTIVE_WINDOW(WINDOW): window id # 0x0\n",
                ),
            ]

            assert CompositorWindowQuery().is_terminal() is False

        assert len(run.call_args_list) == 3

    def test_a_vscode_terminal_is_recognised(self) -> None:
        with patch("subprocess.run") as run:
            run.return_value = MagicMock(
                returncode=0, stdout=_hyprctl_answer("com.microsoft.vscode")
            )

            assert CompositorWindowQuery().is_terminal() is True

    def test_vscode_is_classified_for_its_own_chord(self) -> None:
        with (
            patch("subprocess.run") as run,
            patch(
                "whisper_anywhere.insertion.focused_window."
                "vscode_terminal_chord_installed",
                return_value=True,
            ),
        ):
            run.return_value = MagicMock(
                returncode=0, stdout=_hyprctl_answer("com.microsoft.vscode")
            )

            assert CompositorWindowQuery().kind() is WindowKind.VSCODE

    def test_vscode_without_its_binding_falls_back_to_the_terminal_chord(self) -> None:
        with (
            patch("subprocess.run") as run,
            patch(
                "whisper_anywhere.insertion.focused_window."
                "vscode_terminal_chord_installed",
                return_value=False,
            ),
        ):
            run.return_value = MagicMock(
                returncode=0, stdout=_hyprctl_answer("com.microsoft.vscode")
            )

            assert CompositorWindowQuery().kind() is WindowKind.TERMINAL


class TestVscodeTerminalChordInstalled:
    def test_a_non_utf8_keybindings_file_is_ignored(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        keybindings = tmp_path / ".config/Code/User/keybindings.json"
        keybindings.parent.mkdir(parents=True)
        keybindings.write_bytes(b"\xff")
        monkeypatch.setenv("HOME", str(tmp_path))

        assert vscode_terminal_chord_installed() is False
