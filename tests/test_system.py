"""Проверки на штатном симуляторе Pibot и синтетических кадрах."""

import asyncio
import json
from pathlib import Path
from threading import Event
from time import monotonic
from unittest.mock import MagicMock

import numpy as np
import pytest

import gui
from __core.__camera.__neural.base import FrameContext
from __core.__camera.__neural.calibration import CalibrationPoint, PerspectiveCalibrator
from __core.__camera.__neural.manager import NeuralManager
from __core.__camera.__neural.mods.__particle_centers_grid import Mod as Grid
from __core.__camera.__neural.mods.__particle_centers_nearest import Mod as Nearest
from __core.__movement import Motion
from __core.__movement.cycle import fresh_target, run_cycle


@pytest.fixture
def config():
    """Подготавливает профиль симуляции с сеткой из двух ячеек."""
    cfg = json.loads(Path("config.json").read_text())["movement"]
    cfg.update(simulate=True, hardware_verified=False, vacuum_offset_x=-4, vacuum_offset_z=-1)
    cfg["cycle"].update(dwell_s=0, settle_s=0, search_timeout_s=0.1, align_a=False)
    cfg["grid"].update(rows=1, cols=2, col_spacing=2)
    return cfg


@pytest.fixture
def machine(config):
    """Открывает симулятор на время теста и закрывает его."""
    device = Motion(config)
    device.connect()
    try:
        yield device
    finally:
        device.disconnect()


def frame():
    """Формирует свежее наблюдение для проверки цикла."""
    return dict(
        captured_at=monotonic(),
        particle_nearest=dict(x=6, y=4, angle=0, tid=1, stable=True, side="top", unit="mm"),
    )


def test_cycle(machine):
    """Проверяет две выкладки и порядок команд помпы."""
    sim = machine._session.core.sim
    assert run_cycle(machine, frame, Event(), lambda _: None) == 2
    assert machine.grid["finished"]
    assert machine.position == {"x": 2, "z": 0, "y": -10, "a": 0}
    assert [s for s in sim.lines if s.startswith("M")] == ["M64 P0", "M65 P0"] * 2
    assert any("X2.0000 Z3.0000" in s for s in sim.lines)
    assert not any("$H" in s or "G10" in s for s in sim.lines)


def test_stop_blocks_moves(machine):
    """Проверяет оба сигнала остановки и запрет дальнейшего движения."""
    sim = machine._session.core.sim
    machine.stop()
    assert b"!" in sim.raw and b"\x85" in sim.raw
    with pytest.raises(RuntimeError):
        machine.move_relative("x", 1, 200)
    assert not machine.connected


def test_cancel_before_pickup(machine):
    """Проверяет отмену до включения вакуума."""
    cancel = Event()
    cancel.set()
    with pytest.raises(RuntimeError):
        run_cycle(machine, frame, cancel, lambda _: None)
    assert machine.grid_coords() == (0, 0)
    assert not machine._session.core.sim.outputs


def test_failure_does_not_consume_slot(machine):
    """Проверяет откат ячейки при заблокированном ходе."""
    machine.move_relative("y", -1, 700)
    assert "F180.0" in machine._session.core.sim.lines[-1]
    machine.move_to(y=-15, feed=150)
    with pytest.raises(ValueError):
        machine.step_grid(700)
    assert machine.grid_coords() == (0, 0)


@pytest.mark.parametrize(
    "axis,delta,feed",
    [
        ("b", 1, 200),
        ("y", -3, 100),
        ("x", 200, 200),
        ("x", float("nan"), 200),
        ("z", 1, float("inf")),
        ("a", 1, 0),
    ],
)
def test_bad_command(machine, axis, delta, feed):
    """Проверяет отказ до отправки некорректной команды."""
    with pytest.raises(ValueError):
        machine.move_relative(axis, delta, feed)
    assert not any(s.startswith("G53") for s in machine._session.core.sim.lines)


def test_hardware_locked(config):
    """Исключает запуск оборудования без явного согласия."""
    config["simulate"] = False
    with pytest.raises(RuntimeError):
        Motion(config).connect(allow_unlock=True)
    config["hardware_verified"] = True
    with pytest.raises(RuntimeError):
        Motion(config).connect()


def test_alarm(machine):
    """Проверяет блокировку сеанса при аварии."""
    machine._session.core.sim.state = "Alarm"
    with pytest.raises(RuntimeError):
        machine.move_relative("z", 1, 300)
    assert not machine.connected


def test_old_frame(machine):
    """Проверяет таймаут при повторе старого кадра."""
    stale = frame()
    with pytest.raises(TimeoutError):
        run_cycle(machine, lambda: stale, Event(), lambda _: None)
    assert machine.grid_coords() == (0, 0)
    assert not machine._session.core.sim.outputs


def test_homography_and_tracking():
    """Сверяет смещение от центра мишени и отбрасывание прогноза."""
    grid = Grid()
    points = [
        CalibrationPoint(x, y, 10 + x / 10, 20 - y / 5)
        for x, y in ((0, 0), (200, 0), (0, 100), (200, 100))
    ]
    grid._calibration = PerspectiveCalibrator.compute(points)
    grid._use_perspective = grid._cfg_loaded = True
    image = np.zeros((100, 200, 3), np.uint8)
    ctx = FrameContext(0, "file", "", 200, 100, 1)
    particle = dict(
        cx=130, cy=55, w=8, h=10, angle=0, side="top", tid=2, stability=0.8, predicted=False
    )
    ctx.shared["particle_centers"] = [particle]
    grid.apply(image, ctx)
    nearest = Nearest()
    nearest.apply(image, ctx)
    ctx.shared["captured_at"] = monotonic()
    target = fresh_target(ctx.shared, 0)
    assert (target["x"], target["y"]) == (3, -1)
    particle["predicted"] = True
    nearest.apply(image, ctx)
    assert fresh_target(ctx.shared, 0) is None


