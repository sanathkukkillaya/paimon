"""Windowless Windows launcher for PAIMON tray + wake-word UI.

Run with pythonw.exe (no console):  pythonw paimon.pyw
"""
import os
import sys

os.chdir(os.path.dirname(os.path.abspath(__file__)))
_root = os.path.dirname(os.path.abspath(__file__))
_personal_env = os.path.join(_root, ".env.personal")
if os.path.isfile(_personal_env):
    # A personal realm must not inherit personal/office/provider settings from
    # its launcher. Values omitted from .env.personal stay unset, not inherited.
    from core.realm_environment import REALM_CONFIG_KEYS

    for _key in REALM_CONFIG_KEYS:
        os.environ.pop(_key, None)
    os.environ["PAIMON_MANAGED_WORKER"] = "1"
    os.environ["PAIMON_ENV_FILE"] = _personal_env
    os.environ["PAIMON_DATA_DIR"] = os.path.join(_root, "data", "realms", "personal")
    os.environ["PAIMON_SKILLS_DIR"] = os.path.join(_root, "skills", "realms", "personal")
sys.argv = [sys.argv[0], "--tray", "--listen", "--fg"]

from paimon import main

if __name__ == "__main__":
    raise SystemExit(main())
