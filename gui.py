"""Связывает интерфейс Flet, видеопоток и действия оператора."""

from __future__ import annotations

import asyncio
import base64
import copy
import json
import logging
import math
import platform
import sys
from threading import Event
import time
from pathlib import Path

import cv2
import numpy as np
import flet as ft

from __core.__camera import ConfigService
from __core.__camera.__neural.base import FrameContext
from __core.__camera.__neural.manager import NeuralManager
from __core.__camera.video_source import VideoSourceFactory
from __core.__movement import Motion
from __core.__movement.cycle import fresh_target, run_cycle

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    datefmt="%H:%M:%S",
    stream=sys.stderr,
    force=True,
)
log = logging.getLogger("gui")

CONFIG_PATH = Path(__file__).resolve().parent / "config.json"
TITLE = "Болховский завод полупроводниковых приборов (АО «БЗПП»)"
_CTRL_W = 380

_IS_MAC = platform.system() == "Darwin"
_MOD_KEY = "⌘" if _IS_MAC else "Ctrl"

HOTKEYS = [
    ("Старт / Стоп",     f"{_MOD_KEY}+Enter"),
    ("Пауза / Продолжить", "Пробел"),
    ("Захват кадра",      f"{_MOD_KEY}+Shift+C"),
    ("ПИН элемент",       f"{_MOD_KEY}+Shift+P"),
    ("Трансформация",     f"{_MOD_KEY}+Shift+T"),
    ("Манипулятор PiBot",      f"{_MOD_KEY}+Shift+M"),
    ("Перезапуск",        f"{_MOD_KEY}+Shift+X"),
    ("Горячие клавиши",   "?"),
    ("", ""),
    ("Джог X−/X+",        "← / →"),
    ("Стоп PiBot", "Esc"),
    ("Джог Z+/Z−",        "↑ / ↓"),
    ("Джог Y+/Y−",        "PgUp / PgDn"),
    ("Джог A−/A+",        "Home / End"),
]
JPEG_Q = 80
TARGET_FPS = 25
CAM_SCAN_RANGE = 10


def _scan_cameras() -> list[tuple[int, int, int]]:
    """Перечисляет доступные камеры и размеры кадров."""
    found: list[tuple[int, int, int]] = []
    for i in range(CAM_SCAN_RANGE):
        cap = cv2.VideoCapture(i)
        if cap.isOpened():
            w = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
            h = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
            found.append((i, w, h))
            cap.release()
        else:
            cap.release()
    return found


def _probe_video(path: str) -> dict | None:
    """Читает размеры, частоту и длительность файла.

    Args:
        path: Путь к записи.
    """
    cap = cv2.VideoCapture(path)
    if not cap.isOpened():
        cap.release()
        return None
    w = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
    h = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
    fps = cap.get(cv2.CAP_PROP_FPS)
    total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
    dur = total / fps if fps > 0 else 0
    cap.release()
    return {"w": w, "h": h, "fps": round(fps, 1), "frames": total, "dur": round(dur, 1)}


class _StreamEngine:
    """Чтение, обработка и кодирование кадров для Flet."""

    def __init__(self) -> None:
        """Инициализирует состояние потока без доступа к камере."""
        self._source = None
        self._neural: NeuralManager | None = None
        self._running = False
        self._fps: float = 0.0
        self._frame_index: int = 0
        self._source_type: str = ""
        self._source_label: str = ""
        self.last_shared: dict = {}
        self.last_b64: str = ""
        self.last_frame_w: int = 0
        self.last_frame_h: int = 0
        self.last_raw_frame: np.ndarray | None = None
        self.pin_tid: int | None = None
        self.transform_angles: list[float] = [0.0, 0.0, 0.0]
        self.transform_before_neural: bool = True


    def start(self, config) -> None:
        """Открывает источник и запускает выбранные этапы зрения.

        Args:
            config: Настройки запуска.
        """
        self._stop_internal()
        log.info("Engine: creating source type=%s", config.source.type)
        self._source = VideoSourceFactory.from_config(config)
        log.info("Engine: source OK, mods=%s", config.neural.mods)
        self._neural = NeuralManager(mod_names=config.neural.mods)
        # Автоизоляция тяжёлых модов: детекция кристаллов идёт в отдельном
        # потоке с таймаутом 2с, чтобы зависание одного кадра не вешало UI.
        if "__particle_centers" in config.neural.mods:
            self._neural.set_mod_isolation(
                "__particle_centers", isolate=True, timeout_s=2.0,
            )
        self._source_type = config.source.type
        self._source_label = (
            str(config.source.camera.index)
            if config.source.type == "camera"
            else config.source.file.path
        )
        self._frame_index = 0
        self._fps = 0.0
        self._running = True
        self.last_shared = {}
        self.last_b64 = ""
        log.info("Engine: started")

    def stop(self) -> None:
        """Завершает текущий видеопоток."""
        self._stop_internal()

    def _stop_internal(self) -> None:
        """Освобождает источник и пул обработки кадров."""
        self._running = False
        self.last_shared = {}
        src = self._source
        self._source = None
        neural = self._neural
        self._neural = None
        if neural is not None:
            try:
                neural.shutdown()
            except Exception:
                log.exception("Engine: neural.shutdown() error")
        if src is not None:
            try:
                src.release()
            except Exception:
                pass

    @property
    def running(self) -> bool:
        """Проверяет активность видеопотока."""
        return self._running

    @property
    def fps(self) -> float:
        """Возвращает сглаженную частоту обработки кадров."""
        return self._fps

    def metrics_snapshot(self) -> dict:
        """Возвращает метрики активного потока или пустую сводку."""
        if self._neural is None:
            return {"total_frames": 0, "dropped_frames": 0,
                    "pipeline_fps": 0.0, "avg_total_ms": 0.0, "mods": []}
        return self._neural.metrics.snapshot()

    def reload_calibration(self) -> bool:
        """Перечитать калибровку из config.json в активном grid-моде."""
        if self._neural is None:
            return False
        for w in self._neural._mods:
            if w.name == "__particle_centers_grid":
                fn = getattr(w.mod, "reload_calibration", None)
                if callable(fn):
                    return bool(fn())
        return False

    def read_and_encode(self) -> str | None:
        """Обрабатывает кадр и возвращает JPEG в Base64.

        Returns:
            Строка Base64 или None при завершении потока.
        """
        if not self._running or self._source is None:
            return None
        src = self._source
        neural = self._neural
        if src is None:
            return None

        captured_at = time.monotonic()
        t0 = time.perf_counter()
        try:
            result = src.read()
        except Exception:
            log.exception("Engine: source.read() error")
            self._running = False
            return None

        if not result.ok or result.frame is None:
            self._running = False
            return None

        self._frame_index += 1
        raw_frame = result.frame

        if self._has_transform() and self.transform_before_neural:
            raw_frame = self._apply_transform(raw_frame)

        self.last_raw_frame = raw_frame.copy()
        fh, fw = raw_frame.shape[:2]
        ctx = FrameContext(
            fps=self._fps,
            source_type=self._source_type,
            source_label=self._source_label,
            frame_width=fw,
            frame_height=fh,
            frame_index=self._frame_index,
        )

        ctx.shared["scene_reset"] = result.restarted
        if self.pin_tid is not None:
            ctx.shared["_pin_request"] = self.pin_tid
        else:
            ctx.shared["_pin_request"] = 0

        try:
            frame = neural.apply(raw_frame, ctx) if neural else raw_frame
        except Exception:
            log.exception("Engine: neural.apply() error")
            frame = raw_frame

        if self._has_transform() and not self.transform_before_neural:
            frame = self._apply_transform(frame)

        if self._source is not src or not self._running:
            return None
        self.last_shared = dict(ctx.shared, captured_at=captured_at)
        self.last_frame_h, self.last_frame_w = frame.shape[:2]

        ok, buf = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, JPEG_Q])
        if not ok:
            return None

        dt = time.perf_counter() - t0
        if dt > 0:
            self._fps = self._fps * 0.9 + (1.0 / dt) * 0.1

        b64 = base64.b64encode(buf).decode("ascii")
        self.last_b64 = b64
        return b64

    def _has_transform(self) -> bool:
        """Проверяет наличие поворота или наклона."""
        a = self.transform_angles
        return a[0] != 0.0 or a[1] != 0.0 or a[2] != 0.0

    def _apply_transform(self, frame: np.ndarray) -> np.ndarray:
        """Применяет поворот и перспективный наклон к изображению.

        Args:
            frame: Кадр OpenCV в формате BGR.
        """
        h, w = frame.shape[:2]
        cx, cy = w / 2.0, h / 2.0
        ax, ay, az = self.transform_angles

        if az != 0.0:
            M = cv2.getRotationMatrix2D((cx, cy), -az, 1.0)
            frame = cv2.warpAffine(frame, M, (w, h), borderMode=cv2.BORDER_REPLICATE)

        if ax != 0.0 or ay != 0.0:
            f = max(w, h)
            rx = math.radians(ax)
            ry = math.radians(ay)

            src_pts = np.float32([[0, 0], [w, 0], [w, h], [0, h]])

            dx_top = math.tan(ry) * f * 0.3
            dy_left = math.tan(rx) * f * 0.3

            dst_pts = np.float32([
                [0 + dx_top, 0 + dy_left],
                [w - dx_top, 0 - dy_left],
                [w + dx_top, h - dy_left],
                [0 - dx_top, h + dy_left],
            ])

            M_persp = cv2.getPerspectiveTransform(src_pts, dst_pts)
            frame = cv2.warpPerspective(frame, M_persp, (w, h), borderMode=cv2.BORDER_REPLICATE)

        return frame


