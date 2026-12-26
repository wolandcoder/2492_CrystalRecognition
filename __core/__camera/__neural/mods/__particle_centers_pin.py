"""Сопровождает закреплённый оператором кристалл."""

from __future__ import annotations

import math
from collections import deque

import cv2
import numpy as np

from ..base import FrameContext, NeuralMod


class Mod(NeuralMod):
    """Хранит выбранный номер и блокирует захват при разрыве наблюдения."""

    name = "__particle_centers_pin"

    FONT = cv2.FONT_HERSHEY_SIMPLEX

    COLOR_PIN: tuple = (0, 255, 255)
    COLOR_TRAIL: tuple = (0, 180, 180)
    PIN_THICKNESS: int = 3
    LABEL_FONT_SCALE: float = 0.44
    TRAIL_LENGTH: int = 30

    def __init__(self) -> None:
        """Подготавливает историю и состояние закрепления."""
        self._cfg_loaded = False
        self._pinned_tid: int | None = None
        self._last_cx: float = 0.0
        self._last_cy: float = 0.0
        self._lost_frames: int = 0
        self._trail: deque[tuple[int, int]] = deque(maxlen=30)

    def apply(self, frame: object, context: FrameContext) -> object:
        """Обрабатывает запрос закрепления и обновляет след объекта.

        Args:
            frame: Кадр OpenCV в формате BGR.
            context: Общий контекст текущего кадра.

        Returns:
            Кадр после обработки. Результаты доступны в context.shared.
        """
        if not self._cfg_loaded:
            self._load_cfg()
            self._cfg_loaded = True
            self._trail = deque(maxlen=self.TRAIL_LENGTH)

        request = context.shared.get("_pin_request", self._pinned_tid)
        if request != self._pinned_tid:
            self._pinned_tid = request or None
            self._lost_frames = 0
            self._trail.clear()
            self._last_cx, self._last_cy = frame.shape[1] // 2, frame.shape[0] // 2

        if self._pinned_tid is not None:
            particles = context.shared.get("particle_centers") or ()
            target = next((p for p in particles if p["tid"] == self._pinned_tid), None)
            # После разрыва наблюдения только оператор может снять блокировку.
            if (self._lost_frames or context.shared.get("scene_reset") or not target
                    or target.get("predicted") or target.get("misses")):
                self._lost_frames += 1
                self._draw_lost_banner(frame)
            else:
                self._last_cx, self._last_cy = target["cx"], target["cy"]
                self._trail.append((int(self._last_cx), int(self._last_cy)))
                self._draw(frame, target, frame.shape[1] // 2, frame.shape[0] // 2)

        context.shared["particle_pin"] = {
            "active": self._pinned_tid is not None,
            "tid": self._pinned_tid,
            "cx": int(self._last_cx),
            "cy": int(self._last_cy),
            "trail": list(self._trail),
            "lost_frames": self._lost_frames,
            "just_lost": self._lost_frames == 1,
            "blocked": self._lost_frames > 0,
        }
        return frame

    def _draw(self, frame: np.ndarray, p: dict, cam_cx: int = 0, cam_cy: int = 0) -> None:
        """Рисует контур и траекторию закреплённой частицы.

        Args:
            frame: Кадр OpenCV в формате BGR.
            p: Данные частицы в пикселях.
            cam_cx: Абсцисса центра кадра.
            cam_cy: Ордината центра кадра.
        """
        cx, cy = int(p["cx"]), int(p["cy"])
        w, h, angle = p["w"], p["h"], p["angle"]

        cv2.line(frame, (cam_cx, cam_cy), (cx, cy), self.COLOR_PIN, 1, cv2.LINE_AA)

        ew, eh = int(w * 1.4), int(h * 1.4)
        outer_box = np.intp(cv2.boxPoints(((p["cx"], p["cy"]), (ew, eh), angle)))
        cv2.drawContours(frame, [outer_box], 0, self.COLOR_PIN, 1, cv2.LINE_AA)

        box = np.intp(cv2.boxPoints(((p["cx"], p["cy"]), (w, h), angle)))
        cv2.drawContours(frame, [box], 0, self.COLOR_PIN, self.PIN_THICKNESS, cv2.LINE_AA)

        rad = math.radians(angle)
        cs, sn = math.cos(rad), math.sin(rad)
        hw, hh = w * 0.5, h * 0.5
        dx1, dy1 = cs * hw, sn * hw
        dx2, dy2 = -sn * hh, cs * hh
        cv2.line(frame,
                 (int(p["cx"] - dx1), int(p["cy"] - dy1)),
                 (int(p["cx"] + dx1), int(p["cy"] + dy1)),
                 self.COLOR_PIN, 1, cv2.LINE_AA)
        cv2.line(frame,
                 (int(p["cx"] - dx2), int(p["cy"] - dy2)),
                 (int(p["cx"] + dx2), int(p["cy"] + dy2)),
                 self.COLOR_PIN, 1, cv2.LINE_AA)

        for i, corner in enumerate(box):
            arm = 6
            nxt = box[(i + 1) % 4]
            d = nxt - corner
            ln = max(np.linalg.norm(d), 1)
            uv = (d / ln * arm).astype(int)
            cv2.line(frame, tuple(corner), tuple(corner + uv), self.COLOR_PIN, 2, cv2.LINE_AA)
            prv = box[(i - 1) % 4]
            d2 = prv - corner
            ln2 = max(np.linalg.norm(d2), 1)
            uv2 = (d2 / ln2 * arm).astype(int)
            cv2.line(frame, tuple(corner), tuple(corner + uv2), self.COLOR_PIN, 2, cv2.LINE_AA)

        if len(self._trail) >= 2:
            pts = np.array(list(self._trail), dtype=np.int32).reshape(-1, 1, 2)
            cv2.polylines(frame, [pts], False, self.COLOR_TRAIL, 2, cv2.LINE_AA)

        label = f"PIN #{self._pinned_tid}"
        (tw, th), _ = cv2.getTextSize(label, self.FONT, 0.5, 1)
        tx, ty = cx - tw // 2, cy - int(h * 0.5) - 14
        cv2.rectangle(frame, (tx - 4, ty - th - 4), (tx + tw + 4, ty + 4),
                       (0, 40, 40), -1)
        cv2.rectangle(frame, (tx - 4, ty - th - 4), (tx + tw + 4, ty + 4),
                       self.COLOR_PIN, 1, cv2.LINE_AA)
        cv2.putText(frame, label, (tx, ty), self.FONT, 0.5,
                    self.COLOR_PIN, 1, cv2.LINE_AA)

    def _draw_lost_banner(self, frame: np.ndarray) -> None:
        """Уведомляет о потере закреплённого объекта.

        Args:
            frame: Кадр OpenCV в формате BGR.
        """
        cx, cy = int(self._last_cx), int(self._last_cy)
        label = "PIN LOST"
        (tw, th), _ = cv2.getTextSize(label, self.FONT, 0.6, 2)
        tx = max(6, min(cx - tw // 2, frame.shape[1] - tw - 6))
        ty = max(th + 6, min(cy + th // 2, frame.shape[0] - 6))
        cv2.rectangle(frame, (tx - 6, ty - th - 6), (tx + tw + 6, ty + 6), (0, 0, 80), -1)
        cv2.putText(frame, label, (tx, ty), self.FONT, 0.6,
                    (0, 0, 255), 2, cv2.LINE_AA)

    def _load_cfg(self) -> None:
        """Загружает оформление и длину следа."""
        try:
            import json as _json
            from pathlib import Path
            p = Path(__file__).resolve().parents[4] / "config.json"
            if not p.exists():
                return
            raw = _json.loads(p.read_text("utf-8"))
        except Exception:
            return

        cfg = raw.get("particle_pin", {})
        for k, attr in {
            "color_pin": "COLOR_PIN",
            "color_trail": "COLOR_TRAIL",
        }.items():
            if k in cfg:
                setattr(self, attr, tuple(cfg[k]))
        if "pin_thickness" in cfg:
            self.PIN_THICKNESS = int(cfg["pin_thickness"])
        if "label_font_scale" in cfg:
            self.LABEL_FONT_SCALE = float(cfg["label_font_scale"])
        if "trail_length" in cfg:
            self.TRAIL_LENGTH = int(cfg["trail_length"])