def test_blank_frame():
    """Проверяет все модули на пустом изображении."""
    manager = NeuralManager(NeuralManager.list_available())
    try:
        ctx = FrameContext(25, "file", "blank", 640, 480, 1)
        manager.apply(np.zeros((480, 640, 3), np.uint8), ctx)
        assert not ctx.shared.get("particle_nearest")
        assert all(m["errors"] == 0 for m in manager.metrics.snapshot()["mods"])
    finally:
        manager.shutdown()


def test_build_gui():
    """Собирает дерево Flet без окна и подключения устройств."""
    page = MagicMock()
    asyncio.run(gui.main(page))
    page.add.assert_called_once()


def test_pibot_revision():
    """Обнаруживает установку другой ветки с тем же номером версии."""
    from importlib.metadata import distribution

    direct = json.loads(distribution("grbl-core").read_text("direct_url.json") or "{}")
    revision = direct.get("vcs_info", {}).get("commit_id")
    assert revision and "@" + revision in Path("requirements.txt").read_text(), (
        "Восстановите закреплённый SHA по инструкции DEVELOPER.md"
    )


def test_gui_controls(config, monkeypatch):
    """Проверяет подключение, раскладку осей и Escape через события Flet."""
    from types import SimpleNamespace

    device = Motion(config)
    monkeypatch.setattr(gui, "Motion", lambda _: device)

    async def drive():
        """Вызывает обработчики локальной страницы без системного окна."""
        page = MagicMock()
        await gui.main(page)
        root = page.add.call_args.args[0]
        panel = root.controls[1].controls[2]
        panel.visible = True
        buttons = panel.content.controls[0].controls
        link = next(b for b in buttons if getattr(b, "tooltip", None) == "Подключить")
        await link.on_click(None)
        assert device.connected
        for key in ["Arrow Right", "Arrow Up", "Page Down", "End"]:
            await page.on_keyboard_event(SimpleNamespace(key=key, ctrl=False, meta=False))
        assert device.position == dict(x=1, y=-1, z=1, a=1)
        await page.on_keyboard_event(SimpleNamespace(key="Escape"))
        assert not device.connected
        await page.on_disconnect(None)
        assert not device.session_open

    try:
        asyncio.run(drive())
    finally:
        device.disconnect()


def test_unconfirmed_motion(machine, monkeypatch):
    """Блокирует дальнейший ход, если Idle получен без перемещения."""
    monkeypatch.setattr(machine._session.core, "move_to", lambda *args, **kwargs: None)
    with pytest.raises(RuntimeError, match="Не подтверждена"):
        machine.move_relative("x", 1, 200)
    assert not machine.connected


def test_invalid_projection():
    """Исключает подмену вырожденной проекции нулевым смещением."""
    with pytest.raises(ValueError):
        PerspectiveCalibrator.apply(np.zeros((3, 3)), 10, 10)


def test_lost_pin():
    """Не заменяет отсутствующую закреплённую цель соседним кристаллом."""
    ctx = FrameContext(25, "file", "", 100, 100, 1)
    ctx.shared.update(
        particle_pin={"active": True, "tid": 9},
        particle_centers=[dict(tid=1, cx=10, cy=5, side="top")],
    )
    Nearest().apply(np.zeros((100, 100, 3), np.uint8), ctx)
    assert ctx.shared.get("particle_nearest") is None


def test_synthetic_image_to_pibot():
    """Проверяет весь путь от светлого квадрата до X/Z штатного симулятора."""
    settings = json.loads(Path("config.json").read_text())
    motion = Motion(dict(settings["movement"], simulate=True))
    manager = NeuralManager(settings["neural"]["mods"])
    try:
        manager.set_mod_isolation("__particle_centers", isolate=True, timeout_s=2)
        for i in range(5):
            image = np.full((480, 640, 3), 25, dtype=np.uint8)
            image[220:235, 350:365] = 245
            ctx = FrameContext(25, "file", "synthetic", 640, 480, i)
            manager.apply(image, ctx)
        target = fresh_target(dict(ctx.shared, captured_at=monotonic()), 0)
        assert abs(target["px_x"] - 357) <= 1 and abs(target["px_y"] - 227) <= 1
        overlay = ctx.shared["particle_movement"]
        motion.connect()
        motion.move_to_crystal(target["x"], target["y"], 300)
        assert motion.position["y"] == 0
        assert motion.position["x"] == pytest.approx(overlay["tube_target_x"], abs=0.001)
        assert motion.position["z"] == pytest.approx(overlay["tube_target_z"], abs=0.001)
    finally:
        manager.shutdown()
        motion.disconnect()


def test_stopping_during_transfer_keeps_cursor(machine):
    """Проверяет остановку с удерживаемой деталью до команды выкладки."""
    cancel = Event()

    def cancel_transfer(stage):
        """Имитирует отмену оператором после подъёма захвата.

        Args:
            stage: Сообщение о текущей фазе цикла.
        """
        if stage == "Перенос в ячейку":
            cancel.set()
            machine.stop()

    with pytest.raises(RuntimeError):
        run_cycle(machine, frame, cancel, cancel_transfer)
    assert machine.grid_coords() == (0, 0)
    assert machine._session.core.sim.outputs[0]
    assert not machine.connected
