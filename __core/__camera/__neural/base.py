"""Передаёт состояние одного кадра между этапами обработки."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass
class FrameContext:
    """Состояние и общие данные одного кадра."""
    fps: float
    source_type: str
    source_label: str
    frame_width: int
    frame_height: int
    frame_index: int
    overlay_line: int = 0

    shared: dict[str, Any] = field(default_factory=dict)

    def reserve_text_lines(self, lines: int = 1) -> int:
        """Резервирует строки HUD и возвращает индекс первой.

        Args:
            lines: Число строк для вывода.
        """
        start_line = self.overlay_line
        self.overlay_line += max(1, lines)
        return start_line


class NeuralMod:
    """Базовый интерфейс обработчика видео."""
    name: str = "__base"

    def apply(self, frame: Any, context: FrameContext) -> Any:
        """Передаёт кадр без изменений в базовой реализации.

        Args:
            frame: Кадр OpenCV в формате BGR.
            context: Общий контекст текущего кадра.

        Returns:
            Кадр после обработки. Результаты доступны в context.shared.
        """
        return frame

    def shutdown(self) -> None:
        """Завершает работу модуля без собственных ресурсов."""
        return None
