"""The Slighty HUD package.

ui.py exposes the main UI entry point and exports HUD components cleanly
for main.py, plugins, and extensions.
"""
import os

# Before any Qt import: Qt's video backend prints signed stream URLs otherwise.
os.environ.setdefault("QT_LOGGING_RULES", "qt.multimedia.*=false")