async def main(page: ft.Page) -> None:
    """Строит рабочее окно Flet и связывает обработчики.

    Args:
        page: Страница сеанса Flet.
    """
    log.info("=== Flet main() ===")
    page.title = TITLE
    _raw_boot = {}
    try:
        with open(CONFIG_PATH, "r", encoding="utf-8") as _bf:
            _raw_boot = json.load(_bf)
    except Exception:
        pass
    _wm = _raw_boot.get("app", {}).get("window_mode", "normal")

    if _wm == "fullscreen":
        page.window.full_screen = True
    else:
        page.window.width = 1320
        page.window.height = 800

    page.padding = 0
    page.spacing = 0
    page.theme_mode = ft.ThemeMode.DARK
    page.theme = ft.Theme(color_scheme_seed=ft.Colors.BLUE_GREY)

    service = ConfigService(config_path=CONFIG_PATH)
    config = service.load()
    engine = _StreamEngine()
    available_mods = NeuralManager.list_available()
    ev_loop = asyncio.get_event_loop()

    saved_snapshot: dict = _ui_snapshot_from_config(config)
    running_snapshot: dict | None = None
    _paused: bool = False

    file_picker = ft.FilePicker()
    page.services.append(file_picker)

    # ── camera panel ──────────────────────────────────────────────

    cam_dd = ft.Dropdown(
        label="Камера",
        width=_CTRL_W,
        dense=True,
        options=[],
        on_select=lambda e: _on_any_change(),
    )

    cam_scan_status = ft.Text("", size=11, color=ft.Colors.WHITE_38)

    async def on_scan_cameras(e) -> None:
        """Обновляет список камер без блокировки интерфейса."""
        cam_scan_status.value = "Сканирование..."
        cam_scan_status.color = ft.Colors.YELLOW_300
        scan_btn.disabled = True
        page.update()
        found = await ev_loop.run_in_executor(None, _scan_cameras)
        cam_dd.options.clear()
        if found:
            for idx, w, h in found:
                cam_dd.options.append(
                    ft.dropdown.Option(str(idx), f"Камера {idx}  ({w}×{h})")
                )
            cam_dd.value = str(found[0][0])
            cam_scan_status.value = f"Найдено: {len(found)}"
            cam_scan_status.color = ft.Colors.GREEN_300
        else:
            cam_scan_status.value = "Камеры не найдены"
            cam_scan_status.color = ft.Colors.RED_300
        scan_btn.disabled = False
        page.update()

    _preview_running = False

    async def on_cam_preview(e) -> None:
        """Показывает предпросмотр выбранной камеры."""
        nonlocal _preview_running
        if not cam_dd.value:
            return
        idx = int(cam_dd.value)

        cap = cv2.VideoCapture(idx)
        if not cap.isOpened():
            cap.release()
            cam_scan_status.value = "Не удалось открыть камеру"
            cam_scan_status.color = ft.Colors.RED_300
            page.update()
            return

        _preview_running = True
        preview_img = ft.Image(
            src="data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNkYAAAAAYAAjCB0C8AAAAASUVORK5CYII=",
            fit=ft.BoxFit.CONTAIN, width=640, gapless_playback=True,
        )

        def on_close(_) -> None:
            """Завершает цикл предпросмотра."""
            nonlocal _preview_running
            _preview_running = False

        dlg = ft.AlertDialog(
            title=ft.Text(f"Превью — Камера {idx}"),
            content=ft.Container(content=preview_img, width=640, height=480),
            actions=[ft.Button(content=ft.Text("Закрыть"), on_click=on_close)],
            on_dismiss=on_close,
        )
        page.show_dialog(dlg)
        page.update()

        def _read_cam_frame() -> str | None:
            """Кодирует кадр предпросмотра в JPEG."""
            ok, frame = cap.read()
            if not ok or frame is None:
                return None
            ok2, buf = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, 75])
            return base64.b64encode(buf).decode("ascii") if ok2 else None

        try:
            while _preview_running:
                b64 = await ev_loop.run_in_executor(None, _read_cam_frame)
                if b64 is None or not _preview_running:
                    break
                preview_img.src = f"data:image/jpeg;base64,{b64}"
                page.update()
                await asyncio.sleep(1.0 / 20)
        except asyncio.CancelledError:
            pass
        finally:
            cap.release()
            _preview_running = False
            try:
                page.pop_dialog()
            except Exception:
                pass
            page.update()

    scan_btn = ft.Button(
        content=ft.Text("Поиск камер"), icon=ft.Icons.SEARCH,
        on_click=on_scan_cameras, width=_CTRL_W, height=36,
    )
    preview_btn = ft.Button(
        content=ft.Text("Превью"), icon=ft.Icons.VISIBILITY,
        on_click=on_cam_preview, width=_CTRL_W, height=36,
    )
    cam_panel = ft.Column(
        controls=[scan_btn, cam_dd, preview_btn, cam_scan_status],
        spacing=8, visible=config.source.type == "camera",
    )

    # ── file panel ────────────────────────────────────────────────

    file_info_text = ft.Text("", size=11, color=ft.Colors.WHITE_38)

    async def _update_file_info(path: str) -> None:
        """Показывает метаданные выбранной записи.

        Args:
            path: Путь к записи.
        """
        info = await ev_loop.run_in_executor(None, _probe_video, path)
        if info:
            file_info_text.value = (
                f"{info['w']}×{info['h']}  •  {info['fps']} fps  •  "
                f"{info['frames']} кадров  •  {info['dur']} сек"
            )
        else:
            file_info_text.value = "Файл не найден или повреждён" if path.strip() else ""
        page.update()

    file_path_tf = ft.TextField(
        label="Путь к видеофайлу", value=config.source.file.path,
        width=_CTRL_W - 40, dense=True,
        on_change=lambda e: _on_file_path_change(),
    )

    async def on_browse(e) -> None:
        """Открывает диалог выбора видеозаписи."""
        result = await file_picker.pick_files(
            dialog_title="Выберите видеофайл",
            file_type=ft.FilePickerFileType.VIDEO, allow_multiple=False,
        )
        if result and len(result) > 0:
            chosen = result[0].path
            if chosen:
                file_path_tf.value = chosen
                page.update()
                await _update_file_info(chosen)
                _on_any_change()

    browse_btn = ft.IconButton(icon=ft.Icons.FOLDER_OPEN, tooltip="Обзор...", on_click=on_browse)
    file_path_row = ft.Row(
        controls=[file_path_tf, browse_btn], spacing=4,
        vertical_alignment=ft.CrossAxisAlignment.CENTER,
    )
    loop_cb = ft.Checkbox(
        label="Зациклить воспроизведение", value=config.source.file.loop,
        on_change=lambda e: _on_any_change(),
    )
    file_panel = ft.Column(
        controls=[file_path_row, loop_cb, file_info_text],
        spacing=8, visible=config.source.type == "file",
    )

    # ── source toggle ─────────────────────────────────────────────

    def on_source_switch(e) -> None:
        """Переключает панели камеры и файла."""
        is_cam = "camera" in source_toggle.selected
        cam_panel.visible = is_cam
        file_panel.visible = not is_cam
        page.update()
        _on_any_change()

    source_toggle = ft.SegmentedButton(
        segments=[
            ft.Segment(value="camera", label=ft.Text("Камера"), icon=ft.Icon(ft.Icons.VIDEOCAM)),
            ft.Segment(value="file", label=ft.Text("Видеофайл"), icon=ft.Icon(ft.Icons.VIDEO_FILE)),
        ],
        selected=["camera"] if config.source.type == "camera" else ["file"],
        allow_empty_selection=False, allow_multiple_selection=False,
        on_change=on_source_switch, show_selected_icon=False, width=_CTRL_W,
    )

    # ── neural mods ───────────────────────────────────────────────

    MOD_META: dict[str, dict] = {
        "__hud_info": {
            "title": "HUD Info",
            "desc": "Отображение технической информации поверх кадра (FPS, разрешение и т.д.)",
            "deps": [],
            "required": False,
        },
        "__particle_centers": {
            "title": "Детектор кристаллов",
            "desc": "Основной мод. Обнаружение элементов, трекинг, определение стороны (верх/низ)",
            "deps": [],
            "required": True,
        },
        "__particle_centers_pin": {
            "title": "Фиксация (ПИН)",
            "desc": "Закрепление и отслеживание выбранного элемента с визуальным выделением",
            "deps": ["__particle_centers"],
            "required": False,
        },
        "__particle_centers_grid": {
            "title": "Координатная сетка",
            "desc": "Сетка мировых координат и подписи позиций элементов (мм)",
            "deps": ["__particle_centers"],
            "required": False,
        },
        "__particle_centers_nearest": {
            "title": "Ближайший элемент",
            "desc": "Выделение ближайшего «верхнего» кристалла, линия от центра, координаты и угол",
            "deps": ["__particle_centers", "__particle_centers_grid"],
            "required": False,
        },
        "__particle_centers_movement": {
            "title": "Движение / Манипулятор",
            "desc": "Визуализация позиции вакуумной трубки и данные для управления манипулятором PiBot",
            "deps": ["__particle_centers", "__particle_centers_nearest"],
            "required": False,
        },
    }

    mod_checks: dict[str, ft.Checkbox] = {}
    active_set = set(config.neural.mods)
    for mod_name in available_mods:
        mod_checks[mod_name] = ft.Checkbox(
            label=mod_name.lstrip("_"), value=mod_name in active_set,
            on_change=lambda e: _on_any_change(),
        )

    # ── status bar ────────────────────────────────────────────────

    status_fps = ft.Text("FPS: --", size=12, color=ft.Colors.WHITE_70)
    status_source = ft.Text("Источник: --", size=12, color=ft.Colors.WHITE_70)
    status_mods = ft.Text("Моды: --", size=12, color=ft.Colors.WHITE_70)
    status_state = ft.Text("Остановлен", size=12, color=ft.Colors.ORANGE_300)

    # ── video area ────────────────────────────────────────────────

    video_image = ft.Image(
        src="data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNkYAAAAAYAAjCB0C8AAAAASUVORK5CYII=",
        fit=ft.BoxFit.CONTAIN, gapless_playback=True, expand=True,
    )
    video_placeholder = ft.Container(
        content=ft.Column(
            controls=[
                ft.Icon(ft.Icons.VIDEOCAM_OFF, size=64, color=ft.Colors.WHITE_24),
                ft.Text("Нажмите «Старт» для запуска видеопотока",
                         size=16, color=ft.Colors.WHITE_38, text_align=ft.TextAlign.CENTER),
                ft.Text("Источник видео настраивается в ⚙ Настройки",
                         size=12, color=ft.Colors.WHITE_24, text_align=ft.TextAlign.CENTER),
            ],
            alignment=ft.MainAxisAlignment.CENTER,
            horizontal_alignment=ft.CrossAxisAlignment.CENTER, spacing=12,
        ),
        alignment=ft.Alignment.CENTER, expand=True,
    )

    _vid_scale: float = 1.0

    video_frame = ft.Container(
        content=video_image,
        border_radius=10,
        border=ft.Border.all(1, ft.Colors.WHITE_10),
        clip_behavior=ft.ClipBehavior.ANTI_ALIAS, expand=True,
        bgcolor=ft.Colors.with_opacity(0.15, ft.Colors.WHITE), visible=False,
    )

    _scale_text = ft.Text(
        "100%", size=11, color=ft.Colors.WHITE_54,
        text_align=ft.TextAlign.CENTER,
    )

    def _on_scale_click(e) -> None:
        """Возвращает масштаб просмотра к 100 %."""
        nonlocal _vid_scale
        _vid_scale = 1.0
        _apply_video_scale()
        page.update()

    def _on_scale_double_click(e) -> None:
        """Открывает ввод масштаба в процентах."""
        field = ft.TextField(
            value=str(int(_vid_scale * 100)), width=80, text_size=13,
            dense=True, autofocus=True, text_align=ft.TextAlign.CENTER,
            suffix=ft.Text("%", size=12, color=ft.Colors.WHITE_38),
            keyboard_type=ft.KeyboardType.NUMBER,
        )

        def _apply(_) -> None:
            """Ограничивает введённый масштаб диапазоном 20–400 %."""
            nonlocal _vid_scale
            try:
                val = int(field.value.replace("%", "").strip())
                _vid_scale = max(0.2, min(4.0, val / 100.0))
            except (ValueError, TypeError):
                pass
            page.pop_dialog()
            _apply_video_scale()
            page.update()

        dlg = ft.AlertDialog(
            title=ft.Text("Масштаб видео", size=14, weight=ft.FontWeight.W_600),
            content=ft.Row(
                controls=[field],
                alignment=ft.MainAxisAlignment.CENTER,
                tight=True,
            ),
            actions=[
                ft.Button(content=ft.Text("OK"), on_click=_apply),
                ft.OutlinedButton(
                    content=ft.Text("Отмена"),
                    on_click=lambda _: (page.pop_dialog(), page.update()),
                ),
            ],
            actions_alignment=ft.MainAxisAlignment.END,
        )
        field.on_submit = _apply
        page.show_dialog(dlg)
        page.update()

    scale_click_detector = ft.GestureDetector(
        content=ft.Container(
            content=_scale_text,
            padding=ft.Padding.symmetric(horizontal=6, vertical=4),
            border_radius=4,
        ),
        on_tap=_on_scale_click,
        on_double_tap=_on_scale_double_click,
        mouse_cursor=ft.MouseCursor.CLICK,
    )

    def _apply_video_scale() -> None:
        """Изменяет размер отображаемого видео без пересчёта координат."""
        pct = int(round(_vid_scale * 100))
        _scale_text.value = f"{pct}%"
        if _vid_scale == 1.0:
            video_frame.expand = True
            video_frame.width = None
            video_frame.height = None
            _scale_text.color = ft.Colors.WHITE_38
        else:
            src_w = engine.last_frame_w if engine.last_frame_w else 640
            src_h = engine.last_frame_h if engine.last_frame_h else 480
            video_frame.expand = False
            video_frame.width = max(160, src_w * _vid_scale)
            video_frame.height = max(120, src_h * _vid_scale)
            _scale_text.color = ft.Colors.BLUE_200
        _save_scale_to_config()

    def _video_res_key() -> str:
        """Формирует ключ настроек по разрешению кадра."""
        w = engine.last_frame_w
        h = engine.last_frame_h
        return f"{w}x{h}" if w and h else ""

    _last_saved_scale: float = 1.0

    def _save_scale_to_config() -> None:
        """Сохраняет масштаб текущего разрешения."""
        nonlocal _last_saved_scale
        key = _video_res_key()
        if not key:
            return
        rounded = round(_vid_scale, 2)
        if rounded == _last_saved_scale:
            return
        _last_saved_scale = rounded
        try:
            raw = {}
            with open(CONFIG_PATH, "r", encoding="utf-8") as fp:
                raw = json.load(fp)
            raw.setdefault("app", {}).setdefault("video_scales", {})[key] = rounded
            with open(CONFIG_PATH, "w", encoding="utf-8") as fp:
                json.dump(raw, fp, ensure_ascii=False, indent=2)
                fp.write("\n")
        except Exception:
            pass

    def _load_scale_from_config() -> None:
        """Восстанавливает масштаб для текущего разрешения."""
        nonlocal _vid_scale
        key = _video_res_key()
        if not key:
            return
        try:
            saved = _raw_boot.get("app", {}).get("video_scales", {}).get(key)
            if saved is not None:
                _vid_scale = max(0.2, min(4.0, float(saved)))
                _apply_video_scale()
        except Exception:
            pass

    def _on_video_scroll(e) -> None:
        """Меняет масштаб по прокрутке."""
        nonlocal _vid_scale
        dy = e.scroll_delta.y if hasattr(e, "scroll_delta") else 0
        if dy < 0:
            _vid_scale = min(4.0, round(_vid_scale + 0.1, 2))
        elif dy > 0:
            _vid_scale = max(0.2, round(_vid_scale - 0.1, 2))
        _apply_video_scale()
        page.update()

    video_scroll_detector = ft.GestureDetector(
        content=video_frame,
        on_scroll=_on_video_scroll,
        visible=False,
    )

    def _zoom_in(e=None) -> None:
        """Увеличивает изображение на один шаг."""
        nonlocal _vid_scale
        _vid_scale = min(4.0, round(_vid_scale + 0.25, 2))
        _apply_video_scale()
        page.update()

    def _zoom_out(e=None) -> None:
        """Уменьшает изображение на один шаг."""
        nonlocal _vid_scale
        _vid_scale = max(0.2, round(_vid_scale - 0.25, 2))
        _apply_video_scale()
        page.update()

    def _reset_video_size(e=None) -> None:
        """Восстанавливает исходные размеры области видео."""
        nonlocal _vid_scale
        _vid_scale = 1.0
        _apply_video_scale()
        page.update()

    zoom_out_btn = ft.IconButton(
        icon=ft.Icons.REMOVE, tooltip="Уменьшить",
        icon_color=ft.Colors.WHITE_54, icon_size=16,
        style=ft.ButtonStyle(padding=ft.Padding.all(4)),
        on_click=_zoom_out, visible=False,
    )
    zoom_in_btn = ft.IconButton(
        icon=ft.Icons.ADD, tooltip="Увеличить",
        icon_color=ft.Colors.WHITE_54, icon_size=16,
        style=ft.ButtonStyle(padding=ft.Padding.all(4)),
        on_click=_zoom_in, visible=False,
    )
    reset_size_btn = ft.IconButton(
        icon=ft.Icons.FIT_SCREEN, tooltip="Сбросить масштаб (100%)",
        icon_color=ft.Colors.WHITE_38, icon_size=16,
        style=ft.ButtonStyle(padding=ft.Padding.all(4)),
        on_click=_reset_video_size, visible=False,
    )
    zoom_group = ft.Container(
        content=ft.Row(
            controls=[zoom_out_btn, scale_click_detector, zoom_in_btn, reset_size_btn],
            spacing=0,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
            tight=True,
        ),
        border_radius=6,
        bgcolor=ft.Colors.with_opacity(0.08, ft.Colors.WHITE),
        padding=ft.Padding.symmetric(horizontal=2),
        visible=False,
    )

    video_stack = ft.Stack(controls=[video_placeholder, video_scroll_detector], expand=True)

    # ── video toolbar (pause / capture) ───────────────────────────

    def on_pause(e) -> None:
        """Приостанавливает или возобновляет отображение кадров."""
        nonlocal _paused
        _paused = not _paused
        if _paused:
            pause_btn.icon = ft.Icons.PLAY_ARROW
            pause_btn.tooltip = "Продолжить"
            status_state.value = "Пауза"
            status_state.color = ft.Colors.YELLOW_300
        else:
            pause_btn.icon = ft.Icons.PAUSE
            pause_btn.tooltip = "Пауза"
            status_state.value = "Воспроизведение"
            status_state.color = ft.Colors.GREEN_300
        page.update()

    pause_btn = ft.IconButton(
        icon=ft.Icons.PAUSE, tooltip="Пауза",
        icon_color=ft.Colors.WHITE, icon_size=28, visible=False,
        on_click=on_pause,
    )

    # ── capture dialog ───────────────────────────────────────────

    def _build_data_row(icon: str, label: str, value: str) -> ft.Row:
        """Собирает строку параметров снимка.

        Args:
            icon: Значок элемента.
            label: Отображаемая подпись.
            value: Исходное значение.
        """
        return ft.Row(
            controls=[
                ft.Icon(icon, size=16, color=ft.Colors.BLUE_200),
                ft.Text(label, size=12, color=ft.Colors.WHITE_54, width=100),
                ft.Text(value, size=12, color=ft.Colors.WHITE, selectable=True),
            ],
            spacing=8,
        )

    def on_capture(e) -> None:
        """Открывает снимок кадра с данными о цели и лупой."""
        nonlocal _paused
        _paused = True
        pause_btn.icon = ft.Icons.PLAY_ARROW
        pause_btn.tooltip = "Продолжить"
        status_state.value = "Захват"
        status_state.color = ft.Colors.AMBER_300

        b64 = engine.last_b64
        shared = copy.deepcopy(engine.last_shared)
        nearest = shared.get("particle_nearest")

        raw_bytes = base64.b64decode(b64) if b64 else None
        src_img = None
        if raw_bytes is not None:
            arr = np.frombuffer(raw_bytes, dtype=np.uint8)
            src_img = cv2.imdecode(arr, cv2.IMREAD_COLOR)

        IMG_W, IMG_H = 540, 400
        _lens_d = [150]
        _mag_power = [3.0]
        _last_lens_cell = [-1, -1]
        _THROTTLE_PX = 4

        def _build_lens_mask(d: int) -> np.ndarray:
            """Строит круговую маску лупы.

            Args:
                d: Диаметр лупы в пикселях.
            """
            m = np.zeros((d, d), dtype=np.uint8)
            cv2.circle(m, (d // 2, d // 2), d // 2, 255, -1)
            return m

        _lens_mask_arr = [_build_lens_mask(_lens_d[0])]

        cap_img = ft.Image(
            src=f"data:image/jpeg;base64,{b64}" if b64 else "",
            fit=ft.BoxFit.CONTAIN,
            width=IMG_W, height=IMG_H,
        )

        _EMPTY_PNG = "data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAAC0lEQVQI12NgAAIABQABNjN9GQAAAAlwSFlzAAAWJQAAFiUBSVIk8AAAAA0lEQVQI12P4z8BQDwAEgAF/QualIQAAAABJRU5ErkJggg=="
        D0 = _lens_d[0]
        lens_img = ft.Image(src=_EMPTY_PNG, width=D0, height=D0, visible=False, border_radius=D0 // 2)
        lens_ring = ft.Container(
            content=lens_img, width=D0, height=D0,
            border_radius=D0 // 2, visible=False,
            border=ft.Border.all(2, ft.Colors.BLUE_200),
            clip_behavior=ft.ClipBehavior.ANTI_ALIAS,
            shadow=[ft.BoxShadow(blur_radius=10, color=ft.Colors.with_opacity(0.5, ft.Colors.BLACK))],
        )

        crosshair_h = ft.Container(width=12, height=1, bgcolor=ft.Colors.with_opacity(0.5, ft.Colors.BLUE_200))
        crosshair_v = ft.Container(width=1, height=12, bgcolor=ft.Colors.with_opacity(0.5, ft.Colors.BLUE_200))
        crosshair = ft.Container(
            content=ft.Stack(controls=[
                ft.Container(content=crosshair_h, alignment=ft.Alignment.CENTER),
                ft.Container(content=crosshair_v, alignment=ft.Alignment.CENTER),
            ], width=12, height=12),
            width=12, height=12, visible=False,
        )

        img_stack = ft.Stack(
            controls=[cap_img, lens_ring, crosshair],
            width=IMG_W, height=IMG_H,
            clip_behavior=ft.ClipBehavior.HARD_EDGE,
        )

        def _resize_lens(d: int) -> None:
            """Обновляет диаметр и маску лупы.

            Args:
                d: Диаметр лупы в пикселях.
            """
            _lens_d[0] = d
            _lens_mask_arr[0] = _build_lens_mask(d)
            lens_img.width = d
            lens_img.height = d
            lens_img.border_radius = d // 2
            lens_ring.width = d
            lens_ring.height = d
            lens_ring.border_radius = d // 2

        def _render_lens(lx: float, ly: float, force: bool = False) -> None:
            """Вырезает и увеличивает область под указателем.

            Args:
                lx: Горизонтальная координата указателя.
                ly: Вертикальная координата указателя.
                force: Принудительно обновить изображение.
            """
            if src_img is None:
                return
            ix, iy = int(lx), int(ly)
            if not force:
                if abs(ix - _last_lens_cell[0]) < _THROTTLE_PX and abs(iy - _last_lens_cell[1]) < _THROTTLE_PX:
                    return
            _last_lens_cell[0] = ix
            _last_lens_cell[1] = iy

            d = _lens_d[0]
            ih, iw = src_img.shape[:2]
            sx = lx / IMG_W * iw
            sy = ly / IMG_H * ih
            mag = _mag_power[0]
            r = int((d / 2) / mag * (iw / IMG_W))
            x1, y1 = max(0, int(sx - r)), max(0, int(sy - r))
            x2, y2 = min(iw, int(sx + r)), min(ih, int(sy + r))
            if x2 <= x1 or y2 <= y1:
                return
            crop = src_img[y1:y2, x1:x2]
            zoomed = cv2.resize(crop, (d, d), interpolation=cv2.INTER_LINEAR)
            zoomed_rgba = cv2.cvtColor(zoomed, cv2.COLOR_BGR2BGRA)
            zoomed_rgba[:, :, 3] = _lens_mask_arr[0]
            _, buf = cv2.imencode(".png", zoomed_rgba)
            lens_img.src = f"data:image/png;base64,{base64.b64encode(buf).decode()}"

            half = d // 2
            lens_ring.left = lx - half
            lens_ring.top = ly - half
            lens_ring.visible = True
            lens_img.visible = True

            crosshair.left = lx - 6
            crosshair.top = ly - 6
            crosshair.visible = True

        def on_hover(e) -> None:
            """Переносит лупу к указателю."""
            _render_lens(e.local_position.x, e.local_position.y)
            page.update()

        def on_exit(e) -> None:
            """Скрывает лупу при выходе за границы кадра."""
            lens_ring.visible = False
            lens_img.visible = False
            crosshair.visible = False
            _last_lens_cell[0] = -1
            _last_lens_cell[1] = -1
            page.update()

        gesture = ft.GestureDetector(
            content=img_stack,
            on_hover=on_hover,
            on_exit=on_exit,
            mouse_cursor=ft.MouseCursor.NONE,
        )

        img_container = ft.Container(
            content=gesture,
            width=IMG_W, height=IMG_H,
            border_radius=8,
            border=ft.Border.all(1, ft.Colors.WHITE_10),
            bgcolor=ft.Colors.BLACK,
            clip_behavior=ft.ClipBehavior.HARD_EDGE,
        )

        size_val = ft.Text(f"{_lens_d[0]} px", size=11, color=ft.Colors.WHITE_54, width=48)
        zoom_val = ft.Text(f"{_mag_power[0]:.1f}×", size=11, color=ft.Colors.WHITE_54, width=36)

        def _on_size(e) -> None:
            """Меняет диаметр лупы по ползунку."""
            d = int(e.control.value)
            _resize_lens(d)
            size_val.value = f"{d} px"
            _last_lens_cell[0] = -1
            page.update()

        def _on_zoom(e) -> None:
            """Меняет кратность увеличения лупы."""
            _mag_power[0] = round(e.control.value, 1)
            zoom_val.value = f"{_mag_power[0]:.1f}×"
            _last_lens_cell[0] = -1
            page.update()

        lens_controls = ft.Container(
            content=ft.Row(
                controls=[
                    ft.Icon(ft.Icons.CIRCLE_OUTLINED, size=14, color=ft.Colors.WHITE_38),
                    ft.Text("Размер", size=11, color=ft.Colors.WHITE_54, width=48),
                    ft.Slider(min=80, max=280, value=_lens_d[0], divisions=20,
                              on_change=_on_size, expand=True),
                    size_val,
                    ft.VerticalDivider(width=1, color=ft.Colors.WHITE_10),
                    ft.Icon(ft.Icons.ZOOM_IN, size=14, color=ft.Colors.WHITE_38),
                    ft.Text("Оптика", size=11, color=ft.Colors.WHITE_54, width=48),
                    ft.Slider(min=1.5, max=8.0, value=_mag_power[0], divisions=13,
                              on_change=_on_zoom, expand=True),
                    zoom_val,
                ],
                spacing=4,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            ),
            padding=ft.Padding.symmetric(horizontal=8, vertical=2),
            border_radius=6,
            bgcolor=ft.Colors.with_opacity(0.04, ft.Colors.WHITE),
            border=ft.Border.all(1, ft.Colors.WHITE_10),
        )

        if nearest:
            u = nearest.get("unit", "mm")
            data_rows = ft.Column(controls=[
                _build_data_row(ft.Icons.PLACE, "Координаты",
                                f"X: {nearest.get('x', 0):+.2f}   Y: {nearest.get('y', 0):+.2f} {u}"),
                _build_data_row(ft.Icons.STRAIGHTEN, "Расстояние",
                                f"{nearest.get('dist', 0):.2f} {u}  ({nearest.get('dist_px', 0):.0f} px)"),
                _build_data_row(ft.Icons.EXPLORE, "Направление",
                                f"{nearest.get('bearing_deg', 0):+.1f}°"),
                _build_data_row(ft.Icons.ROTATE_RIGHT, "Наклон",
                                f"{nearest.get('angle', 0):.1f}°"),
                _build_data_row(ft.Icons.ASPECT_RATIO, "Размер",
                                f"{nearest.get('w', 0):.2f} × {nearest.get('h', 0):.2f} {u}"),
                _build_data_row(ft.Icons.TAG, "Трек ID",
                                str(nearest.get("tid", "?"))),
                _build_data_row(ft.Icons.FLIP, "Сторона",
                                str(nearest.get("side", "?"))),
            ], spacing=6)
        else:
            data_rows = ft.Text(
                "Данные отсутствуют — мод particle_centers_nearest не активен",
                size=12, color=ft.Colors.WHITE_38, italic=True,
            )

        def _close_capture(_) -> None:
            """Закрывает снимок и возвращает показ видео."""
            nonlocal _paused
            _paused = False
            pause_btn.icon = ft.Icons.PAUSE
            pause_btn.tooltip = "Пауза"
            status_state.value = "Воспроизведение"
            status_state.color = ft.Colors.GREEN_300
            page.pop_dialog()
            page.update()

        data_section = ft.Container(
            content=ft.Column(controls=[
                ft.Row(controls=[
                    ft.Icon(ft.Icons.ANALYTICS, size=18, color=ft.Colors.BLUE_200),
                    ft.Text("Данные ближайшего элемента", size=14, weight=ft.FontWeight.BOLD),
                ], spacing=8),
                ft.Divider(height=6, color=ft.Colors.WHITE_10),
                data_rows,
            ], spacing=4),
            padding=ft.Padding.all(12),
            border_radius=8,
            bgcolor=ft.Colors.with_opacity(0.04, ft.Colors.WHITE),
            border=ft.Border.all(1, ft.Colors.WHITE_10),
        )

        dlg_content = ft.Column(
            controls=[img_container, lens_controls, ft.Container(height=4), data_section],
            spacing=4, scroll=ft.ScrollMode.AUTO, tight=True, width=IMG_W + 40,
        )

        dlg = ft.AlertDialog(
            modal=True,
            title=ft.Row(controls=[
                ft.Icon(ft.Icons.CAMERA_ALT, color=ft.Colors.BLUE_200),
                ft.Text("Захват кадра", weight=ft.FontWeight.BOLD),
            ], spacing=8),
            content=dlg_content,
            actions=[ft.Button(content=ft.Text("Закрыть"), icon=ft.Icons.CLOSE, on_click=_close_capture)],
            actions_alignment=ft.MainAxisAlignment.END,
        )
        page.show_dialog(dlg)
        page.update()

    capture_btn = ft.IconButton(
        icon=ft.Icons.CAMERA_ALT, tooltip="Захват",
        icon_color=ft.Colors.WHITE_70, icon_size=28, visible=False,
        on_click=on_capture,
    )

    # ── pin button ─────────────────────────────────────────────────

    def on_pin(e) -> None:
        """Закрепляет ближайший трек или снимает закрепление."""
        if engine.pin_tid is not None:
            engine.pin_tid = None
            pin_btn.icon_color = ft.Colors.WHITE_70
            pin_btn.tooltip = "Закрепить элемент (ПИН)"
        else:
            nearest = engine.last_shared.get("particle_nearest")
            if nearest and nearest.get("tid"):
                engine.pin_tid = nearest["tid"]
                pin_btn.icon_color = ft.Colors.YELLOW_400
                pin_btn.tooltip = f"Открепить ПИН #{nearest['tid']}"
        page.update()

    pin_btn = ft.IconButton(
        icon=ft.Icons.PUSH_PIN, tooltip="Закрепить элемент (ПИН)",
        icon_color=ft.Colors.WHITE_70, icon_size=28, visible=False,
        on_click=on_pin,
    )

    # ── transform controller ──────────────────────────────────────

    slider_x_val = ft.Text("0°", size=11, color=ft.Colors.WHITE_54, width=36)
    slider_y_val = ft.Text("0°", size=11, color=ft.Colors.WHITE_54, width=36)
    slider_z_val = ft.Text("0°", size=11, color=ft.Colors.WHITE_54, width=36)

    def _on_slider_x(e) -> None:
        """Обновляет наклон изображения по X."""
        engine.transform_angles[0] = round(e.control.value, 1)
        slider_x_val.value = f"{e.control.value:.0f}°"
        page.update()

    def _on_slider_y(e) -> None:
        """Обновляет наклон изображения по Y."""
        engine.transform_angles[1] = round(e.control.value, 1)
        slider_y_val.value = f"{e.control.value:.0f}°"
        page.update()

    def _on_slider_z(e) -> None:
        """Меняет угол поворота кадра в плоскости."""
        engine.transform_angles[2] = round(e.control.value, 1)
        slider_z_val.value = f"{e.control.value:.0f}°"
        page.update()

    slider_x = ft.Slider(min=-45, max=45, value=0, divisions=18, on_change=_on_slider_x, expand=True)
    slider_y = ft.Slider(min=-45, max=45, value=0, divisions=18, on_change=_on_slider_y, expand=True)
    slider_z = ft.Slider(min=-180, max=180, value=0, divisions=72, on_change=_on_slider_z, expand=True)

    transform_mode_toggle = ft.SegmentedButton(
        selected=["before"],
        segments=[
            ft.Segment(value="before", label=ft.Text("До нейронки", size=11)),
            ft.Segment(value="after", label=ft.Text("После нейронки", size=11)),
        ],
        on_change=lambda e: setattr(engine, "transform_before_neural", "before" in e.control.selected),
    )

    def _reset_transform(e) -> None:
        """Сбрасывает три угла преобразования."""
        engine.transform_angles[:] = [0.0, 0.0, 0.0]
        slider_x.value = 0
        slider_y.value = 0
        slider_z.value = 0
        slider_x_val.value = "0°"
        slider_y_val.value = "0°"
        slider_z_val.value = "0°"
        page.update()

    def _make_axis_row(label: str, slider, val_text) -> ft.Row:
        """Создаёт строку управления углом.

        Args:
            label: Отображаемая подпись.
            slider: Ползунок угла.
            val_text: Поле текущего угла.
        """
        return ft.Row(
            controls=[
                ft.Text(label, size=11, color=ft.Colors.WHITE_54, width=16),
                slider,
                val_text,
            ],
            spacing=4,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        )

    transform_panel = ft.Container(
        content=ft.Column(controls=[
            ft.Row(controls=[
                ft.Icon(ft.Icons.THREED_ROTATION, size=16, color=ft.Colors.BLUE_200),
                ft.Text("Трансформация кадра", size=12, weight=ft.FontWeight.W_600),
                ft.Container(expand=True),
                ft.IconButton(icon=ft.Icons.RESTART_ALT, tooltip="Сброс",
                              icon_size=18, icon_color=ft.Colors.WHITE_38,
                              on_click=_reset_transform),
            ], spacing=4, vertical_alignment=ft.CrossAxisAlignment.CENTER),
            _make_axis_row("X", slider_x, slider_x_val),
            _make_axis_row("Y", slider_y, slider_y_val),
            _make_axis_row("Z", slider_z, slider_z_val),
            transform_mode_toggle,
        ], spacing=2, tight=True),
        padding=ft.Padding.symmetric(horizontal=12, vertical=8),
        border_radius=8,
        bgcolor=ft.Colors.with_opacity(0.6, ft.Colors.BLACK),
        border=ft.Border.all(1, ft.Colors.WHITE_10),
        visible=False,
    )

    def on_toggle_transform(e) -> None:
        """Показывает или скрывает коррекцию изображения."""
        transform_panel.visible = not transform_panel.visible
        if transform_panel.visible:
            transform_btn_wrap.bgcolor = ft.Colors.with_opacity(0.25, ft.Colors.BLUE_200)
            transform_btn.icon_color = ft.Colors.BLUE_200
        else:
            transform_btn_wrap.bgcolor = ft.Colors.TRANSPARENT
            transform_btn.icon_color = ft.Colors.WHITE_70
        page.update()

    transform_btn = ft.IconButton(
        icon=ft.Icons.THREED_ROTATION, tooltip="Трансформация кадра",
        icon_color=ft.Colors.WHITE_70, icon_size=28, visible=False,
        on_click=on_toggle_transform,
    )

    transform_btn_wrap = ft.Container(
        content=transform_btn,
        border_radius=8,
        bgcolor=ft.Colors.TRANSPARENT,
        padding=ft.Padding.all(0),
    )

    # PiBot — X/Z образуют плоскость стола, Y управляет захватом.
    motion = Motion(_raw_boot["movement"])
    cancelled = Event()
    busy = False
    last_motion = 0.0
    mode_label = ft.Text("Симулятор" if motion.simulate else "PiBot · USB", size=12)
    unlock = ft.Checkbox(label="Разрешаю $X", visible=not motion.simulate, value=False)
    _jog_step = [1.0]

    _JOG_STEPS = [0.01, 0.1, 1.0, 10.0]

    mach_appbar_icon = ft.Icon(ft.Icons.CIRCLE, size=10, color=ft.Colors.RED_400,
                               tooltip="Манипулятор: отключён")

    mach_dro_x = ft.Text("X: --", size=12, color=ft.Colors.WHITE_70, selectable=True, width=100)
    mach_dro_y = ft.Text("Y: --", size=12, color=ft.Colors.WHITE_70, selectable=True, width=100)
    mach_dro_z = ft.Text("Z: --", size=12, color=ft.Colors.WHITE_70, selectable=True, width=100)
    mach_dro_a = ft.Text("A: --", size=12, color=ft.Colors.WHITE_70, selectable=True, width=100)

    mach_log_text = ft.Text("", size=11, color=ft.Colors.WHITE_38, max_lines=2)

    def _update_dro_display(pos: dict | None) -> None:
        """Обновляет показания четырёх осей или очищает их.

        Args:
            pos: Снимок MPos или None при отключении.
        """
        if pos is None:
            mach_dro_x.value = "X: --"
            mach_dro_y.value = "Y: --"
            mach_dro_z.value = "Z: --"
            mach_dro_a.value = "A: --"
        else:
            mach_dro_x.value = f"X: {pos['x']:.3f}"
            mach_dro_y.value = f"Y: {pos['y']:.3f}"
            mach_dro_z.value = f"Z: {pos['z']:.3f}"
            mach_dro_a.value = f"A: {pos['a']:.3f}"

    def _set_mach_status(state: str) -> None:
        """Отображает состояние подключения к контроллеру.

        Args:
            state: Состояние подключения.
        """
        if state == "ok":
            mach_appbar_icon.color = ft.Colors.GREEN_400
            mach_appbar_icon.tooltip = "Манипулятор: подключён"
        elif state == "busy":
            mach_appbar_icon.color = ft.Colors.YELLOW_400
            mach_appbar_icon.tooltip = "Манипулятор: подключение..."
        elif state == "warn":
            mach_appbar_icon.color = ft.Colors.ORANGE_400
            mach_appbar_icon.tooltip = "Манипулятор: остановлен"
        else:
            mach_appbar_icon.color = ft.Colors.RED_400
            mach_appbar_icon.tooltip = "Манипулятор: отключён"

    async def _operate(fn, *args, message="Готово", **kwargs):
        """Выполняет одну операцию вне потока Flet и обновляет показания.

        Args:
            fn: Вызываемая функция.
            message: Сообщение при успешном завершении.
            args: Позиционные аргументы вызова.
            kwargs: Именованные аргументы вызова.
        """
        nonlocal busy, last_motion
        if busy:
            return
        busy = True
        mach_log_text.value = "Выполняется…"
        mach_log_text.color = ft.Colors.YELLOW_300
        page.update()
        try:
            result = await asyncio.to_thread(fn, *args, **kwargs)
            if motion.session_open and not motion.connected:
                raise RuntimeError("Стоп или авария. Проверьте станок и вакуум")
            mach_log_text.value = result if isinstance(result, str) else message
            mach_log_text.color = ft.Colors.GREEN_300
        except Exception as exc:
            mach_log_text.value = str(exc)
            mach_log_text.color = ft.Colors.RED_300
        finally:
            busy = False
            last_motion = time.monotonic()
            _set_mach_status("ok" if motion.connected else "warn" if motion.session_open else "off")
            _update_dro_display(motion.position if motion.connected else None)
            _refresh_workzone_local()
            _update_grid_display()
            _cycle_progress()
            page.update()

    async def _on_mach_connect(e):
        """Подключает выбранный режим с разовым подтверждением разблокировки."""
        if not busy:
            _set_mach_status("busy")
        consent = unlock.value is True
        unlock.value = False
        await _operate(motion.connect, allow_unlock=consent,
                       message="Симулятор подключён" if motion.simulate else "Сверьте MPos и подтвердите позицию")

    async def _on_mach_disconnect(e):
        """Прерывает цикл и закрывает канал контроллера."""
        cancelled.set()
        try:
            await asyncio.to_thread(motion.disconnect)
            mach_log_text.value = "Отключено"
        except Exception as exc:
            mach_log_text.value = str(exc)
        _set_mach_status("off")
        _update_dro_display(None)
        _update_workzone_badge(None)
        page.update()

    async def _on_stop(e):
        """Передаёт запрос торможения вне очереди операций."""
        cancelled.set()
        try:
            await asyncio.to_thread(motion.stop)
            mach_log_text.value = "Стоп запрошен. Проверьте станок и вакуум"
        except Exception as exc:
            mach_log_text.value = f"Стоп не подтверждён: {exc}"
        _set_mach_status("warn")
        mach_log_text.color = ft.Colors.RED_300
        page.update()

    async def _on_mach_refresh_dro(e):
        """Запрашивает актуальные координаты и обновляет индикатор зоны."""
        await _operate(motion.get_position)

    async def _confirm_position(e):
        """Принимает подтверждение исходной позиции от оператора."""
        await _operate(motion.confirm_position, message="Позиция подтверждена")

    async def _mach_jog(axis, delta):
        """Выполняет ручной шаг с подачей из профиля.

        Args:
            axis: Ось X, Y, Z или A.
            delta: Знаковый шаг в мм или градусах.
        """
        await _operate(motion.move_relative, axis, delta, motion.config["feed_speed"])

    def _jog_handler(axis, sign):
        """Связывает кнопку направления с выбранным размером шага.

        Args:
            axis: Ось X, Y, Z или A.
            sign: Направление шага, −1 или +1.

        Returns:
            Асинхронный обработчик кнопки.
        """
        async def jog(e):
            """Считывает шаг в момент нажатия кнопки."""
            await _mach_jog(axis, sign * _jog_step[0])
        return jog

    step_label = ft.Text(f"{_jog_step[0]}",
                         size=12, weight=ft.FontWeight.W_600,
                         color=ft.Colors.BLUE_200, text_align=ft.TextAlign.CENTER, width=44)

    def _on_step_change(e) -> None:
        """Переключает величину ручного шага."""
        idx = _JOG_STEPS.index(_jog_step[0]) if _jog_step[0] in _JOG_STEPS else 2
        idx = (idx + 1) % len(_JOG_STEPS)
        _jog_step[0] = _JOG_STEPS[idx]
        step_label.value = f"{_jog_step[0]}"
        page.update()

    _DPAD = ft.ButtonStyle(padding=ft.Padding.all(0))
    _DPAD_SZ = 36

    dpad_xz = ft.Column(controls=[
        ft.Row(controls=[
            ft.Container(width=_DPAD_SZ),
            ft.IconButton(icon=ft.Icons.ARROW_DROP_UP, tooltip="Z+",
                          icon_size=22, on_click=_jog_handler("z", 1),
                          style=_DPAD, width=_DPAD_SZ, height=_DPAD_SZ),
            ft.Container(width=_DPAD_SZ),
        ], spacing=0, alignment=ft.MainAxisAlignment.CENTER, tight=True),
        ft.Row(controls=[
            ft.IconButton(icon=ft.Icons.ARROW_LEFT, tooltip="X-",
                          icon_size=22, on_click=_jog_handler("x", -1),
                          style=_DPAD, width=_DPAD_SZ, height=_DPAD_SZ),
            ft.Container(
                content=ft.GestureDetector(
                    content=ft.Container(
                        content=step_label,
                        alignment=ft.Alignment.CENTER,
                        width=_DPAD_SZ, height=_DPAD_SZ,
                        border_radius=6,
                        bgcolor=ft.Colors.with_opacity(0.08, ft.Colors.WHITE),
                    ),
                    on_tap=_on_step_change,
                    mouse_cursor=ft.MouseCursor.CLICK,
                ),
                tooltip="Шаг (клик для смены)",
            ),
            ft.IconButton(icon=ft.Icons.ARROW_RIGHT, tooltip="X+",
                          icon_size=22, on_click=_jog_handler("x", 1),
                          style=_DPAD, width=_DPAD_SZ, height=_DPAD_SZ),
        ], spacing=0, alignment=ft.MainAxisAlignment.CENTER, tight=True),
        ft.Row(controls=[
            ft.Container(width=_DPAD_SZ),
            ft.IconButton(icon=ft.Icons.ARROW_DROP_DOWN, tooltip="Z-",
                          icon_size=22, on_click=_jog_handler("z", -1),
                          style=_DPAD, width=_DPAD_SZ, height=_DPAD_SZ),
            ft.Container(width=_DPAD_SZ),
        ], spacing=0, alignment=ft.MainAxisAlignment.CENTER, tight=True),
    ], spacing=0, tight=True, horizontal_alignment=ft.CrossAxisAlignment.CENTER)

    dpad_y = ft.Column(controls=[
        ft.IconButton(icon=ft.Icons.ARROW_DROP_UP, tooltip="Y+",
                      icon_size=22, on_click=_jog_handler("y", 1),
                      style=_DPAD, width=_DPAD_SZ, height=_DPAD_SZ),
        ft.Text("Y", size=11, color=ft.Colors.WHITE_38, text_align=ft.TextAlign.CENTER, width=_DPAD_SZ),
        ft.IconButton(icon=ft.Icons.ARROW_DROP_DOWN, tooltip="Y-",
                      icon_size=22, on_click=_jog_handler("y", -1),
                      style=_DPAD, width=_DPAD_SZ, height=_DPAD_SZ),
    ], spacing=0, tight=True, horizontal_alignment=ft.CrossAxisAlignment.CENTER)

    dpad_a = ft.Column(controls=[
        ft.IconButton(icon=ft.Icons.ROTATE_LEFT, tooltip="A-",
                      icon_size=20, on_click=_jog_handler("a", -1),
                      style=_DPAD, width=_DPAD_SZ, height=_DPAD_SZ),
        ft.Text("A", size=11, color=ft.Colors.WHITE_38, text_align=ft.TextAlign.CENTER, width=_DPAD_SZ),
        ft.IconButton(icon=ft.Icons.ROTATE_RIGHT, tooltip="A+",
                      icon_size=20, on_click=_jog_handler("a", 1),
                      style=_DPAD, width=_DPAD_SZ, height=_DPAD_SZ),
    ], spacing=0, tight=True, horizontal_alignment=ft.CrossAxisAlignment.CENTER)

    jog_hint = ft.Text("← → ↑ ↓  PgUp/Dn=Y  Home/End=A",
                        size=10, color=ft.Colors.WHITE_24, italic=True)

    def _live_frame():
        """Отбрасывает недопустимые источники для движения по зрению.

        Returns:
            Контекст наблюдения или пустой словарь.
        """
        if not engine.running or _paused:
            return {}
        if not motion.simulate and (
            engine._source_type != "camera"
            or engine._source_label != str(_raw_boot["source"]["camera"]["index"])
            or engine._has_transform()
            or motion.config.get("vision_verified") is not True
        ):
            return {}
        snapshot = engine.last_shared
        if snapshot.get("_pin_request", 0) != (engine.pin_tid or 0):
            return {}
        return snapshot

    async def _on_goto_crystal(e):
        """Проверяет свежесть цели и подводит вакуумную трубку."""
        target = fresh_target(_live_frame(), last_motion)
        if target is None:
            mach_log_text.value = "Нет свежей устойчивой цели в мм"
            page.update()
            return
        await _operate(motion.move_to_crystal, target["x"], target["y"],
                       motion.config["feed_speed"])

    async def _pump_off(e):
        """Отправляет команду отключения вакуума."""
        await _operate(motion.set_pump, False, message="Команда отключения вакуума принята")

    action_row = ft.Row([
        ft.Button("СТОП · Esc", bgcolor=ft.Colors.RED_800, on_click=_on_stop),
        ft.OutlinedButton("Вакуум выкл.", on_click=_pump_off),
        ft.OutlinedButton("MPos сверена", visible=not motion.simulate, on_click=_confirm_position),
    ], wrap=True)

    # ── working zone (colba) display ──────────────────────────────

    workzone_badge = ft.Container(
        content=ft.Row(controls=[
            ft.Icon(ft.Icons.CIRCLE, size=8, color=ft.Colors.WHITE_38),
            ft.Text("Зона: --", size=10, color=ft.Colors.WHITE_54),
        ], spacing=4, tight=True, vertical_alignment=ft.CrossAxisAlignment.CENTER),
        padding=ft.Padding.symmetric(horizontal=6, vertical=2),
        border_radius=4,
        bgcolor=ft.Colors.with_opacity(0.08, ft.Colors.WHITE),
    )

    colba_text = ft.Text(
        "Колба: --", size=11, color=ft.Colors.WHITE_54, selectable=True,
    )

    def _update_colba_display() -> None:
        """Выводит центр, высоту и радиус колбы."""
        c = motion.colba
        if c["x"] is None or c["r"] is None:
            colba_text.value = "Колба: не задана"
            return
        x = c["x"] if c["x"] is not None else 0.0
        y = c["z"] if c["z"] is not None else 0.0
        r = c["r"] if c["r"] is not None else 0.0
        h = c["h"] if c["h"] is not None else 0.0
        colba_text.value = f"Колба: центр ({x:.1f}, {y:.1f})  r={r:.1f}  h={h:.1f}"

    def _update_workzone_badge(in_zone: bool | None) -> None:
        """Меняет цвет и подпись индикатора рабочей зоны.

        Args:
            in_zone: Признак нахождения в зоне или None без данных.
        """
        row = workzone_badge.content
        icon = row.controls[0]
        label = row.controls[1]
        if in_zone is None:
            icon.color = ft.Colors.WHITE_38
            label.value = "Зона: --"
            label.color = ft.Colors.WHITE_54
        elif in_zone:
            icon.color = ft.Colors.GREEN_400
            label.value = "В рабочей зоне"
            label.color = ft.Colors.GREEN_300
        else:
            icon.color = ft.Colors.ORANGE_400
            label.value = "Вне рабочей зоны"
            label.color = ft.Colors.ORANGE_300

    _update_colba_display()
    _update_workzone_badge(None)

    def _refresh_workzone_local() -> None:
        """Пересчитывает принадлежность зоне по последнему MPos."""
        if not motion.connected:
            _update_workzone_badge(None)
            return
        _update_workzone_badge(motion.is_in_working_zone_local())

    # ── grid (crystal matrix) panel ───────────────────────────────

    grid_summary = ft.Text("Сетка: --", size=11, color=ft.Colors.WHITE_70)
    grid_pos_text = ft.Text(
        "Позиция: --", size=11, color=ft.Colors.WHITE_54, selectable=True,
    )
    grid_target_text = ft.Text(
        "→ X--, Z--", size=11, color=ft.Colors.BLUE_200, selectable=True,
    )

    def _update_grid_display() -> None:
        """Показывает размер сетки, ячейку и её координаты."""
        g = motion.grid
        rows = g["rows"] or 0
        cols = g["cols"] or 0
        rs = g["row_spacing"] or 0.0
        cs = g["col_spacing"] or 0.0
        cr = g["current_row"] or 0
        cc = g["current_col"] or 0
        finished = g["finished"]
        grid_summary.value = (
            f"Сетка: {rows}×{cols}   шаг {cs:g}×{rs:g} мм"
        )
        suffix = "  •  ✓ пройдена" if finished else ""
        grid_pos_text.value = f"Позиция: ({cr}, {cc}){suffix}"
        try:
            gx, gy = motion.grid_coords()
            grid_target_text.value = f"→ X{gx:.2f}  Z{gy:.2f}"
        except Exception:
            grid_target_text.value = "→ X--  Z--"

    _update_grid_display()

    async def _on_grid_next(e):
        """Выбирает следующую ячейку без движения."""
        await _operate(motion.grid_next)

    async def _on_grid_reset(e):
        """Сбрасывает курсор сетки."""
        await _operate(motion.grid_reset)

    async def _on_grid_goto(e):
        """Перемещает захват над выбранной ячейкой."""
        await _operate(motion.move_to_grid, motion.config["feed_speed"])

    async def _on_grid_step(e):
        """Совмещает смену ячейки с перемещением."""
        await _operate(motion.step_grid, motion.config["feed_speed"])

    grid_btn_next = ft.OutlinedButton(
        content=ft.Row(controls=[
            ft.Icon(ft.Icons.SKIP_NEXT, size=14),
            ft.Text("Далее", size=10),
        ], spacing=4, tight=True),
        on_click=_on_grid_next,
        height=28,
        tooltip="Следующая ячейка сетки (без перемещения)",
        style=ft.ButtonStyle(padding=ft.Padding.symmetric(horizontal=8, vertical=2)),
    )
    grid_btn_reset = ft.OutlinedButton(
        content=ft.Row(controls=[
            ft.Icon(ft.Icons.RESTART_ALT, size=14),
            ft.Text("Сброс", size=10),
        ], spacing=4, tight=True),
        on_click=_on_grid_reset,
        height=28,
        tooltip="Сбросить сетку в (0, 0)",
        style=ft.ButtonStyle(padding=ft.Padding.symmetric(horizontal=8, vertical=2)),
    )
    grid_btn_goto = ft.OutlinedButton(
        content=ft.Row(controls=[
            ft.Icon(ft.Icons.NEAR_ME, size=14),
            ft.Text("В ячейку", size=10),
        ], spacing=4, tight=True),
        on_click=_on_grid_goto,
        height=28,
        tooltip="Переместить станок в текущую ячейку сетки",
        style=ft.ButtonStyle(padding=ft.Padding.symmetric(horizontal=8, vertical=2)),
    )
    grid_btn_step = ft.Button(
        content=ft.Row(controls=[
            ft.Icon(ft.Icons.PLAY_ARROW, size=14),
            ft.Text("Шаг+Ход", size=10),
        ], spacing=4, tight=True),
        on_click=_on_grid_step,
        height=28,
        tooltip="Перейти к следующей ячейке и переместиться туда",
        color=ft.Colors.WHITE,
        bgcolor=ft.Colors.TEAL_700,
        style=ft.ButtonStyle(padding=ft.Padding.symmetric(horizontal=8, vertical=2)),
    )

    grid_section = ft.Container(
        content=ft.Column(controls=[
            ft.Row(controls=[
                ft.Icon(ft.Icons.GRID_ON, size=14, color=ft.Colors.BLUE_200),
                grid_summary,
                ft.Container(expand=True),
                grid_pos_text,
                ft.Container(width=8),
                grid_target_text,
            ], spacing=6, vertical_alignment=ft.CrossAxisAlignment.CENTER),
            ft.Row(controls=[
                grid_btn_next,
                grid_btn_reset,
                grid_btn_goto,
                grid_btn_step,
                ft.Container(expand=True),
                ft.IconButton(
                    icon=ft.Icons.CHECK_CIRCLE_OUTLINE,
                    tooltip="Проверить рабочую зону",
                    icon_size=18, icon_color=ft.Colors.WHITE_54,
                    on_click=_on_mach_refresh_dro,
                    style=ft.ButtonStyle(padding=ft.Padding.all(4)),
                ),
            ], spacing=6, vertical_alignment=ft.CrossAxisAlignment.CENTER),
        ], spacing=4, tight=True),
        padding=ft.Padding.symmetric(horizontal=8, vertical=4),
        border_radius=6,
        bgcolor=ft.Colors.with_opacity(0.04, ft.Colors.WHITE),
    )

    # ── auto-cycle (pick & place) ─────────────────────────────────

    cycle_status_text = ft.Text(
        "Цикл: остановлен", size=11, color=ft.Colors.WHITE_54,
    )
    cycle_progress_text = ft.Text(
        "", size=11, color=ft.Colors.WHITE_38,
    )

    def _cycle_log(msg: str, color: ft.Colors = ft.Colors.WHITE_70) -> None:
        """Обновляет сообщение оператора о ходе цикла.

        Args:
            msg: Текст сообщения.
            color: Цвет отрисовки.
        """
        cycle_status_text.value = f"Цикл: {msg}"
        cycle_status_text.color = color

    def _cycle_progress() -> None:
        """Переводит строку и столбец в номер ячейки."""
        g = motion.grid
        rows = g["rows"] or 1
        cols = g["cols"] or 1
        total = rows * cols
        done = (g["current_row"] or 0) * cols + (g["current_col"] or 0)
        if g["finished"]:
            done = total
        cycle_progress_text.value = f"Слот {min(done + 1, total)} / {total}"

    def _report_cycle(message):
        """Переносит прогресс рабочего потока в интерфейс.

        Args:
            message: Текст сообщения.
        """
        _cycle_log(message)
        _cycle_progress()
        _update_grid_display()
        _update_dro_display(motion.position or None)
        page.update()

    async def _on_cycle_toggle(e):
        """Проверяет готовность и запускает последовательность захвата."""
        if busy or not motion.connected or not _live_frame():
            _cycle_log("нужны подключение и активный поток", ft.Colors.AMBER_300)
            page.update()
            return
        cancelled.clear()
        await _operate(run_cycle, motion, _live_frame, cancelled,
                       lambda msg: ev_loop.call_soon_threadsafe(_report_cycle, msg),
                       message="Последовательность завершена. Проверьте выкладку")
        _cycle_log(mach_log_text.value, mach_log_text.color)
        page.update()

    cycle_btn = ft.Button(
        content=ft.Row(controls=[
            ft.Icon(ft.Icons.PLAY_ARROW, size=14, color=ft.Colors.WHITE),
            ft.Text("Авто-цикл", size=11, color=ft.Colors.WHITE),
        ], spacing=4, tight=True),
        on_click=_on_cycle_toggle,
        height=30,
        bgcolor=ft.Colors.DEEP_PURPLE_700,
        color=ft.Colors.WHITE,
        tooltip="Поиск → захват → раскладка по сетке",
        style=ft.ButtonStyle(padding=ft.Padding.symmetric(horizontal=10, vertical=2)),
    )

    _cycle_progress()

    cycle_section = ft.Container(
        content=ft.Column(controls=[
            ft.Row(controls=[
                ft.Icon(ft.Icons.AUTORENEW, size=14, color=ft.Colors.PURPLE_200),
                ft.Text("Пульт оператора", size=11,
                        weight=ft.FontWeight.W_600, color=ft.Colors.PURPLE_200),
                ft.Container(expand=True),
                cycle_progress_text,
                ft.Container(width=8),
                cycle_btn,
            ], spacing=6, vertical_alignment=ft.CrossAxisAlignment.CENTER),
            cycle_status_text,
        ], spacing=4, tight=True),
        padding=ft.Padding.symmetric(horizontal=8, vertical=6),
        border_radius=6,
        bgcolor=ft.Colors.with_opacity(0.06, ft.Colors.PURPLE),
        border=ft.Border.all(1, ft.Colors.with_opacity(0.2, ft.Colors.PURPLE_200)),
    )

    machine_panel = ft.Container(
        content=ft.Column(controls=[
            ft.Row(controls=[
                ft.Icon(ft.Icons.PRECISION_MANUFACTURING, size=16, color=ft.Colors.BLUE_200),
                ft.Text("Манипулятор PiBot", size=12, weight=ft.FontWeight.W_600),
                ft.Container(expand=True),
                mode_label, unlock,
                ft.IconButton(icon=ft.Icons.LINK, tooltip="Подключить",
                              icon_size=16, icon_color=ft.Colors.GREEN_300,
                              on_click=_on_mach_connect,
                              style=ft.ButtonStyle(padding=ft.Padding.all(4))),
                ft.IconButton(icon=ft.Icons.LINK_OFF, tooltip="Отключить",
                              icon_size=16, icon_color=ft.Colors.RED_300,
                              on_click=_on_mach_disconnect,
                              style=ft.ButtonStyle(padding=ft.Padding.all(4))),
                ft.IconButton(icon=ft.Icons.REFRESH, tooltip="Обновить DRO",
                              icon_size=16, icon_color=ft.Colors.WHITE_38,
                              on_click=_on_mach_refresh_dro,
                              style=ft.ButtonStyle(padding=ft.Padding.all(4))),
            ], spacing=4, vertical_alignment=ft.CrossAxisAlignment.CENTER),
            ft.Container(
                content=ft.Row(controls=[
                    mach_dro_x, mach_dro_y, mach_dro_z, mach_dro_a,
                    ft.Container(expand=True),
                    workzone_badge,
                ], spacing=8, vertical_alignment=ft.CrossAxisAlignment.CENTER),
                padding=ft.Padding.symmetric(horizontal=8, vertical=4),
                border_radius=6,
                bgcolor=ft.Colors.with_opacity(0.06, ft.Colors.WHITE),
            ),
            ft.Container(
                content=ft.Row(controls=[
                    ft.Icon(ft.Icons.SCIENCE, size=14, color=ft.Colors.BLUE_200),
                    colba_text,
                ], spacing=6, vertical_alignment=ft.CrossAxisAlignment.CENTER),
                padding=ft.Padding.symmetric(horizontal=8, vertical=4),
                border_radius=6,
                bgcolor=ft.Colors.with_opacity(0.04, ft.Colors.WHITE),
            ),
            grid_section,
            cycle_section,
            ft.Divider(height=4, color=ft.Colors.WHITE_10),
            ft.Row(controls=[
                ft.Text("Управление", size=11, color=ft.Colors.WHITE_54),
                ft.Container(expand=True),
                jog_hint,
            ], vertical_alignment=ft.CrossAxisAlignment.CENTER),
            ft.Row(controls=[
                dpad_xz,
                ft.VerticalDivider(width=1, color=ft.Colors.WHITE_10),
                dpad_y,
                ft.VerticalDivider(width=1, color=ft.Colors.WHITE_10),
                dpad_a,
                ft.Container(expand=True),
                ft.Column(controls=[
                    action_row,
                    ft.Row(controls=[
                        ft.Button(
                            content=ft.Text("→ К кристаллу"),
                            icon=ft.Icons.NEAR_ME,
                            on_click=_on_goto_crystal,
                            height=34,
                            color=ft.Colors.WHITE,
                            bgcolor=ft.Colors.TEAL_700,
                        ),
                    ]),
                ], spacing=6, tight=True),
            ], spacing=12, vertical_alignment=ft.CrossAxisAlignment.CENTER),
            mach_log_text,
        ], spacing=4, tight=True),
        padding=ft.Padding.symmetric(horizontal=12, vertical=8),
        border_radius=8,
        bgcolor=ft.Colors.with_opacity(0.6, ft.Colors.BLACK),
        border=ft.Border.all(1, ft.Colors.WHITE_10),
        visible=False,
    )

    def on_toggle_machine(e) -> None:
        """Переключает видимость пульта PiBot."""
        machine_panel.visible = not machine_panel.visible
        if machine_panel.visible:
            machine_btn_wrap.bgcolor = ft.Colors.with_opacity(0.25, ft.Colors.TEAL_200)
            machine_btn.icon_color = ft.Colors.TEAL_200
        else:
            machine_btn_wrap.bgcolor = ft.Colors.TRANSPARENT
            machine_btn.icon_color = ft.Colors.WHITE_70
        page.update()

    machine_btn = ft.IconButton(
        icon=ft.Icons.PRECISION_MANUFACTURING, tooltip="Манипулятор PiBot",
        icon_color=ft.Colors.WHITE_70, icon_size=28, visible=False,
        on_click=on_toggle_machine,
    )

    machine_btn_wrap = ft.Container(
        content=machine_btn,
        border_radius=8,
        bgcolor=ft.Colors.TRANSPARENT,
        padding=ft.Padding.all(0),
    )

    # ── helpers ───────────────────────────────────────────────────

    def _current_ui_snapshot() -> dict:
        """Собирает текущие параметры видео и список модулей."""
        src_type = "camera" if "camera" in source_toggle.selected else "file"
        cam_idx = int(cam_dd.value) if cam_dd.value else 0
        mods = [m for m in available_mods if mod_checks[m].value]
        return {
            "type": src_type, "cam_idx": cam_idx,
            "file_path": file_path_tf.value or "",
            "loop": bool(loop_cb.value), "mods": mods,
        }

    def _apply_snapshot_to_config(snap: dict) -> None:
        """Переносит выбор оператора в конфигурацию.

        Args:
            snap: Снимок настроек интерфейса.
        """
        config.source.type = snap["type"]
        config.source.camera.index = snap["cam_idx"]
        config.source.file.path = snap["file_path"]
        config.source.file.loop = snap["loop"]
        config.neural.mods = snap["mods"]

    # ── change tracking ───────────────────────────────────────────

    def _on_any_change() -> None:
        """Проверяет необходимость перезапуска потока."""
        snap = _current_ui_snapshot()
        has_running_diff = (
            engine.running and running_snapshot is not None and snap != running_snapshot
        )
        restart_btn.visible = has_running_diff
        page.update()

    def _on_file_path_change() -> None:
        """Обновляет сведения о файле после редактирования пути."""
        _on_any_change()
        path = (file_path_tf.value or "").strip()
        if path:
            asyncio.ensure_future(_update_file_info(path))

    # ── stream loop ───────────────────────────────────────────────

    _stream_task: asyncio.Task | None = None

    def _set_playing_ui() -> None:
        """Включает доступные во время просмотра действия."""
        start_stop_btn.content = ft.Text("Стоп")
        start_stop_btn.icon = ft.Icons.STOP
        pause_btn.visible = True
        capture_btn.visible = True
        pin_btn.visible = True
        transform_btn.visible = True
        transform_btn_wrap.visible = True
        machine_btn.visible = True
        machine_btn_wrap.visible = True
        zoom_group.visible = True
        zoom_out_btn.visible = True
        zoom_in_btn.visible = True
        _scale_text.visible = True
        reset_size_btn.visible = True
        playback_bar.visible = True

    def _set_stopped_ui() -> None:
        """Сбрасывает элементы управления после завершения потока."""
        nonlocal _paused
        _paused = False
        cancelled.set()
        start_stop_btn.content = ft.Text("Старт")
        start_stop_btn.icon = ft.Icons.PLAY_ARROW
        status_state.value = "Остановлен"
        status_state.color = ft.Colors.ORANGE_300
        status_fps.value = "FPS: --"
        video_frame.visible = False
        video_scroll_detector.visible = False
        video_placeholder.visible = True
        restart_btn.visible = False
        pause_btn.visible = False
        pause_btn.icon = ft.Icons.PAUSE
        capture_btn.visible = False
        pin_btn.visible = False
        pin_btn.icon_color = ft.Colors.WHITE_70
        engine.pin_tid = None
        transform_btn.visible = False
        transform_btn_wrap.visible = False
        transform_btn_wrap.bgcolor = ft.Colors.TRANSPARENT
        transform_btn.icon_color = ft.Colors.WHITE_70
        machine_btn.visible = False
        machine_btn_wrap.visible = False
        machine_btn_wrap.bgcolor = ft.Colors.TRANSPARENT
        machine_btn.icon_color = ft.Colors.WHITE_70
        machine_panel.visible = False
        zoom_group.visible = False
        zoom_in_btn.visible = False
        zoom_out_btn.visible = False
        _scale_text.visible = False
        reset_size_btn.visible = False
        _reset_video_size()
        transform_panel.visible = False
        playback_bar.visible = False

    async def _stream_loop() -> None:
        """Показывает обработанные кадры до отмены или конца записи."""
        log.info(">>> stream_loop")
        frame_count = 0
        _scale_loaded = False
        try:
            while engine.running:
                b64 = await ev_loop.run_in_executor(None, engine.read_and_encode)
                if b64 is None:
                    break
                frame_count += 1
                if not _scale_loaded and engine.last_frame_w:
                    _load_scale_from_config()
                    _scale_loaded = True
                if not _paused:
                    video_image.src = f"data:image/jpeg;base64,{b64}"
                    video_frame.visible = True
                    video_scroll_detector.visible = True
                    video_placeholder.visible = False
                    status_fps.value = f"FPS: {engine.fps:.1f}"
                    if status_state.value not in ("Пауза", "Захват"):
                        status_state.value = "Воспроизведение"
                        status_state.color = ft.Colors.GREEN_300

                    pin_info = engine.last_shared.get("particle_pin")
                    if pin_info and pin_info.get("just_lost"):
                        pin_btn.icon_color = ft.Colors.RED_400
                        pin_btn.tooltip = "ПИН потерян. Снять блокировку и вернуться к поиску"

                    page.update()
                await asyncio.sleep(1.0 / TARGET_FPS)
        except asyncio.CancelledError:
            pass
        except Exception:
            log.exception("stream_loop crash")
        log.info("<<< stream_loop frames=%d", frame_count)
        if motion.session_open:
            await _on_mach_disconnect(None)
        engine.stop()
        _set_stopped_ui()
        page.update()

    async def _do_start() -> None:
        """Открывает выбранный источник и запускает задачу чтения."""
        nonlocal _stream_task, running_snapshot
        snap = _current_ui_snapshot()
        _apply_snapshot_to_config(snap)
        running_snapshot = copy.deepcopy(snap)
        src_label = (
            f"Камера {config.source.camera.index}"
            if config.source.type == "camera"
            else Path(config.source.file.path).name
        )
        status_source.value = f"Источник: {src_label}"
        status_mods.value = f"Моды: {len(config.neural.mods)}"
        status_state.value = "Запуск..."
        status_state.color = ft.Colors.YELLOW_300
        page.update()
        try:
            await ev_loop.run_in_executor(None, engine.start, config)
        except Exception:
            log.exception("engine.start() failed")
            _set_stopped_ui()
            page.update()
            return
        _set_playing_ui()
        restart_btn.visible = False
        page.update()
        _stream_task = asyncio.ensure_future(_stream_loop())

    async def _do_stop() -> None:
        """Завершает чтение видео и отключает станок."""
        nonlocal _stream_task, running_snapshot
        await _on_mach_disconnect(None)
        engine.stop()
        if _stream_task and not _stream_task.done():
            _stream_task.cancel()
            await asyncio.gather(_stream_task, return_exceptions=True)
        _stream_task = None
        running_snapshot = None
        _set_stopped_ui()
        page.update()

    # ── save dialog ───────────────────────────────────────────────

    _start_future: asyncio.Future | None = None

    async def _show_save_dialog() -> str:
        """Запрашивает решение о сохранении настроек."""
        nonlocal _start_future
        _start_future = ev_loop.create_future()

        def _answer(ans: str):
            """Создаёт обработчик выбранного ответа.

            Args:
                ans: Выбор оператора.
            """
            def handler(e):
                """Завершает ожидание решения оператора."""
                if _start_future and not _start_future.done():
                    _start_future.set_result(ans)
            return handler

        dlg = ft.AlertDialog(
            modal=True,
            title=ft.Text("Сохранить изменения?"),
            content=ft.Text("Параметры отличаются от сохранённых в конфиге."),
            actions=[
                ft.Button(content=ft.Text("Сохранить и запустить"), on_click=_answer("save")),
                ft.Button(content=ft.Text("Запустить без сохранения"), on_click=_answer("nosave")),
                ft.OutlinedButton(content=ft.Text("Отмена"), on_click=_answer("cancel")),
            ],
            actions_alignment=ft.MainAxisAlignment.END,
        )
        page.show_dialog(dlg)
        page.update()
        result = await _start_future
        page.pop_dialog()
        page.update()
        return result

    async def on_start_stop(e) -> None:
        """Запускает или останавливает просмотр с проверкой изменений."""
        nonlocal saved_snapshot
        if engine.running:
            await _do_stop()
            return
        snap = _current_ui_snapshot()
        if snap != saved_snapshot:
            answer = await _show_save_dialog()
            if answer == "cancel":
                return
            if answer == "save":
                _apply_snapshot_to_config(snap)
                try:
                    service.save(config)
                    saved_snapshot = copy.deepcopy(snap)
                    log.info("Config saved before start")
                except Exception:
                    log.exception("Config save failed")
        await _do_start()

    async def on_restart(e) -> None:
        """Повторно открывает источник с текущими параметрами."""
        await _do_stop()
        await _do_start()

    # ── control buttons ───────────────────────────────────────────

    start_stop_btn = ft.Button(
        content=ft.Text("Старт"), icon=ft.Icons.PLAY_ARROW,
        on_click=on_start_stop, height=38,
        color=ft.Colors.WHITE, bgcolor=ft.Colors.BLUE_GREY_700,
    )
    restart_btn = ft.Button(
        content=ft.Text("Перезапустить"), icon=ft.Icons.RESTART_ALT,
        on_click=on_restart, height=36,
        color=ft.Colors.WHITE, bgcolor=ft.Colors.ORANGE_900, visible=False,
    )

    def _section_card(icon, title: str, controls: list) -> ft.Container:
        """Собирает секцию диалога настроек.

        Args:
            icon: Значок элемента.
            title: Заголовок секции.
            controls: Элементы управления.
        """
        return ft.Container(
            content=ft.Column(
                controls=[
                    ft.Row(controls=[
                        ft.Icon(icon, size=18, color=ft.Colors.BLUE_200),
                        ft.Text(title, size=13, weight=ft.FontWeight.W_600),
                    ], spacing=8),
                    ft.Divider(height=6, color=ft.Colors.WHITE_10),
                    *controls,
                ],
                spacing=6,
            ),
            padding=ft.Padding.all(12),
            border_radius=10,
            bgcolor=ft.Colors.with_opacity(0.05, ft.Colors.WHITE),
            border=ft.Border.all(1, ft.Colors.with_opacity(0.08, ft.Colors.WHITE)),
        )

    # ── layout ────────────────────────────────────────────────────

    _crystal_mm = _raw_boot.get("app", {}).get("crystal_size_mm", 0.3)

    def on_calibrate(e) -> None:
        """Оценивает масштаб по известному размеру кристалла."""
        particles = engine.last_shared.get("particle_centers")
        if busy or motion.session_open:
            hint = "Отключите PiBot перед калибровкой"
        elif not engine.running:
            hint = (
                "Для калибровки нужен видеопоток.\n\n"
                "1. Выберите источник видео (камера или файл)\n"
                "2. Нажмите «Старт»\n"
                "3. Дождитесь, пока кристаллы появятся в кадре\n"
                "4. Нажмите эту кнопку ещё раз"
            )
        elif not particles or len(particles) < 2:
            hint = (
                "В кадре слишком мало элементов (нужно минимум 2).\n\n"
                "Убедитесь, что кристаллы видны в кадре\n"
                "и активирован мод «__particle_centers»."
            )
        else:
            hint = None

        if hint is not None:
            dlg = ft.AlertDialog(
                title=ft.Row(controls=[
                    ft.Icon(ft.Icons.INFO_OUTLINE, color=ft.Colors.BLUE_200, size=20),
                    ft.Text("Калибровка масштаба", weight=ft.FontWeight.BOLD),
                ], spacing=8),
                content=ft.Text(hint, size=13),
                actions=[ft.Button(content=ft.Text("Понятно"),
                                   on_click=lambda _: (page.pop_dialog(), page.update()))],
                actions_alignment=ft.MainAxisAlignment.END,
            )
            page.show_dialog(dlg)
            page.update()
            return

        sizes_px = []
        for p in particles:
            s = max(p.get("w", 0), p.get("h", 0))
            if s > 0:
                sizes_px.append(s)

        if not sizes_px:
            return

        avg_px = sum(sizes_px) / len(sizes_px)
        median_px = sorted(sizes_px)[len(sizes_px) // 2]
        ref_px = (avg_px + median_px) / 2.0
        new_scale = round(_crystal_mm / ref_px, 6)

        old_sx = _raw_cfg.get("particle_grid", {}).get("scale_x", 0.1)

        calib_result = ft.Text("", size=12, selectable=True)

        async def _apply_calib(_) -> None:
            """Сохраняет линейный масштаб и перезапускает обработку."""
            _raw_cfg.update(json.loads(CONFIG_PATH.read_text("utf-8")))
            _raw_cfg.setdefault("particle_grid", {})["scale_x"] = new_scale
            _raw_cfg["particle_grid"]["scale_y"] = new_scale
            _raw_cfg["movement"].update(vision_verified=False, cycle_verified=False)
            motion.config.update(vision_verified=False, cycle_verified=False)
            try:
                with open(CONFIG_PATH, "w", encoding="utf-8") as fp:
                    json.dump(_raw_cfg, fp, ensure_ascii=False, indent=2)
                    fp.write("\n")
                log.info("Calibration saved: scale=%.6f", new_scale)
            except Exception as ex:
                calib_result.value = f"Ошибка: {ex}"
                calib_result.color = ft.Colors.RED_300
                page.update()
                return

            page.pop_dialog()
            page.update()

            if engine.running:
                await _do_stop()
                await _do_start()

        info_col = ft.Column(controls=[
            ft.Row(controls=[
                ft.Icon(ft.Icons.STRAIGHTEN, size=14, color=ft.Colors.WHITE_54),
                ft.Text(f"Элементов в кадре: {len(sizes_px)}", size=12),
            ], spacing=6),
            ft.Row(controls=[
                ft.Icon(ft.Icons.PHOTO_SIZE_SELECT_LARGE, size=14, color=ft.Colors.WHITE_54),
                ft.Text(f"Средний размер: {avg_px:.1f} px  |  Медиана: {median_px:.1f} px", size=12),
            ], spacing=6),
            ft.Row(controls=[
                ft.Icon(ft.Icons.MEMORY, size=14, color=ft.Colors.WHITE_54),
                ft.Text(f"Эталон кристалла: {_crystal_mm} мм", size=12),
            ], spacing=6),
            ft.Divider(height=8, color=ft.Colors.WHITE_10),
            ft.Row(controls=[
                ft.Icon(ft.Icons.TUNE, size=14, color=ft.Colors.BLUE_200),
                ft.Text(f"Текущий масштаб: {old_sx}", size=12, color=ft.Colors.WHITE_54),
            ], spacing=6),
            ft.Row(controls=[
                ft.Icon(ft.Icons.ARROW_FORWARD, size=14, color=ft.Colors.GREEN_300),
                ft.Text(f"Новый масштаб: {new_scale} мм/px", size=12,
                         weight=ft.FontWeight.W_600, color=ft.Colors.GREEN_300),
            ], spacing=6),
            ft.Container(height=4),
            calib_result,
        ], spacing=4, tight=True, width=380)

        dlg = ft.AlertDialog(
            title=ft.Row(controls=[
                ft.Icon(ft.Icons.SQUARE_FOOT, color=ft.Colors.BLUE_200, size=20),
                ft.Text("Калибровка масштаба", weight=ft.FontWeight.BOLD),
            ], spacing=8),
            content=info_col,
            actions=[
                ft.Button(content=ft.Text("Применить и сохранить"), icon=ft.Icons.CHECK,
                          on_click=_apply_calib),
                ft.OutlinedButton(content=ft.Text("Отмена"),
                                  on_click=lambda _: (page.pop_dialog(), page.update())),
            ],
            actions_alignment=ft.MainAxisAlignment.END,
        )
        page.show_dialog(dlg)
        page.update()

    def on_perspective_calibrate(e) -> None:
        """Перспективная калибровка по 4 опорным точкам.

        Оператор задаёт 4 пары (px_x, px_y, world_x, world_y) — координаты
        в кадре и реальные мировые координаты в мм. Программа строит матрицу
        гомографии и сохраняет в config.json (particle_grid.perspective).

        Поддерживается автоопределение опорных точек по эталонному паттерну
        (шахматная доска / сетка кругов) — кнопка «Авто-определить».
        """
        from __core.__camera.__neural.calibration import (
            AutoDetectResult, CalibrationPoint, PerspectiveCalibrator, auto_detect_pattern,
            find_chessboard_any_size, find_circles_grid_any_size,
            disable_calibration, save_calibration,
        )
        from pathlib import Path as _Path

        cfg_path = _Path(CONFIG_PATH)
        existing = (
            _raw_cfg.get("particle_grid", {}).get("perspective", {}) or {}
        )
        existing_points = existing.get("points", [])
        existing_rms = existing.get("rms_error_mm")
        existing_active = bool(
            _raw_cfg.get("particle_grid", {}).get("use_perspective", False),
        )

        rows: list[ft.Row] = []
        fields: list[tuple[ft.TextField, ft.TextField, ft.TextField, ft.TextField]] = []

        def _mk_tf(width: int, hint: str = "") -> ft.TextField:
            """Создаёт поле координаты опорной точки.

            Args:
                width: Ширина поля.
                hint: Подсказка для ввода.
            """
            return ft.TextField(
                width=width, dense=True, height=38, text_size=12,
                hint_text=hint, content_padding=8,
                keyboard_type=ft.KeyboardType.NUMBER,
            )

        particles = engine.last_shared.get("particle_centers") or []
        for i in range(4):
            px_x = _mk_tf(76, "px X")
            px_y = _mk_tf(76, "px Y")
            mm_x = _mk_tf(76, "мм X")
            mm_y = _mk_tf(76, "мм Y")
            if i < len(existing_points):
                p = existing_points[i]
                px_x.value = f"{p.get('px_x', 0):.1f}"
                px_y.value = f"{p.get('px_y', 0):.1f}"
                mm_x.value = f"{p.get('world_x', 0):.2f}"
                mm_y.value = f"{p.get('world_y', 0):.2f}"
            elif i < len(particles):
                p = particles[i]
                px_x.value = str(p["cx"])
                px_y.value = str(p["cy"])
            fields.append((px_x, px_y, mm_x, mm_y))
            rows.append(
                ft.Row(
                    controls=[
                        ft.Container(
                            content=ft.Text(f"P{i + 1}", size=12,
                                              weight=ft.FontWeight.W_600,
                                              color=ft.Colors.WHITE_54),
                            width=24,
                            alignment=ft.Alignment.CENTER,
                        ),
                        px_x, px_y, mm_x, mm_y,
                    ],
                    spacing=6,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                ),
            )

        result_text = ft.Text("", size=12, selectable=True)
        # Кэш предпосчитанной по N точек матрицы (от автодетекции).
        # Если задан — при сохранении используется он, а не пересчёт по 4 точкам.
        autodetect_state = {"result": None}  # CalibrationResult | None

        def _parse_float(tf: ft.TextField) -> float | None:
            """Читает число с запятой или точкой.

            Args:
                tf: Текстовое поле.
            """
            try:
                return float((tf.value or "").replace(",", ".").strip())
            except (ValueError, TypeError):
                return None

        def _collect_points() -> list[CalibrationPoint] | None:
            """Проверяет заполнение пар пиксельных и мировых координат."""
            pts: list[CalibrationPoint] = []
            for i, (a, b, c, d) in enumerate(fields):
                vals = [_parse_float(a), _parse_float(b),
                        _parse_float(c), _parse_float(d)]
                if any(v is None for v in vals):
                    result_text.value = f"P{i + 1}: введите все 4 числа"
                    result_text.color = ft.Colors.RED_300
                    return None
                pts.append(CalibrationPoint(
                    px_x=vals[0], px_y=vals[1],
                    world_x=vals[2], world_y=vals[3],
                    label=f"P{i + 1}",
                ))
            return pts

        def _fill_from_corners(corners: list[CalibrationPoint]) -> None:
            """Заполнить 4 строки таблицы UI углами найденного паттерна.

            Args:
                corners: Обнаруженные узлы шаблона.
            """
            for i in range(min(4, len(corners))):
                p = corners[i]
                px_x, px_y, mm_x, mm_y = fields[i]
                px_x.value = f"{p.px_x:.1f}"
                px_y.value = f"{p.px_y:.1f}"
                mm_x.value = f"{p.world_x:.2f}"
                mm_y.value = f"{p.world_y:.2f}"

        def _compute(_) -> None:
            # Если есть результат от автодетекции — берём его.
            """Строит гомографию и показывает ошибку."""
            if autodetect_state["result"] is not None:
                res = autodetect_state["result"]
                result_text.value = (
                    f"Авто: RMS = {res.rms_error_mm:.4f} мм по "
                    f"{len(res.points)} точкам. Нажмите «Сохранить и применить»."
                )
                result_text.color = ft.Colors.GREEN_300
                page.update()
                return
            pts = _collect_points()
            if pts is None:
                page.update()
                return
            try:
                res = PerspectiveCalibrator.compute(pts)
            except Exception as ex:
                result_text.value = f"Ошибка: {ex}"
                result_text.color = ft.Colors.RED_300
                page.update()
                return
            result_text.value = (
                f"OK. RMS = {res.rms_error_mm:.4f} мм. "
                f"Нажмите «Сохранить и применить»."
            )
            result_text.color = ft.Colors.GREEN_300
            page.update()

        async def _save_apply(_) -> None:
            # Приоритет: предпосчитанный результат от автодетекции (по N точкам).
            """Проверяет и сохраняет найденную гомографию."""
            res = autodetect_state["result"]
            if res is None:
                pts = _collect_points()
                if pts is None:
                    page.update()
                    return
                try:
                    res = PerspectiveCalibrator.compute(pts)
                except Exception as ex:
                    result_text.value = f"Ошибка: {ex}"
                    result_text.color = ft.Colors.RED_300
                    page.update()
                    return
            try:
                if busy or motion.session_open or not save_calibration(cfg_path, res, enable=True):
                    raise ValueError("Отключите PiBot и проверьте доступ к файлу")
                motion.config.update(vision_verified=False, cycle_verified=False)
            except Exception as ex:
                result_text.value = f"Ошибка: {ex}"
                result_text.color = ft.Colors.RED_300
                page.update()
                return

            try:
                with open(CONFIG_PATH, "r", encoding="utf-8") as fp:
                    _raw_cfg.clear()
                    _raw_cfg.update(json.load(fp))
            except Exception:
                pass

            applied = False
            try:
                applied = engine.reload_calibration()
            except Exception:
                applied = False

            page.pop_dialog()
            page.update()

            if not applied and engine.running:
                await _do_stop()
                await _do_start()

        def _open_auto_detect(_) -> None:
            """Авто-определение опорных точек.

            Нужен один параметр — шаг сетки в миллиметрах. Тип паттерна
            и размер программа определяет сама: перебирает все стандартные
            размеры шахматной доски, асимметричной и симметричной сетки
            кругов, для каждого размера применяет несколько препроцессингов
            (CLAHE / инверсия / blur / adaptive threshold) — это покрывает
            плохое освещение, блики, разные ориентации и яркость паттерна.
            """
            pattern_dd = ft.Dropdown(
                width=260, dense=True,
                value="auto",
                options=[
                    ft.dropdown.Option("auto", "Авто (любой паттерн)"),
                    ft.dropdown.Option("chessboard", "Только шахматная доска"),
                    ft.dropdown.Option(
                        "circles_asymmetric",
                        "Только круги (асимметричные)",
                    ),
                    ft.dropdown.Option(
                        "circles_symmetric",
                        "Только круги (симметричные)",
                    ),
                ],
                label="Тип паттерна",
            )

            spacing_tf = ft.TextField(
                width=160, dense=True, height=42, text_size=13,
                value="5.0", label="Шаг сетки, мм",
                keyboard_type=ft.KeyboardType.NUMBER,
            )

            hint = ft.Text(
                "Положите эталонный паттерн в поле зрения камеры и нажмите "
                "«Найти». Размер паттерна определяется автоматически — "
                "указывать cols/rows не нужно.",
                size=11, color=ft.Colors.WHITE_54,
                width=460,
            )
            ad_status = ft.Text("", size=12, selectable=True)
            ad_progress = ft.ProgressBar(
                width=460, value=0.0, visible=False, height=3,
            )
            detect_btn_holder: dict = {"btn": None}

            def _read_float(tf: ft.TextField, default: float) -> float:
                """Разбирает параметр шаблона с резервным значением.

                Args:
                    tf: Текстовое поле.
                    default: Значение при ошибке ввода.
                """
                try:
                    return float((tf.value or "").replace(",", ".").strip())
                except (ValueError, TypeError):
                    return default

            def _set_busy(busy: bool) -> None:
                """Блокирует настройки во время поиска мишени.

                Args:
                    busy: Признак выполняющегося поиска.
                """
                ad_progress.visible = busy
                btn = detect_btn_holder.get("btn")
                if btn is not None:
                    btn.disabled = busy
                page.update()

            def _progress_cb_factory():
                """Колбэк прогресса от детектора (вызывается из фон. потока)."""
                def _cb(idx: int, total: int, label: str) -> None:
                    """Показывает прогресс перебора шаблонов.

                    Args:
                        idx: Номер попытки.
                        total: Общее число попыток.
                        label: Отображаемая подпись.
                    """
                    try:
                        ad_status.value = f"Поиск: {label} ({idx + 1}/{total})"
                        ad_status.color = ft.Colors.WHITE_70
                        ad_progress.value = (idx + 1) / max(1, total)
                        page.update()
                    except Exception:
                        pass
                return _cb

            async def _do_detect(_) -> None:
                """Запускает поиск мишени в рабочем потоке."""
                frame = engine.last_raw_frame
                if frame is None:
                    ad_status.value = (
                        "Нет кадра. Запустите видеопоток и попробуйте снова."
                    )
                    ad_status.color = ft.Colors.RED_300
                    page.update()
                    return

                p = pattern_dd.value
                spacing = _read_float(spacing_tf, 5.0)
                if spacing <= 0:
                    ad_status.value = "Шаг должен быть положительным числом."
                    ad_status.color = ft.Colors.RED_300
                    page.update()
                    return

                _set_busy(True)
                ad_status.value = "Идёт поиск паттерна…"
                ad_status.color = ft.Colors.WHITE_70
                page.update()

                # Снимок кадра (на случай, если поток обновит его во время работы)
                frame_snap = frame.copy()

                progress_cb = _progress_cb_factory()

                def _run_detection() -> AutoDetectResult | None:
                    """Выбирает алгоритм поиска по типу мишени."""
                    try:
                        if p == "chessboard":
                            return find_chessboard_any_size(
                                frame_snap, square_mm=spacing,
                                progress=progress_cb,
                            )
                        if p == "circles_asymmetric":
                            return find_circles_grid_any_size(
                                frame_snap, spacing_mm=spacing,
                                asymmetric=True, progress=progress_cb,
                            )
                        if p == "circles_symmetric":
                            return find_circles_grid_any_size(
                                frame_snap, spacing_mm=spacing,
                                asymmetric=False, progress=progress_cb,
                            )
                        return auto_detect_pattern(
                            frame_snap, spacing_mm=spacing,
                            progress=progress_cb,
                        )
                    except Exception:
                        log.exception("auto-detect failed")
                        return None

                try:
                    detect_res = await asyncio.to_thread(_run_detection)
                except Exception:
                    log.exception("asyncio.to_thread failed")
                    detect_res = None

                _set_busy(False)

                if detect_res is None or not detect_res.points:
                    ad_status.value = (
                        "Паттерн не найден. Возможные причины:\n"
                        "• доска не видна целиком в кадре\n"
                        "• сильные блики или тени на паттерне\n"
                        "• низкий контраст / расфокус\n"
                        "• в кадре нестандартный паттерн (попробуйте сменить тип)"
                    )
                    ad_status.color = ft.Colors.RED_300
                    ad_progress.value = 0.0
                    page.update()
                    return

                try:
                    res = PerspectiveCalibrator.compute(detect_res.points)
                except Exception as ex:
                    ad_status.value = f"Не удалось построить матрицу: {ex}"
                    ad_status.color = ft.Colors.RED_300
                    page.update()
                    return

                autodetect_state["result"] = res
                _fill_from_corners(detect_res.corner_points)

                page.pop_dialog()
                pat_label = {
                    "chessboard": "шахматная доска",
                    "circles_asymmetric": "круги (асим.)",
                    "circles_symmetric": "круги (сим.)",
                    "aruco": "ArUco",
                }.get(detect_res.pattern, detect_res.pattern)
                result_text.value = (
                    f"Найден паттерн «{pat_label}» {detect_res.cols}×"
                    f"{detect_res.rows} ({len(detect_res.points)} точек), "
                    f"RMS = {res.rms_error_mm:.4f} мм. "
                    f"Нажмите «Сохранить и применить»."
                )
                result_text.color = ft.Colors.GREEN_300
                page.update()

            detect_btn = ft.Button(
                content=ft.Text("Найти на текущем кадре"),
                icon=ft.Icons.CENTER_FOCUS_STRONG,
                on_click=_do_detect,
            )
            detect_btn_holder["btn"] = detect_btn

            sub_dlg = ft.AlertDialog(
                title=ft.Row(controls=[
                    ft.Icon(ft.Icons.AUTO_AWESOME,
                              color=ft.Colors.AMBER_300, size=20),
                    ft.Text("Авто-определение опорных точек",
                              weight=ft.FontWeight.BOLD),
                ], spacing=8),
                content=ft.Column(controls=[
                    pattern_dd,
                    spacing_tf,
                    hint,
                    ft.Container(height=4),
                    ad_progress,
                    ad_status,
                ], spacing=10, tight=True, width=480),
                actions=[
                    detect_btn,
                    ft.OutlinedButton(content=ft.Text("Отмена"),
                                      on_click=lambda _: (
                                          page.pop_dialog(), page.update())),
                ],
                actions_alignment=ft.MainAxisAlignment.END,
            )
            page.show_dialog(sub_dlg)
            page.update()

        async def _disable(_) -> None:
            """Возвращает линейное преобразование с сохранением матрицы."""
            if busy or motion.session_open or not disable_calibration(cfg_path):
                result_text.value = "Отключите PiBot и проверьте доступ к файлу"
                page.update()
                return
            motion.config.update(vision_verified=False, cycle_verified=False)
            try:
                with open(CONFIG_PATH, "r", encoding="utf-8") as fp:
                    _raw_cfg.clear()
                    _raw_cfg.update(json.load(fp))
            except Exception:
                pass
            try:
                engine.reload_calibration()
            except Exception:
                pass
            page.pop_dialog()
            page.update()
            if engine.running:
                await _do_stop()
                await _do_start()

        status_line = "Калибровка не задана"
        status_color = ft.Colors.WHITE_54
        if existing_rms is not None:
            if existing_active:
                status_line = (
                    f"Активна. RMS = {existing_rms:.4f} мм"
                )
                status_color = ft.Colors.GREEN_300
            else:
                status_line = (
                    f"Сохранена, но отключена. RMS = {existing_rms:.4f} мм"
                )
                status_color = ft.Colors.YELLOW_300

        header_row = ft.Row(
            controls=[
                ft.Container(width=24),
                ft.Text("px X", size=11, color=ft.Colors.WHITE_54, width=76,
                          text_align=ft.TextAlign.CENTER),
                ft.Text("px Y", size=11, color=ft.Colors.WHITE_54, width=76,
                          text_align=ft.TextAlign.CENTER),
                ft.Text("мм X", size=11, color=ft.Colors.BLUE_200, width=76,
                          text_align=ft.TextAlign.CENTER),
                ft.Text("мм Y", size=11, color=ft.Colors.BLUE_200, width=76,
                          text_align=ft.TextAlign.CENTER),
            ],
            spacing=6,
        )

        body = ft.Column(
            controls=[
                ft.Text(status_line, size=12, color=status_color),
                ft.Text(
                    "Введите 4 опорные точки или нажмите «Авто-определить» — "
                    "программа найдёт точки по эталонному паттерну "
                    "(шахматная доска / сетка кругов) на текущем кадре.",
                    size=11, color=ft.Colors.WHITE_54,
                ),
                ft.Container(height=4),
                header_row,
                *rows,
                ft.Container(height=4),
                result_text,
            ],
            spacing=6, tight=True, width=460,
        )

        actions = [
            ft.OutlinedButton(
                content=ft.Text("Авто-определить"),
                icon=ft.Icons.AUTO_AWESOME,
                on_click=_open_auto_detect,
            ),
            ft.OutlinedButton(content=ft.Text("Вычислить"),
                              icon=ft.Icons.CALCULATE, on_click=_compute),
            ft.Button(content=ft.Text("Сохранить и применить"),
                     icon=ft.Icons.CHECK, on_click=_save_apply),
        ]
        if existing_rms is not None and existing_active:
            actions.append(
                ft.OutlinedButton(
                    content=ft.Text("Отключить"),
                    icon=ft.Icons.LINK_OFF,
                    on_click=_disable,
                ),
            )
        actions.append(
            ft.OutlinedButton(
                content=ft.Text("Отмена"),
                on_click=lambda _: (page.pop_dialog(), page.update()),
            ),
        )

        dlg = ft.AlertDialog(
            title=ft.Row(controls=[
                ft.Icon(ft.Icons.GRID_4X4, color=ft.Colors.BLUE_200, size=20),
                ft.Text("Перспективная калибровка (4 точки)",
                          weight=ft.FontWeight.BOLD),
            ], spacing=8),
            content=body,
            actions=actions,
            actions_alignment=ft.MainAxisAlignment.END,
        )
        page.show_dialog(dlg)
        page.update()

    perspective_btn = ft.IconButton(
        icon=ft.Icons.GRID_4X4, tooltip="Перспективная калибровка (4 точки)",
        icon_color=ft.Colors.WHITE_70, icon_size=22,
        on_click=on_perspective_calibrate,
    )

    def on_show_metrics(e) -> None:
        """Показать метрики пайплайна обработки кадров."""
        snap = engine.metrics_snapshot()
        rows: list[ft.Row] = [
            ft.Row(controls=[
                ft.Text("Мод", size=11, color=ft.Colors.WHITE_54, width=190,
                          weight=ft.FontWeight.W_600),
                ft.Text("avg, мс", size=11, color=ft.Colors.WHITE_54, width=70,
                          text_align=ft.TextAlign.RIGHT,
                          weight=ft.FontWeight.W_600),
                ft.Text("max, мс", size=11, color=ft.Colors.WHITE_54, width=70,
                          text_align=ft.TextAlign.RIGHT,
                          weight=ft.FontWeight.W_600),
                ft.Text("FPS", size=11, color=ft.Colors.WHITE_54, width=60,
                          text_align=ft.TextAlign.RIGHT,
                          weight=ft.FontWeight.W_600),
                ft.Text("calls", size=11, color=ft.Colors.WHITE_54, width=70,
                          text_align=ft.TextAlign.RIGHT,
                          weight=ft.FontWeight.W_600),
                ft.Text("err", size=11, color=ft.Colors.WHITE_54, width=50,
                          text_align=ft.TextAlign.RIGHT,
                          weight=ft.FontWeight.W_600),
            ], spacing=4),
            ft.Divider(height=4, color=ft.Colors.WHITE_10),
        ]
        for m in snap.get("mods", []):
            err_color = ft.Colors.RED_300 if m["errors"] > 0 else ft.Colors.WHITE_70
            rows.append(ft.Row(controls=[
                ft.Text(m["name"], size=11, width=190, color=ft.Colors.WHITE),
                ft.Text(f"{m['avg_ms']:.2f}", size=11, width=70,
                          text_align=ft.TextAlign.RIGHT, color=ft.Colors.WHITE_70),
                ft.Text(f"{m['max_ms']:.2f}", size=11, width=70,
                          text_align=ft.TextAlign.RIGHT, color=ft.Colors.WHITE_54),
                ft.Text(f"{m['fps']:.1f}", size=11, width=60,
                          text_align=ft.TextAlign.RIGHT, color=ft.Colors.WHITE_70),
                ft.Text(str(m["calls"]), size=11, width=70,
                          text_align=ft.TextAlign.RIGHT, color=ft.Colors.WHITE_54),
                ft.Text(str(m["errors"]), size=11, width=50,
                          text_align=ft.TextAlign.RIGHT, color=err_color),
            ], spacing=4))
            if m.get("last_error"):
                rows.append(ft.Row(controls=[
                    ft.Container(width=8),
                    ft.Text(f"err: {m['last_error']}", size=10,
                              color=ft.Colors.RED_200, selectable=True),
                ]))

        try:
            from __core.__camera.__neural.optim import _KERNEL_CACHE, get_profiler
            kc = _KERNEL_CACHE.stats()
            kc_line = (
                f"Кэш ядер: {kc['size']} элементов, "
                f"hit-rate {kc['hit_rate'] * 100:.1f}% "
                f"({kc['hits']}/{kc['hits'] + kc['misses']})"
            )
            prof = get_profiler()
            prof_state = "вкл" if prof.enabled else "выкл"
            prof_line = f"Профайлер: {prof_state}"
        except Exception:
            kc_line = ""
            prof_line = ""

        body = ft.Column(
            controls=[
                ft.Row(controls=[
                    ft.Icon(ft.Icons.SPEED, size=16, color=ft.Colors.BLUE_200),
                    ft.Text(
                        f"Пайплайн: {snap['pipeline_fps']:.1f} FPS, "
                        f"avg {snap['avg_total_ms']:.2f} мс, "
                        f"кадров {snap['total_frames']}, "
                        f"дропов {snap['dropped_frames']}",
                        size=12, color=ft.Colors.WHITE_70,
                    ),
                ], spacing=6),
                ft.Container(height=6),
                *rows,
                ft.Divider(height=8, color=ft.Colors.WHITE_10),
                ft.Text(kc_line, size=11, color=ft.Colors.WHITE_54),
                ft.Text(prof_line, size=11, color=ft.Colors.WHITE_54),
            ],
            spacing=2, tight=True, width=560,
        )

        async def _toggle_profiler(_) -> None:
            """Переключает профилирование функций."""
            try:
                from __core.__camera.__neural.optim import get_profiler
                p = get_profiler()
                p.enable(not p.enabled)
            except Exception:
                pass
            page.pop_dialog()
            page.update()
            on_show_metrics(None)

        async def _reset(_) -> None:
            """Сбрасывает накопленные показатели."""
            if engine._neural is not None:
                engine._neural.reset_metrics()
            try:
                from __core.__camera.__neural.optim import get_profiler
                get_profiler().reset()
            except Exception:
                pass
            page.pop_dialog()
            page.update()
            on_show_metrics(None)

        dlg = ft.AlertDialog(
            title=ft.Row(controls=[
                ft.Icon(ft.Icons.SPEED, color=ft.Colors.BLUE_200, size=20),
                ft.Text("Метрики пайплайна", weight=ft.FontWeight.BOLD),
            ], spacing=8),
            content=body,
            actions=[
                ft.OutlinedButton(content=ft.Text("Профайлер вкл/выкл"),
                                  icon=ft.Icons.TIMER, on_click=_toggle_profiler),
                ft.OutlinedButton(content=ft.Text("Сбросить"),
                                  icon=ft.Icons.RESTART_ALT, on_click=_reset),
                ft.Button(content=ft.Text("Закрыть"),
                         on_click=lambda _: (page.pop_dialog(), page.update())),
            ],
            actions_alignment=ft.MainAxisAlignment.END,
        )
        page.show_dialog(dlg)
        page.update()

    metrics_btn = ft.IconButton(
        icon=ft.Icons.SPEED, tooltip="Метрики пайплайна",
        icon_color=ft.Colors.WHITE_70, icon_size=22,
        on_click=on_show_metrics,
    )

    calibrate_btn = ft.IconButton(
        icon=ft.Icons.SQUARE_FOOT, tooltip="Калибровка масштаба",
        icon_color=ft.Colors.WHITE_70, icon_size=22,
        on_click=on_calibrate,
    )

    _cur_window_mode = _raw_boot.get("app", {}).get("window_mode", "normal")
    _cur_crystal_mm = _raw_boot.get("app", {}).get("crystal_size_mm", 0.3)

    def on_settings(e) -> None:
        """Открывает параметры зрения, источника и станка."""
        nonlocal _crystal_mm

        fs_switch = ft.Switch(
            label="Полноэкранный режим",
            value=(_cur_window_mode == "fullscreen"),
            label_text_style=ft.TextStyle(size=13),
        )

        crystal_field = ft.TextField(
            value=str(_cur_crystal_mm),
            label="Размер кристалла (мм)",
            width=200, text_size=13, dense=True,
            keyboard_type=ft.KeyboardType.NUMBER,
            suffix=ft.Text("мм", size=12, color=ft.Colors.WHITE_38),
        )

        _mv_cfg = {}
        try:
            with open(CONFIG_PATH, "r", encoding="utf-8") as _mf:
                _mv_cfg = json.load(_mf).get("movement", {})
        except Exception:
            pass
        port_field = ft.TextField(value=motion.config["port"], label="USB-порт PiBot", expand=True)
        simulation = ft.Switch(label="Симуляция", value=motion.simulate)
        vac_x_field = ft.TextField(
            value=str(_mv_cfg.get("vacuum_offset_x", -44.0)),
            label="X", text_size=13, dense=True, expand=1,
            keyboard_type=ft.KeyboardType.NUMBER,
            suffix=ft.Text("мм", size=11, color=ft.Colors.WHITE_38),
        )
        vac_z_field = ft.TextField(
            value=str(_mv_cfg.get("vacuum_offset_z", -6.0)),
            label="Z", text_size=13, dense=True, expand=1,
            keyboard_type=ft.KeyboardType.NUMBER,
            suffix=ft.Text("мм", size=11, color=ft.Colors.WHITE_38),
        )
        feed_field = ft.TextField(
            value=str(_mv_cfg.get("feed_speed", 700)),
            label="Подача", text_size=13, dense=True, expand=1,
            keyboard_type=ft.KeyboardType.NUMBER,
            suffix=ft.Text("мм/м", size=11, color=ft.Colors.WHITE_38),
        )

        _colba_cfg = _mv_cfg.get("colba", {}) or {}
        colba_x_field = ft.TextField(
            value=str(_colba_cfg.get("x", 12.0)),
            label="X центра", text_size=13, dense=True, expand=1,
            keyboard_type=ft.KeyboardType.NUMBER,
            suffix=ft.Text("мм", size=11, color=ft.Colors.WHITE_38),
        )
        colba_z_field = ft.TextField(
            value=str(_colba_cfg.get("z", 48.0)),
            label="Z центра", text_size=13, dense=True, expand=1,
            keyboard_type=ft.KeyboardType.NUMBER,
            suffix=ft.Text("мм", size=11, color=ft.Colors.WHITE_38),
        )
        colba_r_field = ft.TextField(
            value=str(_colba_cfg.get("r", 40.0)),
            label="Радиус", text_size=13, dense=True, expand=1,
            keyboard_type=ft.KeyboardType.NUMBER,
            suffix=ft.Text("мм", size=11, color=ft.Colors.WHITE_38),
        )
        colba_h_field = ft.TextField(
            value=str(_colba_cfg.get("h", 10.0)),
            label="Высота", text_size=13, dense=True, expand=1,
            keyboard_type=ft.KeyboardType.NUMBER,
            suffix=ft.Text("мм", size=11, color=ft.Colors.WHITE_38),
        )

        _cycle_cfg = _mv_cfg.get("cycle", {}) or {}
        cycle_pickup_field = ft.TextField(
            value=str(_cycle_cfg.get("pickup_y", -35.0)),
            label="Y захвата", text_size=13, dense=True, expand=1,
            keyboard_type=ft.KeyboardType.NUMBER,
            suffix=ft.Text("мм", size=11, color=ft.Colors.WHITE_38),
        )
        cycle_safe_field = ft.TextField(
            value=str(_cycle_cfg.get("safe_y", -10.0)),
            label="Y безопасн.", text_size=13, dense=True, expand=1,
            keyboard_type=ft.KeyboardType.NUMBER,
            suffix=ft.Text("мм", size=11, color=ft.Colors.WHITE_38),
        )
        cycle_dwell_field = ft.TextField(
            value=str(_cycle_cfg.get("dwell_s", 0.5)),
            label="Пауза", text_size=13, dense=True, expand=1,
            keyboard_type=ft.KeyboardType.NUMBER,
            suffix=ft.Text("сек", size=11, color=ft.Colors.WHITE_38),
        )
        cycle_search_field = ft.TextField(
            value=str(_cycle_cfg.get("search_timeout_s", 5.0)),
            label="Таймаут поиска", text_size=13, dense=True, expand=1,
            keyboard_type=ft.KeyboardType.NUMBER,
            suffix=ft.Text("сек", size=11, color=ft.Colors.WHITE_38),
        )
        cycle_align_switch = ft.Switch(
            label="Выравнивать чашку Петри по углу кристалла (ось A)",
            value=bool(_cycle_cfg.get("align_a", False)),
            label_text_style=ft.TextStyle(size=12),
        )

        _grid_cfg = _mv_cfg.get("grid", {}) or {}
        grid_rows_field = ft.TextField(
            value=str(_grid_cfg.get("rows", 5)),
            label="Строк", text_size=13, dense=True, expand=1,
            keyboard_type=ft.KeyboardType.NUMBER,
        )
        grid_cols_field = ft.TextField(
            value=str(_grid_cfg.get("cols", 5)),
            label="Столбцов", text_size=13, dense=True, expand=1,
            keyboard_type=ft.KeyboardType.NUMBER,
        )
        grid_rs_field = ft.TextField(
            value=str(_grid_cfg.get("row_spacing", 2.0)),
            label="Шаг строк", text_size=13, dense=True, expand=1,
            keyboard_type=ft.KeyboardType.NUMBER,
            suffix=ft.Text("мм", size=11, color=ft.Colors.WHITE_38),
        )
        grid_cs_field = ft.TextField(
            value=str(_grid_cfg.get("col_spacing", 2.0)),
            label="Шаг столб.", text_size=13, dense=True, expand=1,
            keyboard_type=ft.KeyboardType.NUMBER,
            suffix=ft.Text("мм", size=11, color=ft.Colors.WHITE_38),
        )

        settings_result = ft.Text("", size=12, selectable=True)

        dlg_mod_switches: dict[str, ft.Switch] = {}
        for mn in available_mods:
            meta = MOD_META.get(mn, {})
            dlg_mod_switches[mn] = ft.Switch(
                value=mod_checks[mn].value,
                label=meta.get("title", mn.lstrip("_")),
                label_text_style=ft.TextStyle(size=12),
            )
            if meta.get("required"):
                dlg_mod_switches[mn].disabled = True

        def _enforce_deps(changed_name: str) -> None:
            """Согласует выбор модулей с их зависимостями.

            Args:
                changed_name: Имя переключённого модуля.
            """
            changed_val = dlg_mod_switches[changed_name].value
            if changed_val:
                for dep in MOD_META.get(changed_name, {}).get("deps", []):
                    if dep in dlg_mod_switches:
                        dlg_mod_switches[dep].value = True
            else:
                for mn2, meta2 in MOD_META.items():
                    if changed_name in meta2.get("deps", []) and dlg_mod_switches.get(mn2, None):
                        dlg_mod_switches[mn2].value = False
            page.update()

        for mn in available_mods:
            _mn = mn
            dlg_mod_switches[mn].on_change = lambda e, m=_mn: _enforce_deps(m)

        def _build_mod_row(mn: str) -> ft.Container:
            """Показывает назначение модуля и его зависимости.

            Args:
                mn: Имя отображаемого модуля.
            """
            meta = MOD_META.get(mn, {})
            dep_names = [MOD_META.get(d, {}).get("title", d.lstrip("_")) for d in meta.get("deps", [])]
            dep_text = f"Зависит от: {', '.join(dep_names)}" if dep_names else ""
            badges = []
            if meta.get("required"):
                badges.append(ft.Container(
                    content=ft.Text("ОБЯЗАТЕЛЬНЫЙ", size=9, color=ft.Colors.WHITE,
                                    weight=ft.FontWeight.BOLD),
                    bgcolor=ft.Colors.RED_700, border_radius=4,
                    padding=ft.Padding.symmetric(horizontal=6, vertical=2),
                ))
            info_parts = [ft.Text(meta.get("desc", ""), size=11, color=ft.Colors.WHITE_54)]
            if dep_text:
                info_parts.append(ft.Text(dep_text, size=10, color=ft.Colors.BLUE_200, italic=True))
            return ft.Container(
                border_radius=6,
                bgcolor=ft.Colors.with_opacity(0.04, ft.Colors.WHITE),
                padding=ft.Padding.symmetric(horizontal=10, vertical=8),
                content=ft.Column(controls=[
                    ft.Row(controls=[dlg_mod_switches[mn], *badges],
                           spacing=8, vertical_alignment=ft.CrossAxisAlignment.CENTER),
                    ft.Container(
                        padding=ft.Padding.only(left=48),
                        content=ft.Column(controls=info_parts, spacing=2, tight=True),
                    ),
                ], spacing=2, tight=True),
            )

        mod_rows = [_build_mod_row(mn) for mn in available_mods]

        is_cam_now = "camera" in source_toggle.selected
        cam_panel.visible = is_cam_now
        file_panel.visible = not is_cam_now

        def _save_settings(_) -> None:
            """Проверяет и записывает параметры при отключённом станке."""
            nonlocal _crystal_mm, _cur_window_mode, _cur_crystal_mm
            try:
                new_crystal = float(crystal_field.value.replace(",", "."))
                if new_crystal <= 0:
                    raise ValueError
            except (ValueError, TypeError):
                settings_result.value = "Некорректный размер кристалла"
                settings_result.color = ft.Colors.RED_300
                page.update()
                return

            new_wm = "fullscreen" if fs_switch.value else "normal"

            for mn, sw in dlg_mod_switches.items():
                mod_checks[mn].value = sw.value

            try:
                raw = {}
                with open(CONFIG_PATH, "r", encoding="utf-8") as fp:
                    raw = json.load(fp)
                raw.setdefault("app", {})["window_mode"] = new_wm
                raw["app"]["crystal_size_mm"] = new_crystal
                new_mods = [m for m in available_mods if mod_checks[m].value]
                raw.setdefault("neural", {})["mods"] = new_mods
                mv_sec = raw.setdefault("movement", {})
                if busy or motion.session_open:
                    raise ValueError("Отключите PiBot перед сохранением")
                mv_sec.update(port=port_field.value.strip(), simulate=simulation.value,
                              vacuum_offset_x=float(vac_x_field.value.replace(",", ".")),
                              vacuum_offset_z=float(vac_z_field.value.replace(",", ".")),
                              feed_speed=int(feed_field.value))
                mv_sec["colba"] = {k: float(field.value.replace(",", ".")) for k, field in
                    zip("xzrh", (colba_x_field, colba_z_field, colba_r_field, colba_h_field))}
                mv_sec["cycle"].update(pickup_y=float(cycle_pickup_field.value.replace(",", ".")),
                    safe_y=float(cycle_safe_field.value.replace(",", ".")),
                    dwell_s=float(cycle_dwell_field.value.replace(",", ".")),
                    search_timeout_s=float(cycle_search_field.value.replace(",", ".")),
                    align_a=bool(cycle_align_switch.value))
                mv_sec["grid"].update(rows=int(grid_rows_field.value), cols=int(grid_cols_field.value),
                    row_spacing=float(grid_rs_field.value.replace(",", ".")),
                    col_spacing=float(grid_cs_field.value.replace(",", ".")))
                if mv_sec != motion.config:
                    mv_sec.update(hardware_verified=False, cycle_verified=False, vision_verified=False)
                Motion(mv_sec)
                with open(CONFIG_PATH, "w", encoding="utf-8") as fp:
                    json.dump(raw, fp, ensure_ascii=False, indent=2)
                    fp.write("\n")
            except Exception as ex:
                settings_result.value = f"Ошибка сохранения: {ex}"
                settings_result.color = ft.Colors.RED_300
                page.update()
                return

            _cur_window_mode = new_wm
            _cur_crystal_mm = new_crystal
            _crystal_mm = new_crystal
            page.window.full_screen = (new_wm == "fullscreen")

            _raw_cfg.update(raw)
            if mv_sec != motion.config:
                motion.configure(mv_sec)
            mode_label.value = "Симулятор" if motion.simulate else "PiBot · USB"
            unlock.visible = not motion.simulate
            action_row.controls[-1].visible = not motion.simulate
            _update_colba_display()
            _update_grid_display()
            _refresh_workzone_local()

            _on_any_change()

            page.pop_dialog()
            snack = ft.SnackBar(
                ft.Text("Настройки сохранены", color=ft.Colors.WHITE),
                bgcolor=ft.Colors.GREEN_800, duration=2000,
            )
            page.overlay.append(snack)
            snack.open = True
            page.update()

        content_col = ft.Column(controls=[
            ft.Container(
                border_radius=8,
                bgcolor=ft.Colors.with_opacity(0.05, ft.Colors.WHITE),
                padding=ft.Padding.all(14),
                content=ft.Column(controls=[
                    ft.Row(controls=[
                        ft.Icon(ft.Icons.CONNECTED_TV, size=18, color=ft.Colors.BLUE_200),
                        ft.Text("Источник видео", size=13, weight=ft.FontWeight.W_600),
                    ], spacing=8),
                    ft.Container(height=4),
                    source_toggle,
                    ft.Container(height=6),
                    cam_panel,
                    file_panel,
                ], spacing=4, tight=True),
            ),
            ft.Container(height=8),
            ft.Container(
                border_radius=8,
                bgcolor=ft.Colors.with_opacity(0.05, ft.Colors.WHITE),
                padding=ft.Padding.all(14),
                content=ft.Column(controls=[
                    ft.Row(controls=[
                        ft.Icon(ft.Icons.FULLSCREEN, size=18, color=ft.Colors.BLUE_200),
                        ft.Text("Режим окна", size=13, weight=ft.FontWeight.W_600),
                    ], spacing=8),
                    ft.Container(height=4),
                    fs_switch,
                ], spacing=2, tight=True),
            ),
            ft.Container(height=8),
            ft.Container(
                border_radius=8,
                bgcolor=ft.Colors.with_opacity(0.05, ft.Colors.WHITE),
                padding=ft.Padding.all(14),
                content=ft.Column(controls=[
                    ft.Row(controls=[
                        ft.Icon(ft.Icons.MEMORY, size=18, color=ft.Colors.BLUE_200),
                        ft.Text("Эталон кристалла", size=13, weight=ft.FontWeight.W_600),
                    ], spacing=8),
                    ft.Container(height=4),
                    crystal_field,
                    ft.Text(
                        "Используется при калибровке масштаба.",
                        size=11, color=ft.Colors.WHITE_38, italic=True,
                    ),
                ], spacing=2, tight=True),
            ),
            ft.Container(height=8),
            ft.Container(
                border_radius=8,
                bgcolor=ft.Colors.with_opacity(0.05, ft.Colors.WHITE),
                padding=ft.Padding.all(14),
                content=ft.Column(controls=[
                    ft.Row(controls=[
                        ft.Icon(ft.Icons.PRECISION_MANUFACTURING, size=18, color=ft.Colors.BLUE_200),
                        ft.Text("Манипулятор PiBot", size=13, weight=ft.FontWeight.W_600),
                    ], spacing=8),
                    ft.Container(height=6),
                    ft.Text("Подключение", size=11, color=ft.Colors.WHITE_54),
                    ft.Row(controls=[port_field, simulation], spacing=8),
                    ft.Container(height=6),
                    ft.Text("Смещение вакуумной трубки от камеры", size=11, color=ft.Colors.WHITE_54),
                    ft.Row(controls=[vac_x_field, vac_z_field], spacing=8),
                    ft.Container(height=6),
                    ft.Text("Скорость движения", size=11, color=ft.Colors.WHITE_54),
                    ft.Row(controls=[feed_field], spacing=8),
                ], spacing=2, tight=True),
            ),
            ft.Container(height=8),
            ft.Container(
                border_radius=8,
                bgcolor=ft.Colors.with_opacity(0.05, ft.Colors.WHITE),
                padding=ft.Padding.all(14),
                content=ft.Column(controls=[
                    ft.Row(controls=[
                        ft.Icon(ft.Icons.SCIENCE, size=18, color=ft.Colors.BLUE_200),
                        ft.Text("Колба (рабочая зона)", size=13, weight=ft.FontWeight.W_600),
                    ], spacing=8),
                    ft.Container(height=4),
                    ft.Text("Центр колбы в мировых координатах",
                            size=11, color=ft.Colors.WHITE_54),
                    ft.Row(controls=[colba_x_field, colba_z_field], spacing=8),
                    ft.Container(height=6),
                    ft.Text("Размеры колбы (для проверки границ)",
                            size=11, color=ft.Colors.WHITE_54),
                    ft.Row(controls=[colba_r_field, colba_h_field], spacing=8),
                    ft.Text(
                        "Индикатор колбы показывает зону захвата. Движение XZ разрешено только при поднятой Y.",
                        size=10, color=ft.Colors.WHITE_38, italic=True,
                    ),
                ], spacing=2, tight=True),
            ),
            ft.Container(height=8),
            ft.Container(
                border_radius=8,
                bgcolor=ft.Colors.with_opacity(0.05, ft.Colors.WHITE),
                padding=ft.Padding.all(14),
                content=ft.Column(controls=[
                    ft.Row(controls=[
                        ft.Icon(ft.Icons.GRID_ON, size=18, color=ft.Colors.BLUE_200),
                        ft.Text("Сетка кристаллов", size=13, weight=ft.FontWeight.W_600),
                    ], spacing=8),
                    ft.Container(height=4),
                    ft.Text("Размер сетки", size=11, color=ft.Colors.WHITE_54),
                    ft.Row(controls=[grid_rows_field, grid_cols_field], spacing=8),
                    ft.Container(height=6),
                    ft.Text("Шаг между ячейками", size=11, color=ft.Colors.WHITE_54),
                    ft.Row(controls=[grid_rs_field, grid_cs_field], spacing=8),
                    ft.Text(
                        "Координаты ячеек: X = столбец × шаг_столб, Z = строка × шаг_строк.",
                        size=10, color=ft.Colors.WHITE_38, italic=True,
                    ),
                ], spacing=2, tight=True),
            ),
            ft.Container(height=8),
            ft.Container(
                border_radius=8,
                bgcolor=ft.Colors.with_opacity(0.05, ft.Colors.WHITE),
                padding=ft.Padding.all(14),
                content=ft.Column(controls=[
                    ft.Row(controls=[
                        ft.Icon(ft.Icons.AUTORENEW, size=18, color=ft.Colors.PURPLE_200),
                        ft.Text("Авто-цикл (пульт оператора)",
                                size=13, weight=ft.FontWeight.W_600),
                    ], spacing=8),
                    ft.Container(height=4),
                    ft.Text("Высоты по оси Y", size=11, color=ft.Colors.WHITE_54),
                    ft.Row(controls=[cycle_pickup_field, cycle_safe_field], spacing=8),
                    ft.Container(height=6),
                    ft.Text("Тайминги", size=11, color=ft.Colors.WHITE_54),
                    ft.Row(controls=[cycle_dwell_field, cycle_search_field], spacing=8),
                    ft.Container(height=6),
                    cycle_align_switch,
                    ft.Text(
                        "Цикл: вернуться в стартовую точку → поиск кристалла → "
                        "подъезд → (поворот A) → Y↓ вакуум вкл. → Y↑ → "
                        "переезд к слоту сетки → Y↓ вакуум выкл. → Y↑ → следующий слот.",
                        size=10, color=ft.Colors.WHITE_38, italic=True,
                    ),
                ], spacing=2, tight=True),
            ),
            ft.Container(height=8),
            ft.Container(
                border_radius=8,
                bgcolor=ft.Colors.with_opacity(0.05, ft.Colors.WHITE),
                padding=ft.Padding.all(14),
                content=ft.Column(controls=[
                    ft.Row(controls=[
                        ft.Icon(ft.Icons.AUTO_FIX_HIGH, size=18, color=ft.Colors.BLUE_200),
                        ft.Text("Нейро-моды", size=13, weight=ft.FontWeight.W_600),
                    ], spacing=8),
                    ft.Divider(height=6, color=ft.Colors.WHITE_10),
                    *mod_rows,
                ], spacing=6, tight=True),
            ),
            ft.Container(height=4),
            settings_result,
        ], spacing=0, tight=True, width=460, scroll=ft.ScrollMode.AUTO, height=580)

        dlg = ft.AlertDialog(
            title=ft.Row(controls=[
                ft.Icon(ft.Icons.SETTINGS, color=ft.Colors.BLUE_200, size=20),
                ft.Text("Настройки приложения", weight=ft.FontWeight.BOLD),
            ], spacing=8),
            content=content_col,
            actions=[
                ft.Button(content=ft.Text("Сохранить"), icon=ft.Icons.CHECK,
                          on_click=_save_settings),
                ft.OutlinedButton(content=ft.Text("Отмена"),
                                  on_click=lambda _: (page.pop_dialog(), page.update())),
            ],
            actions_alignment=ft.MainAxisAlignment.END,
        )
        page.show_dialog(dlg)
        page.update()

    settings_btn = ft.IconButton(
        icon=ft.Icons.SETTINGS, tooltip="Настройки приложения",
        icon_color=ft.Colors.WHITE_70, icon_size=22,
        on_click=on_settings,
    )

    appbar = ft.Container(
        height=56, bgcolor=ft.Colors.BLUE_GREY_900,
        padding=ft.Padding.symmetric(horizontal=20, vertical=8),
        content=ft.Row(
            controls=[
                ft.Image(src="logo.png", fit=ft.BoxFit.CONTAIN, height=40),
                ft.Container(expand=True),
                ft.Container(
                    content=start_stop_btn,
                    width=130, height=38,
                ),
                ft.Container(width=8),
                mach_appbar_icon,
                ft.Container(width=4),
                metrics_btn,
                perspective_btn,
                calibrate_btn,
                settings_btn,
            ],
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        ),
    )

    _raw_cfg = copy.deepcopy(_raw_boot)
    _app_version = _raw_cfg.get("app", {}).get("version", "")

    def _show_hotkeys(e=None) -> None:
        """Открывает справку по горячим клавишам."""
        rows = []
        for label, key in HOTKEYS:
            if not label and not key:
                rows.append(ft.Divider(height=8, color=ft.Colors.WHITE_10))
                continue
            rows.append(
                ft.Row(controls=[
                    ft.Text(label, size=13, width=200, color=ft.Colors.WHITE_70),
                    ft.Container(
                        content=ft.Text(key, size=12, weight=ft.FontWeight.W_600),
                        padding=ft.Padding.symmetric(horizontal=8, vertical=2),
                        border_radius=4,
                        bgcolor=ft.Colors.with_opacity(0.1, ft.Colors.WHITE),
                        border=ft.Border.all(1, ft.Colors.WHITE_24),
                    ),
                ], spacing=12, alignment=ft.MainAxisAlignment.SPACE_BETWEEN)
            )
        dlg = ft.AlertDialog(
            title=ft.Row(controls=[
                ft.Icon(ft.Icons.KEYBOARD, color=ft.Colors.BLUE_200, size=20),
                ft.Text("Горячие клавиши", weight=ft.FontWeight.BOLD),
            ], spacing=8),
            content=ft.Column(controls=rows, spacing=8, tight=True, width=340),
            actions=[ft.Button(content=ft.Text("Закрыть"), on_click=lambda _: (page.pop_dialog(), page.update()))],
            actions_alignment=ft.MainAxisAlignment.END,
        )
        page.show_dialog(dlg)
        page.update()

    hotkey_btn = ft.IconButton(
        icon=ft.Icons.HELP_OUTLINE, tooltip="Горячие клавиши (?)",
        icon_color=ft.Colors.WHITE_38, icon_size=18,
        on_click=_show_hotkeys,
    )

    version_label = ft.Text(
        _app_version, size=11, color=ft.Colors.WHITE_38,
        italic=True, weight=ft.FontWeight.W_500,
    )

    statusbar = ft.Container(
        height=32, bgcolor=ft.Colors.with_opacity(0.3, ft.Colors.BLACK),
        padding=ft.Padding.symmetric(horizontal=20),
        content=ft.Row(
            controls=[
                status_state,
                ft.VerticalDivider(width=1, color=ft.Colors.WHITE_10),
                status_fps,
                ft.VerticalDivider(width=1, color=ft.Colors.WHITE_10),
                status_source,
                ft.VerticalDivider(width=1, color=ft.Colors.WHITE_10),
                status_mods,
                ft.Container(expand=True),
                hotkey_btn,
                ft.VerticalDivider(width=1, color=ft.Colors.WHITE_10),
                version_label,
            ],
            spacing=12, vertical_alignment=ft.CrossAxisAlignment.CENTER,
        ),
    )

    video_area = ft.Container(
        expand=True,
        bgcolor=ft.Colors.with_opacity(0.4, ft.Colors.BLACK),
        padding=ft.Padding.all(16),
        alignment=ft.Alignment.CENTER,
        content=ft.Column(
            controls=[video_stack],
            scroll=ft.ScrollMode.AUTO,
            horizontal_alignment=ft.CrossAxisAlignment.CENTER,
            expand=True,
        ),
    )

    playback_bar = ft.Container(
        height=48,
        bgcolor=ft.Colors.with_opacity(0.5, ft.Colors.BLACK),
        border=ft.Border.only(top=ft.BorderSide(1, ft.Colors.WHITE_10)),
        padding=ft.Padding.symmetric(horizontal=16),
        visible=False,
        content=ft.Row(
            controls=[
                pause_btn,
                ft.VerticalDivider(width=1, color=ft.Colors.WHITE_10),
                capture_btn,
                ft.VerticalDivider(width=1, color=ft.Colors.WHITE_10),
                pin_btn,
                ft.Container(expand=True),
                restart_btn,
                ft.VerticalDivider(width=1, color=ft.Colors.WHITE_10),
                zoom_group,
                ft.VerticalDivider(width=1, color=ft.Colors.WHITE_10),
                machine_btn_wrap,
                ft.VerticalDivider(width=1, color=ft.Colors.WHITE_10),
                transform_btn_wrap,
            ],
            spacing=8,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        ),
    )

    video_column = ft.Column(
        controls=[video_area, transform_panel, machine_panel, playback_bar],
        spacing=0, expand=True,
    )

    body = video_column

    page.add(ft.Column(controls=[appbar, body, statusbar], spacing=0, expand=True))

    if config.source.type == "camera" and config.source.camera.index >= 0:
        cam_dd.options.append(
            ft.dropdown.Option(str(config.source.camera.index),
                               f"Камера {config.source.camera.index}")
        )
        cam_dd.value = str(config.source.camera.index)

    if config.source.file.path:
        asyncio.ensure_future(_update_file_info(config.source.file.path))

    async def _on_keyboard(e: ft.KeyboardEvent) -> None:
        """Обрабатывает клавиши с приоритетом остановки Escape."""
        k = e.key
        if k in ("Escape", "Esc"):
            await _on_stop(e)
            return
        ctrl = e.ctrl or e.meta

        if k == "?" or (k == "/" and e.shift):
            _show_hotkeys()
            return

        if ctrl and k == "Enter":
            await on_start_stop(e)
            return

        if k == " ":
            if engine.running:
                on_pause(e)
            return

        if ctrl and e.shift and k.upper() == "C":
            if engine.running:
                await asyncio.sleep(0.05)
                on_capture(e)
            return

        if ctrl and e.shift and k.upper() == "P":
            if engine.running:
                on_pin(e)
            return

        if ctrl and e.shift and k.upper() == "T":
            if engine.running:
                on_toggle_transform(e)
            return

        if ctrl and e.shift and k.upper() == "X":
            if engine.running:
                await on_restart(e)
            return

        if ctrl and e.shift and k.upper() == "M":
            if engine.running:
                on_toggle_machine(e)
            return

        if machine_panel.visible and motion.connected:
            if busy:
                return
            if k == "Arrow Left":
                await _mach_jog("x", -_jog_step[0])
                return
            if k == "Arrow Right":
                await _mach_jog("x", _jog_step[0])
                return
            if k == "Arrow Up":
                await _mach_jog("z", _jog_step[0])
                return
            if k == "Arrow Down":
                await _mach_jog("z", -_jog_step[0])
                return
            if k == "Page Up":
                await _mach_jog("y", _jog_step[0])
                return
            if k == "Page Down":
                await _mach_jog("y", -_jog_step[0])
                return
            if k == "Home":
                await _mach_jog("a", -_jog_step[0])
                return
            if k == "End":
                await _mach_jog("a", _jog_step[0])
                return

    page.on_keyboard_event = _on_keyboard

    async def on_disconnect(e) -> None:
        """Останавливает оборудование и видео при закрытии сеанса."""
        cancelled.set()
        try:
            await asyncio.to_thread(motion.disconnect)
        finally:
            engine.stop()

    page.on_disconnect = on_disconnect
    log.info("=== UI ready ===")


def _ui_snapshot_from_config(config) -> dict:
    """Извлекает параметры для сравнения с выбором в интерфейсе.

    Args:
        config: Настройки запуска.
    """
    return {
        "type": config.source.type,
        "cam_idx": config.source.camera.index,
        "file_path": config.source.file.path,
        "loop": config.source.file.loop,
        "mods": list(config.neural.mods),
    }


if __name__ == "__main__":
    ft.run(main)
