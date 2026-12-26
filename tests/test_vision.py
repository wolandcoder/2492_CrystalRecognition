"""Проверяет сопровождение, детекцию и потерю цели без камеры и платы."""

from time import monotonic

import numpy as np
import pytest

from __core.__camera import video_source
from __core.__camera.__neural.base import FrameContext
from __core.__camera.__neural.manager import NeuralManager
from __core.__camera.__neural.mods.__particle_centers import Mod as Detector
from __core.__camera.__neural.mods.__particle_centers import _Det, _Track
from __core.__movement.cycle import fresh_target


def particle(tid, x=320, predicted=False):
    """Формирует наблюдение верхней грани с заданным номером и абсциссой."""
    return dict(
        tid=tid,
        cx=x,
        cy=240,
        w=15,
        h=14,
        angle=1,
        side="top",
        predicted=predicted,
        stability=0.9,
        misses=int(predicted),
    )


@pytest.fixture
def select():
    """Запускает реальную цепочку от запроса оператора до проверки движения."""
    manager = NeuralManager(
        ["__particle_centers_pin", "__particle_centers_grid", "__particle_centers_nearest"]
    )

    def step(particles, request=1, reset=False):
        """Обрабатывает один список треков и возвращает состояние перед движением."""
        ctx = FrameContext(25, "file", "", 640, 480, 1)
        ctx.shared.update(_pin_request=request, particle_centers=particles, scene_reset=reset)
        manager.apply(np.zeros((480, 640, 3), np.uint8), ctx)
        ctx.shared["captured_at"] = monotonic()
        return ctx.shared

    try:
        yield step
        assert not any(mod["errors"] for mod in manager.metrics.snapshot()["mods"])
    finally:
        manager.shutdown()


@pytest.mark.parametrize("reason", ["neighbor", "prediction", "loop", "empty"])
def test_pin_latches_until_operator_release(select, reason):
    """Не передаёт закрепление соседу и блокирует повторное появление до сброса."""
    assert fresh_target(select([particle(1)]), 0)["tid"] == 1
    observations = {
        "neighbor": [particle(2, 330)],
        "empty": [],
        "loop": [particle(1)],
        "prediction": [particle(1, predicted=True)],
    }
    state = select(observations[reason], reset=reason == "loop")
    assert state["particle_pin"]["just_lost"]
    assert state["particle_pin"]["tid"] == 1
    assert fresh_target(state, 0) is None
    for i in range(2, 22):
        state = select([])
        assert state["particle_pin"]["lost_frames"] == i
        assert not state["particle_pin"]["just_lost"]
    assert fresh_target(select([particle(1)]), 0) is None
    assert fresh_target(select([particle(2)], request=0), 0)["tid"] == 2


def test_corrupt_selection_does_not_pass_pin(select):
    """Отбрасывает подмену номера и отсутствие ответа модуля ПИН."""
    state = select([particle(1)])
    state["particle_nearest"]["tid"] = 2
    assert fresh_target(state, 0) is None
    state["particle_pin"]["tid"] = 2
    assert fresh_target(state, 0) is None
    state.pop("particle_pin")
    assert fresh_target(state, 0) is None


def test_nearest_filters_before_ranking(select):
    """Отбрасывает прогноз у центра до выбора наблюдаемого соседа."""
    state = select([particle(1, predicted=True), particle(2, 345)], request=0)
    assert fresh_target(state, 0)["tid"] == 2


def test_angle_wrap():
    """Усредняет 179° и 1° через ноль с периодом 180°."""
    track = _Track(_Det(0, 0, 10, 10, 179, 100, 1, "top", 1))
    track.update(_Det(0, 0, 10, 10, 1, 100, 1, "top", 1), 0.1)
    assert min(track.angle, 180 - track.angle) < 1


@pytest.mark.parametrize("gray, square", [(90, False), (25, True)])
def test_hud_and_static_object(gray, square):
    """Проверяет старый порядок HUD и видимость неподвижного объекта 80 кадров."""
    manager = NeuralManager(["__hud_info", "__particle_centers"])
    try:
        manager.set_mod_isolation("__particle_centers", isolate=True, timeout_s=2)
        for i in range(1, 81):
            frame = np.full((480, 640, 3), gray, np.uint8)
            if square:
                frame[220:235, 350:365] = 245
            ctx = FrameContext(41.9, "file", "synthetic.mp4", 640, 480, i)
            manager.apply(frame, ctx)
            if i >= 5:
                assert len(ctx.shared["particle_centers_stable"]) == int(square)
        assert not any(m["errors"] for m in manager.metrics.snapshot()["mods"])
    finally:
        manager.shutdown()


def test_macro_separates_neighbors_and_restarts():
    """Проверяет соседние грани на шумном фоне, исходный масштаб и смену сцены."""
    rng = np.random.default_rng(42)
    detector = Detector()
    for i in range(9):
        im = rng.integers(30, 95, (720, 1280, 3), dtype=np.uint8)
        im[200:320, 400:520] = 235
        im[200:320, 526:646] = (85, 145, 190)
        ctx = FrameContext(25, "file", "", 1280, 720, i)
        ctx.shared["scene_reset"] = i == 5
        detector.apply(im, ctx)
        obs = ctx.shared["particle_centers_stable"]
        if i == 4:
            ids = {p["tid"] for p in obs}
            assert len(ids) == 2
            assert sorted(p["cx"] for p in obs) == pytest.approx([460, 586], abs=3)
        if i == 5:
            assert not obs
    assert len(obs) == 2 and ids.isdisjoint(p["tid"] for p in obs)


def test_loop_marks_first_replayed_frame(monkeypatch):
    """Сообщает о перемотке ровно на первом кадре следующего прохода."""

    class Capture:
        """Имитирует однокадровую запись."""

        def __init__(self, path):
            """Создаёт новый поток из одного кадра."""
            self.frames = iter([(True, object())])

        def read(self):
            """Возвращает очередной кадр или конец записи."""
            return next(self.frames, (False, None))

        def isOpened(self):
            """Подтверждает готовность тестового источника."""
            return True

        def release(self):
            """Закрывает имитацию источника."""

    monkeypatch.setattr(video_source.cv2, "VideoCapture", Capture)
    src = video_source.FileVideoSource("synthetic", True)
    assert not src.read().restarted
    assert src.read().restarted


def test_circuit_and_shutdown(monkeypatch):
    """Пропускает 30 кадров после ошибки и закрывает модуль однократно."""
    manager = NeuralManager(["__hud_info"])
    calls, closed = [], []

    def fail_once(frame, ctx):
        """Создаёт исключение только на первом кадре."""
        calls.append(ctx.frame_index)
        if len(calls) == 1:
            raise RuntimeError("test")
        return frame

    mod = manager._mods[0].mod
    monkeypatch.setattr(mod, "apply", fail_once)
    monkeypatch.setattr(mod, "shutdown", lambda: closed.append(True))
    for i in range(1, 33):
        manager.apply(np.zeros((32, 32, 3), np.uint8), FrameContext(25, "file", "", 32, 32, i))
    manager.shutdown()
    manager.shutdown()
    assert calls == [1, 32] and closed == [True]
