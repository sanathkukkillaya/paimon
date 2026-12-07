"""Windowless Windows launcher for PAIMON tray + wake-word UI.

Run with pythonw.exe (no console):  pythonw paimon.pyw
"""
import os
import sys

os.chdir(os.path.dirname(os.path.abspath(__file__)))
sys.argv = [sys.argv[0], "--tray", "--listen", "--fg"]

from paimon import main

if __name__ == "__main__":
    raise SystemExit(main())
