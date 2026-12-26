"""Единственное место зависимости приложения от публичного API Pibot."""

from math import isfinite
from threading import Event

from grbl_core import GrblCore, GrblError


class PiBot:
    """Управляет одним сеансом FluidNC. Стоп защёлкивается до переподключения."""

    def __init__(self, config):
        """Создаёт клиент FluidNC и проверяет профиль вертикальной оси.

        Args:
            config: Раздел movement из config.json.
        """
        self.stopped = Event()
        self.core = GrblCore(
            port=config["port"],
            simulate=config["simulate"],
            controller="fluidnc",
            auto_load_limits=False,
        )
        # Загружаем явно, чтобы ошибка чтения границ не осталась только в логе ядра.
        if not config["simulate"] and self.core.limits_file.exists():
            self.core.load_limits()
        self.core.on_alarm = self._alarm
        if not self.core.axis("Y").fragile or self.core.pump_mode not in {
            "digital",
            "relay",
            "coolant",
        }:
            raise ValueError("Проверьте профиль оси Y и режим вакуума PiBot")

    def _alarm(self, message):
        """Блокирует дальнейшие команды по сигналу ALARM.

        Args:
            message: Текст сообщения.
        """
        self.stopped.set()

    def connect(self):
        """Открывает канал, проверяет тип прошивки и выбирает миллиметры.

        Raises:
            RuntimeError: Не выполнены условия подключения или контроллер не готов.
        """
        self.core.connect()  # Публичный API Pibot отправляет $X при подключении.
        if self.stopped.is_set() or self.core.get_snapshot()["firmware_kind"] != "fluidnc":
            raise GrblError("Ожидался активный контроллер FluidNC")
        self.core.command("G21")

    def stop(self):
        """Запрашивает торможение программы и отменяет ручной ход."""
        self.stopped.set()
        try:
            self.core.abort_program()  # Feed hold для G1, не ждать очереди команд.
        finally:
            self.core.stop()  # Отмена jog — отдельный realtime-байт.

    def close(self):
        """Освобождает потоки ядра и порт контроллера."""
        self.core.close()

    def position(self):
        """Требует свежий Idle и четыре конечные координаты MPos.

        Returns:
            Словарь x, y, z в мм и a в градусах.

        Raises:
            GrblError: Нет свежего Idle или полного MPos.
        """
        status = self.core.refresh_status()
        if self.stopped.is_set() or status.state != "Idle" or self.core.last_alarm:
            raise GrblError(self.core.last_alarm or f"Станок не готов: {status.state}")
        if "|MPos:" not in status.raw:
            raise GrblError("Требуется машинный отчёт MPos")
        values = status.raw.split("|MPos:")[1].split("|")[0].rstrip(">").split(",")
        if len(values) < 4 or any(not isfinite(float(v)) for v in values[:4]):
            raise GrblError("Некорректный MPos")
        return {k.lower(): status.mpos[k] for k in "XYZA"}

    def move(self, target, feed, duration):
        """Ждёт Idle и сверяет положение с заданной точкой.

        Args:
            target: Машинные координаты выбранных осей.
            feed: Подача в мм/мин или градусах/мин для A.
            duration: Ожидаемая длительность перемещения в секундах.

        Returns:
            Подтверждённые машинные координаты.
        """
        if self.stopped.is_set():
            raise GrblError("Стоп активен")
        self.core.move_to(
            {k.upper(): v for k, v in target.items()},
            feed=feed,
            wait=True,
            timeout=duration * 2 + 3,
            use_machine_coords=True,
        )
        actual = self.position()
        for k, v in target.items():
            if abs(actual[k] - v) > (0.12 if k == "a" else 0.003):
                raise GrblError(f"Не подтверждена координата {k.upper()}")
        return actual

    def pump(self, on):
        """Передаёт команду вакуумному выходу через ядро.

        Args:
            on: Требуемое состояние.
        """
        if self.stopped.is_set():
            raise GrblError("Стоп активен")
        self.core.set_pump(on)
