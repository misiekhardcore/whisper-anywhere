"""Own the X11 CLIPBOARD through GTK so it advertises real target types.

``xclip`` serves its stored bytes for *any* requested target, so a client that
probes ``image/png`` before ``text/plain`` (opencode does exactly this) mistakes
text for an image. GTK refuses unsupported targets, so a short-lived GTK owner
serves the paste correctly. The parent process replaces or stops this owner.
"""

import sys


def main() -> int:
    text = sys.stdin.buffer.read().decode("utf-8")
    try:
        import gi

        gi.require_version("Gtk", "3.0")
        gi.require_version("Gdk", "3.0")
        from gi.repository import Gdk, Gtk
    except (ImportError, ValueError):
        return 1
    clipboard = Gtk.Clipboard.get(Gdk.SELECTION_CLIPBOARD)
    clipboard.set_text(text, -1)
    sys.stdout.write("READY\n")
    sys.stdout.flush()
    Gtk.main()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
