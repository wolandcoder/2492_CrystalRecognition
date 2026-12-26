"""Последовательность захвата без зависимостей от GUI и конкретного ядра."""

from time import monotonic


def fresh_target(frame, since):
    """Отбирает свежую устойчивую цель верхней стороной вверх.

    Args:
        frame: Снимок shared с меткой времени захвата.
        since: Монотонное время последнего движения в секундах.

    Returns:
        Проверенная цель или None для неподходящего наблюдения.
    """
    target = frame.get("particle_nearest")
    timestamp = frame.get("captured_at", 0)
    if not target or timestamp <= since or not 0 <= monotonic() - timestamp <= 0.5:
        return None
    if target.get("unit") != "mm" or target.get("side") != "top" or not target.get("stable"):
        return None
    pin = frame.get("particle_pin") or {}
    request = frame.get("_pin_request")
    if frame.get("scene_reset") or pin.get("blocked") or pin.get("lost_frames") or pin.get("just_lost"):
        return None
    if request and (not pin.get("active") or request != target.get("tid")):
        return None
    if pin.get("active") and (not pin.get("tid") or pin["tid"] != target.get("tid")):
        return None
    return target


def run_cycle(machine, read_frame, cancelled, report):
    """Последовательно переносит цели до заполнения сетки или остановки.

    Args:
        machine: Контроллер перемещений.
        read_frame: Функция получения последнего наблюдения.
        cancelled: Событие остановки оператора.
        report: Обработчик смены этапа.

    Returns:
        Количество завершённых последовательностей без подтверждения датчиком.

    Raises:
        TimeoutError: За время поиска не поступило подходящее наблюдение.
    """
    cfg = machine.config
    cycle = cfg["cycle"]
    feed = cfg["feed_speed"]
    slow = cfg["feed_speed_slow"]
    safe, pickup = cycle["safe_y"], cycle["pickup_y"]

    def pause(seconds):
        """Ожидает выдержку с проверкой отмены и связи.

        Args:
            seconds: Время выдержки в секундах.
        """
        if cancelled.wait(seconds) or not machine.connected:
            raise RuntimeError("Цикл прерван. Проверьте положение и вакуум")

    with machine.exclusive():
        if not machine.simulate and (
            cfg.get("cycle_verified") is not True or cfg.get("vision_verified") is not True
        ):
            raise RuntimeError("Автоцикл требует отдельной приёмки стенда")
        if machine.grid["finished"]:
            raise ValueError("Сетка пройдена")
        start = machine.get_position()
        count = 0
        while not machine.grid["finished"]:
            pause(0)
            report(f"Поиск · ячейка {count + 1}")
            machine.move_to(y=safe, feed=slow)
            machine.move_to(x=start["x"], z=start["z"], feed=feed)
            if cycle["align_a"]:
                machine.move_to(a=start["a"], feed=feed)
            pause(cycle["settle_s"])
            since = monotonic()
            while not (target := fresh_target(read_frame(), since)):
                if monotonic() - since >= cycle["search_timeout_s"]:
                    raise TimeoutError("Нет свежей устойчивой цели")
                pause(0.03)
            pause(0)
            report(f"Захват #{target['tid']}")
            pause(0)
            machine.move_to_crystal(target["x"], target["y"], feed)
            if cycle["align_a"]:
                machine.move_relative("a", -target["angle"], feed)
            pause(0)
            machine.move_to(y=pickup, feed=slow)
            pause(0)
            machine.set_pump(True)
            pause(cycle["dwell_s"])
            machine.move_to(y=safe, feed=slow)
            report("Перенос в ячейку")
            pause(0)
            machine.move_to_grid(feed)
            pause(0)
            machine.move_to(y=pickup, feed=slow)
            pause(0)
            machine.set_pump(False)
            pause(cycle["dwell_s"])
            machine.move_to(y=safe, feed=slow)
            pause(0)
            machine.grid_next()
            count += 1
        return count
