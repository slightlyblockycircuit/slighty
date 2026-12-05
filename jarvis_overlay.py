#!/usr/bin/env python
"""jarvis_overlay.py — start the JARVIS reactor-core desktop overlay.

This is what the JARVIS shortcut points at. It is a real top-level window:
frameless, translucent and always on top, so it survives minimising every
other app and can live on the desktop like a Rainmeter skin.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
os.chdir(ROOT)
sys.path.insert(0, str(ROOT))
os.environ.setdefault("QT_LOGGING_RULES", "qt.multimedia.*=false")

from PyQt6.QtWidgets import QApplication, QMenu, QSystemTrayIcon

_SERVER_NAME = "jarvis_overlay_v1"


def _single_instance_already_running() -> bool:
    try:
        from PyQt6.QtNetwork import QLocalSocket
        sock = QLocalSocket()
        sock.connectToServer(_SERVER_NAME)
        if sock.waitForConnected(250):
            sock.write(b"show")
            sock.flush()
            sock.waitForBytesWritten(250)
            sock.disconnectFromServer()
            return True
    except Exception:
        pass
    return False


def main() -> int:
    app = QApplication(sys.argv)
    app.setApplicationName("SLIGHTY")
    app.setApplicationDisplayName("SLIGHTY V0.1.7")
    app.setQuitOnLastWindowClosed(False)

    if _single_instance_already_running():
        return 0

    from gui.overlay import OverlayWindow

    win = OverlayWindow()
    win.show()
    win.raise_()
    win.activateWindow()

    # A second click on the shortcut wakes the existing overlay instead of
    # opening another one.
    server = None
    try:
        from PyQt6.QtNetwork import QLocalServer

        QLocalServer.removeServer(_SERVER_NAME)
        server = QLocalServer()
        server.listen(_SERVER_NAME)

        def _accept() -> None:
            while server.hasPendingConnections():  # type: ignore[union-attr]
                conn = server.nextPendingConnection()  # type: ignore[union-attr]
                try:
                    conn.readyRead.connect(lambda c=conn: c.readAll())
                except Exception:
                    pass
            win.show()
            win.raise_()
            win.activateWindow()

        server.newConnection.connect(_accept)
    except Exception:
        server = None

    tray = None
    if QSystemTrayIcon.isSystemTrayAvailable():
        tray = QSystemTrayIcon(win.make_icon(), app)
        tray.setToolTip("SLIGHTY V0.1.7 — AI Orchestrator")
        menu = QMenu()
        menu.addAction("Show SLIGHTY", lambda: (win.show(), win.raise_(), win.activateWindow()))
        menu.addAction("Settings…", lambda: win._button("gear"))
        menu.addSeparator()
        menu.addAction("Quit SLIGHTY", app.quit)
        tray.setContextMenu(menu)
        tray.activated.connect(
            lambda reason: (win.show(), win.raise_(), win.activateWindow())
            if reason == QSystemTrayIcon.ActivationReason.Trigger else None
        )
        tray.show()
        win._tray = tray  # keep alive

    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
