"""Утилиты профилирования и кэширования для нейро-модов.

Предоставляет:
- ``profile()`` — декоратор для замера времени выполнения метода.
- ``KernelCache`` — кэш морфологических ядер (cv2.getStructuringElement дорогой).
- ``get_profiler()`` — глобальный сборщик метрик для CLI ``main.py metrics``.
"""
from __future__ import annotations

import logging
import threading
import time
from collections import OrderedDict, deque
from dataclasses import dataclass, field
from functools import wraps
from typing import Callable, Deque

import cv2
import numpy as np

log = logging.getLogger("optim")


@dataclass
class _ProfileEntry:
    """Окно длительностей и накопленная статистика функции."""
    name: str
    samples: Deque[float] = field(default_factory=lambda: deque(maxlen=120))
    total_ms: float = 0.0
    calls: int = 0

    def record(self, elapsed_ms: float) -> None:
        """Добавляет замер в статистику функции.

        Args:
            elapsed_ms: Длительность вызова в миллисекундах.
        """
        self.samples.append(elapsed_ms)
        self.total_ms += elapsed_ms
        self.calls += 1

    @property
    def avg_ms(self) -> float:
        """Возвращает среднее время вызова в миллисекундах."""
        if not self.samples:
            return 0.0
        return sum(self.samples) / len(self.samples)


class _Profiler:
    """Глобальный профилировщик. Потокобезопасный."""

    def __init__(self) -> None:
        """Создаёт потокобезопасное хранилище замеров."""
        self._entries: dict[str, _ProfileEntry] = {}
        self._lock = threading.RLock()
        self._enabled = False

    def enable(self, on: bool = True) -> None:
        """Включает или отключает сбор замеров.

        Args:
            on: Требуемое состояние.
        """
        self._enabled = bool(on)

    @property
    def enabled(self) -> bool:
        """Возвращает текущий режим профилирования."""
        return self._enabled

    def record(self, name: str, elapsed_ms: float) -> None:
        """Записывает длительность вызова по имени.

        Args:
            name: Имя в реестре.
            elapsed_ms: Длительность вызова в миллисекундах.
        """
        with self._lock:
            entry = self._entries.get(name)
            if entry is None:
                entry = _ProfileEntry(name=name)
                self._entries[name] = entry
            entry.record(elapsed_ms)

    def report(self) -> list[dict]:
        """Сортирует функции по суммарному времени."""
        with self._lock:
            rows = [
                {
                    "name": e.name,
                    "calls": e.calls,
                    "avg_ms": round(e.avg_ms, 3),
                    "total_ms": round(e.total_ms, 1),
                }
                for e in self._entries.values()
            ]
        rows.sort(key=lambda r: -r["total_ms"])
        return rows

    def reset(self) -> None:
        """Сбрасывает накопленные замеры."""
        with self._lock:
            self._entries.clear()


_PROFILER = _Profiler()


def get_profiler() -> _Profiler:
    """Возвращает общий профилировщик процесса."""
    return _PROFILER


def profile(name: str | None = None) -> Callable:
    """Декоратор для замера времени метода.

    Включается/выключается через ``get_profiler().enable(True)``.
    Когда выключен — нулевой оверхед.

    Args:
        name: Имя в реестре.
    """
    def decorator(fn: Callable) -> Callable:
        """Привязывает метку измерения к функции.

        Args:
            fn: Вызываемая функция.
        """
        label = name or f"{fn.__module__}.{fn.__qualname__}"

        @wraps(fn)
        def wrapper(*args, **kwargs):
            """Измеряет вызов без изменения результата или исключения.

            Args:
                args: Позиционные аргументы вызова.
                kwargs: Именованные аргументы вызова.
            """
            if not _PROFILER.enabled:
                return fn(*args, **kwargs)
            t0 = time.perf_counter()
            try:
                return fn(*args, **kwargs)
            finally:
                elapsed = (time.perf_counter() - t0) * 1000.0
                _PROFILER.record(label, elapsed)

        return wrapper

    return decorator


class KernelCache:
    """LRU-кэш морфологических ядер OpenCV.

    ``cv2.getStructuringElement`` создаёт numpy-массив каждый раз;
    кэширование экономит ~5% на тяжёлом пайплайне детекции.
    """

    def __init__(self, max_size: int = 32) -> None:
        """Устанавливает вместимость кэша ядер OpenCV.

        Args:
            max_size: Максимальное число ядер.
        """
        self._cache: OrderedDict[tuple, np.ndarray] = OrderedDict()
        self._max_size = max(4, int(max_size))
        self._lock = threading.RLock()
        self._hits = 0
        self._misses = 0

    def get(self, shape: int, ksize: tuple[int, int]) -> np.ndarray:
        """Находит ядро по форме и размеру либо создаёт его.

        Args:
            shape: Код формы ядра OpenCV.
            ksize: Размер ядра в пикселях.
        """
        key = (int(shape), int(ksize[0]), int(ksize[1]))
        with self._lock:
            kernel = self._cache.get(key)
            if kernel is not None:
                self._cache.move_to_end(key)
                self._hits += 1
                return kernel
            kernel = cv2.getStructuringElement(int(shape), (int(ksize[0]), int(ksize[1])))
            self._cache[key] = kernel
            self._misses += 1
            if len(self._cache) > self._max_size:
                self._cache.popitem(last=False)
            return kernel

    def stats(self) -> dict:
        """Возвращает размер кэша и долю попаданий."""
        with self._lock:
            total = self._hits + self._misses
            return {
                "hits": self._hits,
                "misses": self._misses,
                "size": len(self._cache),
                "hit_rate": round(self._hits / total, 3) if total else 0.0,
            }


_KERNEL_CACHE = KernelCache()


def get_kernel(shape: int, ksize: tuple[int, int]) -> np.ndarray:
    """Получить морфологическое ядро из кэша.

    Args:
        shape: Код формы ядра OpenCV.
        ksize: Размер ядра в пикселях.
    """
    return _KERNEL_CACHE.get(shape, ksize)
