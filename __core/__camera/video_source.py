"""Унифицирует чтение камеры и видеофайла через OpenCV."""

from __future__ import annotations

from dataclasses import dataclass

import cv2

from .config_models import AppConfig


@dataclass
class FrameResult:
    """Кадр и признак успешного чтения."""
    ok: bool
    frame: object | None
    restarted: bool = False


class VideoSource:
    """Контракт источника кадров."""
    def read(self) -> FrameResult:
        """Определяет контракт чтения одного кадра.

        Returns:
            Результат чтения с флагом ok и кадром либо None.
        """
        raise NotImplementedError

    def release(self) -> None:
        """Определяет контракт закрытия источника."""
        raise NotImplementedError


class CameraVideoSource(VideoSource):
    """Поток кадров камеры OpenCV."""
    def __init__(self, camera_index: int) -> None:
        """Открывает устройство по индексу OpenCV.

        Args:
            camera_index: Индекс камеры OpenCV.
        """
        self._cap = cv2.VideoCapture(camera_index)
        if not self._cap.isOpened():
            raise RuntimeError(f"Cannot open camera index: {camera_index}")

    def read(self) -> FrameResult:
        """Возвращает текущий кадр камеры и признак успеха.

        Returns:
            Результат чтения с флагом ok и кадром либо None.
        """
        ok, frame = self._cap.read()
        return FrameResult(ok=ok, frame=frame if ok else None)

    def release(self) -> None:
        """Освобождает устройство захвата."""
        self._cap.release()


class FileVideoSource(VideoSource):
    """Чтение записи с возможностью повтора."""
    def __init__(self, path: str, loop: bool) -> None:
        """Открывает видео и запоминает режим повтора.

        Args:
            path: Путь к записи.
            loop: Повторять файл после последнего кадра.
        """
        self._path = path
        self._loop = loop
        self._cap = cv2.VideoCapture(path)
        if not self._cap.isOpened():
            raise RuntimeError(f"Cannot open video file: {path}")

    def read(self) -> FrameResult:
        """Читает кадр и при необходимости начинает файл заново.

        Returns:
            Результат чтения с флагом ok и кадром либо None.
        """
        ok, frame = self._cap.read()
        if ok:
            return FrameResult(ok=True, frame=frame)

        if not self._loop:
            return FrameResult(ok=False, frame=None)

        self._cap.release()
        self._cap = cv2.VideoCapture(self._path)
        if not self._cap.isOpened():
            return FrameResult(ok=False, frame=None)

        ok, frame = self._cap.read()
        return FrameResult(ok=ok, frame=frame if ok else None, restarted=ok)

    def release(self) -> None:
        """Закрывает дескриптор видеофайла."""
        self._cap.release()


class VideoSourceFactory:
    """Выбор источника по типу конфигурации."""
    @staticmethod
    def from_config(config: AppConfig) -> VideoSource:
        """Выбирает реализацию источника по конфигурации.

        Args:
            config: Настройки запуска.
        """
        source_type = config.source.type

        if source_type == "camera":
            return CameraVideoSource(camera_index=config.source.camera.index)

        if source_type == "file":
            return FileVideoSource(
                path=config.source.file.path,
                loop=config.source.file.loop,
            )

        raise ValueError(f"Unsupported source.type: {source_type}")
