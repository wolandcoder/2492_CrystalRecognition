"""Загружает этапы зрения и ограничивает время обработки."""

from __future__ import annotations

import copy
import importlib
import logging
import threading
import time
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutTimeout
from typing import Any

from .base import FrameContext, NeuralMod
from .metrics import PipelineMetrics

log = logging.getLogger("neural.manager")


class _ModWrapper:
    """Обёртка над NeuralMod с измерением времени и обработкой ошибок."""

    __slots__ = ("mod", "name", "isolate", "timeout_s", "_skip_count", "pending")

    def __init__(self, mod: NeuralMod, isolate: bool = False,
                 timeout_s: float = 0.0) -> None:
        """Запоминает модуль, режим изоляции и таймаут.

        Args:
            mod: Экземпляр обработчика.
            isolate: Запуск в рабочем потоке.
            timeout_s: Время ожидания в секундах, ноль отключает ограничение.
        """
        self.mod = mod
        self.name = mod.name
        self.isolate = isolate
        self.timeout_s = timeout_s
        self._skip_count = 0
        self.pending = None

    def is_circuit_broken(self) -> bool:
        """Возвращает признак паузы после исключения модуля."""
        return self._skip_count > 0

    def reset_circuit(self) -> None:
        """Снимает паузу после успешной обработки."""
        self._skip_count = 0


