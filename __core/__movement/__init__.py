"""Управление станком в машинных координатах MPos."""

import math
from contextlib import contextmanager
from threading import RLock

from .transport import PiBot


class Motion:
    """Координирует шаги, сетку и вакуум без очереди движений."""

    def __init__(self, config):
        """Инициализирует профиль без открытия USB.

        Args:
            config: Раздел movement из config.json.
        """
        self._lock = RLock()
        self._session = None
        self.position = {}
        self.armed = False
        self.configure(config)

    def configure(self, config):
        """Проверяет пределы осей, высоты и геометрию сетки.

        Args:
            config: Раздел movement из config.json.
        """
        if self._session:
            raise RuntimeError("Сначала отключите GRBL")
        self.simulate = config.get("simulate", True)
        if type(self.simulate) is not bool:
            raise ValueError("simulate должен быть true или false")
        self.config = dict(config, simulate=self.simulate)
        self.limits = config.get("limits", {})
        for axis in "xyza":
            lo, hi = self.limits[axis]
            if not (math.isfinite(lo) and math.isfinite(hi) and lo < hi):
                raise ValueError(f"Границы {axis}")
        self.safe_y = float(config["cycle"]["safe_y"])
        if not self.limits["y"][0] < self.safe_y <= self.limits["y"][1]:
            raise ValueError("Некорректная безопасная высота")
        cycle = config["cycle"]
        if not self.limits["y"][0] <= cycle["pickup_y"] < self.safe_y:
            raise ValueError("Проверьте высоту захвата Y")
        for key in ("dwell_s", "settle_s", "search_timeout_s"):
            if not 0 <= cycle[key] <= 60:
                raise ValueError(key)
        for key in ("feed_speed", "feed_speed_slow"):
            if not 1 <= config[key] <= 1500:
                raise ValueError(key)
        self.colba = config["colba"].copy()
        if (
            not all(math.isfinite(self.colba[k]) for k in "xzrh")
            or min(self.colba["r"], self.colba["h"]) <= 0
        ):
            raise ValueError("Размеры колбы")
        if not all(math.isfinite(config[k]) for k in ("vacuum_offset_x", "vacuum_offset_z")):
            raise ValueError("Смещение трубки")
        self.grid = config["grid"].copy()
        for key in ("rows", "cols"):
            if type(self.grid[key]) is not int or self.grid[key] < 1:
                raise ValueError(key)
        for key in ("row_spacing", "col_spacing"):
            if not 0 < self.grid[key] < math.inf:
                raise ValueError(key)
        self.grid_reset()
        for axis, key, spacing in (("x", "cols", "col_spacing"), ("z", "rows", "row_spacing")):
            lo, hi = self.limits[axis]
            if not lo <= 0 <= (self.grid[key] - 1) * self.grid[spacing] <= hi:
                raise ValueError("Сетка выходит за пределы стола")

    @property
    def session_open(self):
        """Проверяет наличие сеанса, включая остановленный."""
        return self._session is not None

    @property
    def connected(self):
        """Проверяет готовность канала без разрешения на движение."""
        return self._session is not None and not self._session.stopped.is_set()

    @contextmanager
    def exclusive(self):
        """Резервирует станок без накопления очереди команд.

        Raises:
            RuntimeError: Станок уже занят другим потоком.
        """
        if not self._lock.acquire(blocking=False):
            raise RuntimeError("Станок занят")
        try:
            yield
        finally:
            self._lock.release()

    def connect(self, *, allow_unlock=False):
        """Открывает сеанс и сверяет начальный MPos без перемещения.

        Args:
            allow_unlock: Разовое согласие оператора на отправку $X при подключении.

        Raises:
            RuntimeError: Не выполнены условия подключения или контроллер не готов.
        """
        with self.exclusive():
            if self._session:
                raise RuntimeError("Сначала отключите текущий сеанс")
            if not self.simulate and (
                self.config.get("hardware_verified") is not True or not allow_unlock
            ):
                raise RuntimeError("Проверьте профиль и подтвердите разблокировку PiBot")
            session = PiBot(self.config)
            self._session = session
            try:
                session.connect()
                self.get_position()
                self.armed = self.simulate
            except Exception:
                self.disconnect()
                raise

    def confirm_position(self):
        """Разрешает команды после сверки оператором машинных координат."""
        with self.exclusive():
            self._validate_position(self.get_position())
            self.armed = True

    def _validate_position(self, point):
        """Проверяет абсолютные координаты по границам профиля.

        Args:
            point: Машинные координаты X/Y/Z в мм и A в градусах.
        """
        for k, (low, high) in self.limits.items():
            if not low <= point[k] <= high:
                raise ValueError(f"{k.upper()} вне границ [{low}, {high}]")

    def stop(self):
        """Блокирует команды и запрашивает торможение вне очереди."""
        self.armed = False
        session = self._session
        if session:
            session.stop()

    def disconnect(self):
        """Останавливает сеанс, закрывает порт и очищает координаты."""
        try:
            self.stop()
        finally:
            with self._lock:
                session, self._session = self._session, None
                if session:
                    session.close()
                self.position = {}

    def _require(self):
        """Возвращает активный сеанс или прерывает операцию."""
        if not self.connected:
            raise RuntimeError("Нет активного сеанса GRBL")
        return self._session

    def get_position(self):
        """Запрашивает свежий MPos и блокирует сеанс при ошибке.

        Returns:
            Копия координат в машинной системе отсчёта.
        """
        with self.exclusive():
            session = self._require()
            try:
                self.position = session.position()
                return self.position.copy()
            except Exception:
                self.stop()
                raise

    def _move(self, coords, feed, relative=False):
        """Проверяет весь переход и отправляет одну абсолютную команду.

        Args:
            coords: Выбранные оси в мм или градусах для A.
            feed: Подача в мм/мин или градусах/мин для A.
            relative: Считать значения смещениями от свежего MPos.

        Raises:
            ValueError: Недопустимая ось, подача, высота или конечная точка.
        """
        with self.exclusive():
            if not coords or not coords.keys() <= set("xyza") or any(len(k) != 1 for k in coords):
                raise ValueError("Нужны оси X, Y, Z или A")
            if not self.armed:
                raise RuntimeError("Подтвердите исходную позицию")
            if not 1 <= feed <= 1500:
                raise ValueError("Подача вне диапазона")
            start = self.get_position()
            target = start.copy()
            for k, v in coords.items():
                target[k] = round(v + (start[k] if relative else 0), 4)
            self._validate_position(start)
            self._validate_position(target)
            delta = {k: round(target[k] - start[k], 4) for k in coords}
            delta = {k: v for k, v in delta.items() if v}
            if not delta:
                return
            if len(delta) > 1 and not delta.keys() <= {"x", "z"}:
                raise ValueError("Y и A перемещаются отдельными шагами")
            if "y" not in delta and start["y"] < self.safe_y:
                raise ValueError("Сначала поднимите Y до безопасной высоты")
            if "y" in delta:
                feed = min(feed, 180)
            duration = math.hypot(*delta.values()) * 60 / feed
            try:
                self.position = self._require().move({k: target[k] for k in delta}, feed, duration)
            except Exception:
                self.stop()
                raise

    def move_to(self, *, feed, **coords):
        """Перемещает указанные оси в машинные координаты.

        Args:
            feed: Подача в мм/мин или градусах/мин для A.
            coords: Выбранные оси в мм или градусах для A.
        """
        self._move(coords, feed)

    def move_relative(self, axis, delta, feed):
        """Выполняет одиночный шаг с ограничением ручного хода Y.

        Args:
            axis: Ось X, Y, Z или A.
            delta: Знаковый шаг в мм или градусах.
            feed: Подача в мм/мин или градусах/мин для A.

        Raises:
            ValueError: Ручной шаг Y превышает 2 мм.
        """
        if axis.lower() == "y" and abs(delta) > 2:
            raise ValueError("Ручной шаг Y ограничен 2 мм")
        self._move({axis.lower(): delta}, feed, relative=True)

    def move_to_crystal(self, x, y, feed):
        """Совмещает трубку с целью одним перемещением X/Z.

        Args:
            x: Смещение цели по X камеры в мм.
            y: Вторая координата камеры в мм, направленная по Z стола.
            feed: Подача в мм/мин или градусах/мин для A.
        """
        if not self.simulate and self.config.get("vision_verified") is not True:
            raise RuntimeError("Проверьте привязку камеры к X/Z")
        self._move(
            {"x": x + self.config["vacuum_offset_x"], "z": y + self.config["vacuum_offset_z"]},
            feed,
            relative=True,
        )

    def set_pump(self, on):
        """Переключает выход помпы после подтверждения позиции.

        Args:
            on: Требуемое состояние.
        """
        with self.exclusive():
            if not self.armed:
                raise RuntimeError("Подтвердите исходную позицию")
            try:
                self._require().pump(on)
            except Exception:
                self.stop()
                raise

    def is_in_working_zone_local(self):
        """Проверяет положение захвата внутри колбы по последнему MPos."""
        p, c = self.position, self.colba
        return bool(
            p
            and p["y"] < c["h"] + self.config["cycle"]["pickup_y"]
            and math.hypot(p["x"] - c["x"], p["z"] - c["z"]) <= c["r"]
        )

    def grid_coords(self):
        """Возвращает X и Z текущей ячейки в миллиметрах.

        Returns:
            Пара X/Z в миллиметрах.
        """
        g = self.grid
        return g["current_col"] * g["col_spacing"], g["current_row"] * g["row_spacing"]

    def grid_reset(self):
        """Возвращает курсор в первую ячейку без движения."""
        with self.exclusive():
            self.grid.update(current_row=0, current_col=0, finished=False)

    def grid_next(self):
        """Продвигает курсор по строкам и отмечает конец сетки.

        Returns:
            True при переходе или False на последней ячейке.
        """
        with self.exclusive():
            g = self.grid
            row, col = divmod(g["current_col"] + 1, g["cols"])
            if g["current_row"] + row >= g["rows"]:
                g["finished"] = True
                return False
            g.update(current_row=g["current_row"] + row, current_col=col)
            return True

    def move_to_grid(self, feed):
        """Перемещает поднятый захват над текущей ячейкой.

        Args:
            feed: Подача в мм/мин или градусах/мин для A.
        """
        with self.exclusive():
            if self.grid["finished"]:
                raise ValueError("Сетка пройдена")
            x, y = self.grid_coords()
            self.move_to(x=x, z=y, feed=feed)

    def step_grid(self, feed):
        """Переходит к следующей ячейке с откатом курсора при ошибке.

        Args:
            feed: Подача в мм/мин или градусах/мин для A.

        Returns:
            Результат перехода или сообщение о завершении сетки.
        """
        with self.exclusive():
            before = self.grid.copy()
            if not self.grid_next():
                return "Сетка пройдена"
            try:
                self.move_to_grid(feed)
            except Exception:
                self.grid = before
                raise
            return "OK"
