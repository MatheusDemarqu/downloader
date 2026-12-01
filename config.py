"""
config.py — configurações e histórico salvos em JSON.

Arquivos em %APPDATA%\\BaixadorMidia\\ :
  - config.json  : pasta padrão, qualidade, opções marcadas, cookies...
  - history.json : últimos downloads (aparecem na lista ao abrir o programa)
"""
from __future__ import annotations

import json
import os
from pathlib import Path

APP_NAME = "BaixadorMidia"
QUALITIES = ["Melhor disponível", "1080p", "720p", "480p"]
BROWSERS = ["Nenhum", "firefox", "chrome", "edge", "brave", "opera"]
MODES = ["Vídeo", "Imagens"]
MAX_HISTORY = 100

DEFAULTS = {
    "download_dir": str(Path.home() / "Downloads" / "BaixadorMidia"),
    "quality": "Melhor disponível",
    "mode": "Vídeo",
    "audio_only": False,
    "playlist": False,
    "select_images": True,
    "cookies_browser": "Nenhum",
    "cookies_file": "",
    "max_parallel": 2,  # quantos downloads rodam ao mesmo tempo
}


def _data_dir() -> Path:
    base = os.environ.get("APPDATA") or str(Path.home())
    folder = Path(base) / APP_NAME
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def _atomic_write(path: Path, data) -> None:
    """Grava em arquivo temporário e troca — evita JSON corrompido se o app fechar no meio."""
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)


class Config:
    def __init__(self) -> None:
        self.dir = _data_dir()
        self.path = self.dir / "config.json"
        self.history_path = self.dir / "history.json"
        self.data = dict(DEFAULTS)
        self.load()

    # ---- configurações ---------------------------------------------------- #
    def load(self) -> None:
        try:
            loaded = json.loads(self.path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                self.data.update({k: v for k, v in loaded.items() if k in DEFAULTS})
        except (OSError, ValueError):
            pass  # primeira execução ou arquivo inválido: usa os padrões
        # valida valores que viram menus
        if self.data["quality"] not in QUALITIES:
            self.data["quality"] = DEFAULTS["quality"]
        if self.data["cookies_browser"] not in BROWSERS:
            self.data["cookies_browser"] = "Nenhum"
        if self.data["mode"] not in MODES:
            self.data["mode"] = "Vídeo"
        try:
            self.data["max_parallel"] = max(1, min(6, int(self.data["max_parallel"])))
        except (TypeError, ValueError):
            self.data["max_parallel"] = 2

    def save(self) -> None:
        try:
            _atomic_write(self.path, self.data)
        except OSError:
            pass

    def get(self, key: str):
        return self.data.get(key, DEFAULTS.get(key))

    def set(self, key: str, value) -> None:
        self.data[key] = value
        self.save()

    def update(self, **values) -> None:
        self.data.update(values)
        self.save()

    # ---- histórico --------------------------------------------------------- #
    def load_history(self) -> list[dict]:
        try:
            items = json.loads(self.history_path.read_text(encoding="utf-8"))
            return items if isinstance(items, list) else []
        except (OSError, ValueError):
            return []

    def save_history(self, items: list[dict]) -> None:
        try:
            _atomic_write(self.history_path, items[-MAX_HISTORY:])
        except OSError:
            pass
