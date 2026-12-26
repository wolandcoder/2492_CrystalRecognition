"""Читает и сохраняет настройки камеры в общем JSON."""

from __future__ import annotations

import json
from pathlib import Path

from .config_models import AppConfig


class ConfigService:
    """Хранилище общих настроек камеры и конвейера."""
    def __init__(self, config_path: Path) -> None:
        """Запоминает путь к общему файлу настроек.

        Args:
            config_path: Путь к общему JSON-файлу.
        """
        self._config_path = config_path

    def load(self) -> AppConfig:
        """Читает и проверяет настройки либо создаёт исходный файл."""
        if not self._config_path.exists():
            default_config = AppConfig()
            self.save(default_config)
            return default_config

        with self._config_path.open("r", encoding="utf-8") as fp:
            raw = json.load(fp)

        config = AppConfig.from_dict(raw)
        config.validate()
        return config

    def save(self, config: AppConfig) -> None:
        """Обновляет источник, окно и модули с сохранением других разделов.

        Args:
            config: Настройки запуска.
        """
        config.validate()

        existing: dict = {}
        if self._config_path.exists():
            with self._config_path.open("r", encoding="utf-8") as fp:
                existing = json.load(fp)
        previous = existing.get("source", {})
        if "movement" in existing and (
            previous.get("camera", {}).get("index") != config.source.camera.index
            or previous.get("type") != config.source.type
        ):
            existing["movement"].update(vision_verified=False, cycle_verified=False)

        existing["source"] = {
            "type": config.source.type,
            "camera": {"index": config.source.camera.index},
            "file": {"path": config.source.file.path, "loop": config.source.file.loop},
        }
        existing["window"] = {"title": config.window.title}
        existing["neural"] = {"mods": config.neural.mods}

        with self._config_path.open("w", encoding="utf-8") as fp:
            json.dump(existing, fp, ensure_ascii=False, indent=2)
            fp.write("\n")