class NeuralManager:
    """Менеджер нейро-модов с метриками и опциональной изоляцией.

    Совместим со старым API: ``apply(frame, context)`` работает синхронно.
    Дополнительно: ``metrics``, ``set_mod_isolation()``, ``shutdown()``.
    """

    def __init__(self, mod_names: list[str], *, executor_workers: int = 2) -> None:
        """Загружает модули в порядке зависимостей и создаёт счётчики.

        Args:
            mod_names: Имена включённых модулей.
            executor_workers: Размер пула обработки.
        """
        self._mods: list[_ModWrapper] = []
        self._mod_lock = threading.RLock()
        self._metrics = PipelineMetrics()
        self._executor: ThreadPoolExecutor | None = None
        self._executor_workers = max(1, int(executor_workers))
        self._closed = False

        # Все модули после детектора работают с координатами и рисуют разметку.
        # Даже при произвольном порядке в старом конфиге детектор видит чистый BGR.
        from .mods import AVAILABLE_MODS
        ordered = [name for name in AVAILABLE_MODS if name in mod_names]
        ordered.extend(name for name in mod_names if name not in AVAILABLE_MODS)
        for mod_name in ordered:
            mod = self._load_mod(mod_name)
            self._mods.append(_ModWrapper(mod=mod, isolate=False))
            self._metrics.get_or_create(mod_name)

    @property
    def metrics(self) -> PipelineMetrics:
        """Возвращает накопленные метрики конвейера."""
        return self._metrics

    @property
    def loaded_mod_names(self) -> list[str]:
        """Возвращает имена модулей в порядке выполнения."""
        with self._mod_lock:
            return [w.name for w in self._mods]

    def set_mod_isolation(self, mod_name: str, *, isolate: bool,
                          timeout_s: float = 0.0) -> bool:
        """Включить изоляцию мода (выполнение в отдельном потоке с таймаутом).

        Полезно для тяжёлых модов, чтобы зависание одного не вешало пайплайн.

        Args:
            mod_name: Имя зарегистрированного модуля.
            isolate: Запуск в рабочем потоке.
            timeout_s: Время ожидания в секундах, ноль отключает ограничение.
        """
        with self._mod_lock:
            for w in self._mods:
                if w.name == mod_name:
                    w.isolate = isolate
                    w.timeout_s = max(0.0, float(timeout_s))
                    if isolate and self._executor is None:
                        self._executor = ThreadPoolExecutor(
                            max_workers=self._executor_workers,
                            thread_name_prefix="neuralmod",
                        )
                    log.info("Mod %s isolation: %s timeout=%.2fs",
                             mod_name, isolate, timeout_s)
                    return True
        return False

    def apply(self, frame: Any, context: FrameContext) -> Any:
        """Передаёт кадр через активные модули и измеряет общее время.

        Args:
            frame: Кадр OpenCV в формате BGR.
            context: Общий контекст текущего кадра.

        Returns:
            Кадр после обработки. Результаты доступны в context.shared.
        """
        if self._closed:
            return frame
        out = frame
        t_pipe_start = time.perf_counter()
        with self._mod_lock:
            wrappers = list(self._mods)
        context.shared["_nearest_active"] = any(w.name == "__particle_centers_nearest" for w in wrappers)
        for w in wrappers:
            if w.is_circuit_broken():
                w._skip_count -= 1
                continue
            out = self._apply_one(w, out, context)
        elapsed_ms = (time.perf_counter() - t_pipe_start) * 1000.0
        self._metrics.record_frame(elapsed_ms)
        return out

    def _apply_one(self, w: _ModWrapper, frame: Any,
                   context: FrameContext) -> Any:
        """Применяет один модуль и отбрасывает запоздалый результат.

        Args:
            w: Обёртка модуля и настройки изоляции.
            frame: Кадр OpenCV в формате BGR.
            context: Общий контекст текущего кадра.
        """
        m = self._metrics.get_or_create(w.name)
        t0 = time.perf_counter()
        try:
            if w.isolate and self._executor is not None:
                if w.pending is not None and not w.pending.done():
                    self._metrics.record_drop()
                    return frame
                isolated = copy.deepcopy(context)
                fut = self._executor.submit(w.mod.apply, frame.copy(), isolated)
                w.pending = fut
                try:
                    timeout = w.timeout_s if w.timeout_s > 0 else None
                    out = fut.result(timeout=timeout)
                    context.shared = isolated.shared
                    context.overlay_line = isolated.overlay_line
                except FutTimeout:
                    fut.cancel()
                    raise TimeoutError(
                        f"mod '{w.name}' exceeded {w.timeout_s:.2f}s",
                    )
            else:
                out = w.mod.apply(frame, context)
            elapsed = (time.perf_counter() - t0) * 1000.0
            m.record(elapsed)
            w.reset_circuit()
            return out if out is not None else frame
        except Exception as exc:
            m.record_error(str(exc))
            log.warning("mod %s failed: %s", w.name, exc)
            w._skip_count = 30
            self._metrics.record_drop()
            return frame

    def shutdown(self) -> None:
        """Отменяет ожидающие задания и закрывает пул потоков."""
        if self._closed:
            return
        self._closed = True
        for wrapper in self._mods:
            if wrapper.pending is not None and not wrapper.pending.done():
                wrapper.pending.add_done_callback(lambda _, mod=wrapper.mod: self._close_mod(mod))
            else:
                self._close_mod(wrapper.mod)
        if self._executor is not None:
            self._executor.shutdown(wait=False, cancel_futures=True)
            self._executor = None

    @staticmethod
    def _close_mod(mod: NeuralMod) -> None:
        """Освобождает ресурсы модуля после завершения его последней задачи.

        Args:
            mod: Завершивший обработку модуль.
        """
        try:
            mod.shutdown()
        except Exception:
            log.exception("Ошибка завершения модуля %s", mod.name)

    def reset_metrics(self) -> None:
        """Обнуляет метрики с сохранением списка модулей."""
        self._metrics = PipelineMetrics()
        for w in self._mods:
            self._metrics.get_or_create(w.name)

    @staticmethod
    def list_available() -> list[str]:
        """Возвращает зарегистрированные имена модулей."""
        from .mods import AVAILABLE_MODS
        return list(AVAILABLE_MODS)

    def _load_mod(self, mod_name: str) -> NeuralMod:
        """Импортирует модуль и проверяет реализацию NeuralMod.

        Args:
            mod_name: Имя зарегистрированного модуля.
        """
        if not mod_name.startswith("__"):
            raise ValueError(f"Mod name must start with '__': {mod_name}")

        module_path = f"__core.__camera.__neural.mods.{mod_name}"
        try:
            module = importlib.import_module(module_path)
        except Exception as exc:
            raise RuntimeError(
                f"Cannot import neural mod '{mod_name}': {exc}",
            ) from exc

        mod_class = getattr(module, "Mod", None)
        if mod_class is None:
            raise RuntimeError(
                f"Neural mod '{mod_name}' must define class Mod",
            )

        mod_instance = mod_class()
        if not isinstance(mod_instance, NeuralMod):
            raise RuntimeError(
                f"Neural mod '{mod_name}' Mod class must inherit NeuralMod",
            )

        return mod_instance
