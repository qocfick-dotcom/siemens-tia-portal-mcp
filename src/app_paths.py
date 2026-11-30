import os
import sys
import shutil
from pathlib import Path
from typing import Dict

APP_NAME = 'SuperPLC'


def get_app_root() -> str:
    override = os.environ.get('SUPERPLC_APP_ROOT')
    if override:
        return os.path.abspath(override)
    if getattr(sys, 'frozen', False):
        return os.path.dirname(sys.executable)
    return os.path.abspath(os.path.join(os.path.dirname(__file__), '..'))


def get_user_data_root() -> str:
    base = os.environ.get('LOCALAPPDATA') or os.environ.get('APPDATA')
    if not base:
        base = str(Path.home() / 'AppData' / 'Local')
    path = os.path.join(base, APP_NAME)
    os.makedirs(path, exist_ok=True)
    return path


def ensure_dir(path: str) -> str:
    os.makedirs(path, exist_ok=True)
    return path


def app_join(*parts: str) -> str:
    return os.path.join(get_app_root(), *parts)


def user_join(*parts: str) -> str:
    path = os.path.join(get_user_data_root(), *parts)
    parent = os.path.dirname(path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    return path


def ensure_default_file(src: str, dst: str) -> str:
    if os.path.exists(dst):
        return dst
    parent = os.path.dirname(dst)
    if parent:
        os.makedirs(parent, exist_ok=True)
    if os.path.exists(src):
        shutil.copy2(src, dst)
    return dst


def bootstrap_user_data() -> Dict[str, str]:
    app_root = get_app_root()
    user_root = get_user_data_root()

    defaults = {
        'settings_path': (os.path.join(app_root, 'config', 'settings.yaml'), os.path.join(user_root, 'config', 'settings.yaml')),
        'history_path': (os.path.join(app_root, 'config', 'chat_history.json'), os.path.join(user_root, 'config', 'chat_history.json')),
        'experience_path': (os.path.join(app_root, 'config', 'ai_experience.md'), os.path.join(user_root, 'config', 'ai_experience.md')),
        'config_json_path': (os.path.join(app_root, 'config', 'config.json'), os.path.join(user_root, 'config', 'config.json')),
    }

    resolved = {
        'app_root': app_root,
        'user_root': user_root,
        'logs_dir': ensure_dir(os.path.join(user_root, 'logs')),
        'config_dir': ensure_dir(os.path.join(user_root, 'config')),
    }

    for key, (src, dst) in defaults.items():
        resolved[key] = ensure_default_file(src, dst)

    return resolved
