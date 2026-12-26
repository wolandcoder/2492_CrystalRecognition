# Кристалл26 · АРМ захвата кристаллов

Приложение для АО «Болховский завод полупроводниковых приборов». OpenCV находит кристаллы, Flet показывает цель, а GrblCore из ветки Pibot управляет контроллером FluidNC напрямую по USB.

**По умолчанию включена симуляция.** TCP-сервер Mach3 и его макросы удалены. Реальный стенд требует отдельной приёмки. Не используйте демонстрационные пределы для оборудования.

[Интерактивная карта](docs/index.html) · [План команды](ROADMAP.md) · [Архитектура](ARCHITECTURE.md) · [Обновление ядра и допуск стенда](DEVELOPER.md)

## Запуск

Нужны Git и Python 3.11 или новее. Тестовая среда — Python 3.13. Команды выполняются из корня репозитория.

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements-dev.txt
python -m pytest -q
python gui.py
```

Для Windows активируйте окружение через .venv\Scripts\activate. Для загрузки grbl-core нужен доступ к репозиторию Евгения. В Docker сборщик использует Git, штатный Compose запускает режим симуляции с камерой Linux и X11 без проброса контроллера.

Выберите камеру или файл. Нажмите «Старт», откройте панель PiBot и нажмите «Подключить». Метка «Симулятор» означает, что команды работают с виртуальными осями. Проверить цикл без камеры можно тестом python -m pytest -q tests/test_system.py::test_cycle.

## Горячие клавиши (GUI)

| Клавиши | Действие |
|---------|---------|
| `Ctrl/⌘ + Enter` | Старт / Стоп |
| `Пробел` | Пауза кадра |
| `Ctrl/⌘ + Shift + C` | Захват кадра |
| `Ctrl/⌘ + Shift + P` | ПИН (фиксация цели) |
| `Ctrl/⌘ + Shift + T` | Панель трансформации |
| `Ctrl/⌘ + Shift + M` | Панель манипулятора |
| `Ctrl/⌘ + Shift + X` | Перезапустить pipeline |
| Стрелки / PgUp и PgDn / Home и End | Перемещение XZ / вертикаль Y / поворот A |
| Esc | Запрос программной остановки PiBot |
| `?` | Справка по горячим клавишам |

---

## CLI

```
python3 main.py config                             # показать текущий конфиг
python3 main.py init                               # интерактивная настройка
python3 main.py source camera --index 0  # выбрать камеру
python3 main.py source file --path /p --loop true  # выбрать видеофайл
python3 main.py list-cameras                       # сканировать камеры
python3 main.py mods show                          # включённые моды
python3 main.py mods available                     # доступные моды
python3 main.py mods enable  --name __X            # включить мод
python3 main.py mods disable --name __X            # выключить мод
python3 main.py view                               # просмотр без GUI
```

---

## Калибровка масштаба

1. Задать `app.crystal_size_mm` — реальный размер кристалла (по умолчанию 0.3 мм).
2. Запустить поток с минимум двумя кристаллами в кадре.
3. Нажать иконку «линейка» в шапке GUI.
4. Программа вычислит `new_scale = crystal_mm / ref_px` и предложит сохранить.

Если манипулятор и камера не соосны — дополнительно поправить `origin_offset_x/y` и `vacuum_offset_x/z` в `config.json`.
