"""Rafchu Register settings and per-user business data location."""
import os
from pathlib import Path
import sys


def data_dir():
    location = os.environ.get('RAFCHU_REGISTER_DATA_DIR')
    if location:
        return Path(location).expanduser()
    if sys.platform == 'darwin':
        return Path.home() / 'Library' / 'Application Support' / 'Rafchu Register'
    return Path(os.environ.get('XDG_DATA_HOME') or Path.home() / '.local' / 'share') / 'rafchu-register'


def env(suffix, default=None):
    if suffix == 'DB' and 'RAFCHU_REGISTER_DB' not in os.environ:
        return str(data_dir() / 'register.sqlite3')
    return os.environ.get('RAFCHU_REGISTER_' + suffix, default)


def managed_workspace():
    return 'iida' if os.environ.get('RAFCHU_MANAGED_WORKSPACE') == 'iida' else 'rafchu'
