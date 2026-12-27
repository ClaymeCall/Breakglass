"""Shared bits of the browser checks (ui_history.py, ui_phone.py): where screenshots go and how to start Chromium.

    UI_SHOTS=<dir>                      keep the screenshots there (default: a temporary directory)
    REHEARSAL_BROWSER_HELPER=<module>   a module on PYTHONPATH with launch(playwright), for a Chromium that needs special libraries
"""
import importlib
import os
import tempfile

S = os.environ.get('UI_SHOTS') or tempfile.mkdtemp(prefix='ui-shots-')
os.makedirs(S, exist_ok=True)


def launch(pw):
    helper = os.environ.get('REHEARSAL_BROWSER_HELPER')
    if helper:
        return importlib.import_module(helper).launch(pw)
    return pw.chromium.launch(headless=True, args=['--no-sandbox'])
