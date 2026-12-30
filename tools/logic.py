"""Извлекает структуру исполнения из AST без запуска приложения и его импортов."""

import ast
import importlib.util
from pathlib import PurePosixPath

FUNCTION = (ast.FunctionDef, ast.AsyncFunctionDef)
SCOPE = (*FUNCTION, ast.ClassDef)
LOOP = (ast.While, ast.For, ast.AsyncFor)


def local_nodes(node):
    """Обходит выражения текущего блока без тел вложенных инструкций.

    Args:
        node: Корневая инструкция.
    """
    yield node
    if isinstance(node, SCOPE):
        return
    for child in ast.iter_child_nodes(node):
        if not isinstance(child, (ast.stmt, ast.ExceptHandler)):
            yield from local_nodes(child)


def module_name(path):
    """Возвращает имя импорта для пути относительно проекта.

    Args:
        path: Путь Python-файла.
    """
    return ".".join(PurePosixPath(path).with_suffix("").parts).removesuffix(".__init__")


def imports(tree, path, files):
    """Находит связи между файлами и имена локальных импортов.

    Args:
        tree: Дерево модуля.
        path: Относительный путь.
        files: Пути по именам импорта.

    Returns:
        Словарь имен и прямые зависимости, включая локальные импорты функций.
    """
    name = module_name(path)
    package = name if path.endswith("__init__.py") else name.rpartition(".")[0]
    aliases, deps = {}, set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            src = importlib.util.resolve_name("." * node.level + (node.module or ""), package)
            if src in files:
                deps.add(files[src])
            for item in node.names:
                target = src + "." + item.name
                if target in files:
                    deps.add(files[target])
                aliases[item.asname or item.name] = target
        if isinstance(node, ast.Import):
            for item in node.names:
                if item.name in files:
                    deps.add(files[item.name])
                    aliases[item.asname or item.name.split(".")[0]] = (
                        item.name if item.asname else item.name.split(".")[0]
                    )
    return aliases, sorted(deps - {path})


def resolve(expr, scope, aliases, names):
    """Связывает прямое обращение с определением, если известен получатель.

    Args:
        expr: Имя или атрибут.
        scope: Полное имя области видимости.
        aliases: Известные импорты и экземпляры.
        names: Индекс определений.

    Returns:
        Ссылка на функцию или None для неизвестного получателя.
    """
    if not isinstance(expr, (ast.Attribute, ast.Name)):
        return None
    key = ast.unparse(expr)
    head, dot, rest = key.partition(".")
    candidates = []
    if key in aliases:
        candidates.append(aliases[key])
    prefix = scope
    while prefix:
        candidates.append(prefix + "." + key)
        prefix = prefix.rpartition(".")[0]
    if head in aliases:
        candidates.append(aliases[head] + dot + rest)
    for candidate in candidates:
        ref = names.get(candidate) or names.get(candidate + ".__init__")
        if ref:
            return ref
    return None


def blocks(node):
    """Размечает ветви, включая выход из цикла без break и очистку ресурсов.

    Args:
        node: Инструкция Python.

    Returns:
        Список пар из названия ветви и ее инструкций.
    """
    if isinstance(node, SCOPE):
        return []
    parts = []
    if isinstance(node, ast.If):
        parts.append(("Да", node.body))
        parts.append(("Нет", node.orelse))
    elif isinstance(node, LOOP):
        parts.append(("Повторять", node.body))
        parts.append(("Без break", node.orelse))
    elif isinstance(node, (ast.Try, ast.TryStar)):
        parts.append(("Выполнить", node.body))
        for handler in node.handlers:
            parts.append(("Ошибка " + (ast.unparse(handler.type) if handler.type else ""), handler.body))
        if node.orelse:
            parts.append(("Без ошибки", node.orelse))
        if node.finalbody:
            parts.append(("Всегда · finally", node.finalbody))
    elif isinstance(node, (ast.With, ast.AsyncWith)):
        parts.append(("Внутри контекста", node.body))
    elif isinstance(node, ast.Match):
        parts.extend((ast.unparse(c.pattern), c.body) for c in node.cases)
    return parts


def describe(node):
    """Выделяет выражение условия или действие одной инструкции.

    Args:
        node: Инструкция текущего блока.

    Returns:
        Текст заголовка без содержимого ветвей.
    """
    if isinstance(node, SCOPE):
        return node.name
    if isinstance(node, (ast.If, ast.While)):
        return ast.unparse(node.test)
    if isinstance(node, (ast.For, ast.AsyncFor)):
        return ast.unparse(node.target) + " in " + ast.unparse(node.iter)
    if isinstance(node, (ast.With, ast.AsyncWith)):
        return ", ".join(ast.unparse(item) for item in node.items)
    if isinstance(node, (ast.Try, ast.TryStar)):
        return ""
    if isinstance(node, ast.Match):
        return ast.unparse(node.subject)
    return ast.unparse(node)


def analyze(body, scope, aliases, names, effects):
    """Строит вложенную схему инструкций одной области видимости.

    Args:
        body: Упорядоченные инструкции.
        scope: Имя области видимости.
        aliases: Сопоставление имен с определениями.
        names: Индекс доступных функций.
        effects: Сводка выходов, изменений состояния и ссылок.

    Returns:
        Инструкции с номерами строк и вложенными маршрутами.
    """
    result = []
    for node in body:
        if isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant):
            continue
        links, flags = set(), set()
        for part in local_nodes(node):
            if isinstance(part, ast.Call):
                ref = resolve(part.func, scope, aliases, names)
                if ref:
                    links.add(ref)
                if ast.unparse(part.func).split(".")[-1] in {
                    "submit", "ensure_future", "to_thread", "run_in_executor", "call_soon_threadsafe"
                }:
                    flags.add("Передача задачи")
            if isinstance(part, (ast.Name, ast.Attribute)) and isinstance(part.ctx, ast.Load):
                ref = resolve(part, scope, aliases, names)
                if ref and not ref.endswith(".__init__"):
                    links.add(ref)
            if isinstance(part, ast.comprehension):
                flags.add("Перебор")
            if isinstance(part, ast.IfExp):
                flags.add("Выбор")
            if isinstance(part, ast.Await):
                flags.add("Ожидание")
            if isinstance(part, (ast.Yield, ast.YieldFrom, ast.Return, ast.Raise)):
                effects["out"].add(ast.unparse(part))
            if isinstance(part, (ast.Attribute, ast.Subscript)) and isinstance(part.ctx, ast.Store):
                effects["writes"].add(ast.unparse(part))
            if isinstance(part, ast.Call) and isinstance(part.func, ast.Attribute):
                if part.func.attr in {"append", "update", "clear", "extend", "pop", "add", "set"}:
                    effects["writes"].add(ast.unparse(part.func) + "(…)")
        if isinstance(node, FUNCTION):
            links.add(names[scope + "." + node.name])
        effects["refs"].update(links)
        children = [
            (label, analyze(items, scope, aliases, names, effects)) for label, items in blocks(node)
        ]
        result.append([node.lineno, node.end_lineno, type(node).__name__, describe(node),
                       sorted(links), sorted(flags), children])
    return result


def enrich(modules):
    """Индексирует модули, определения, обратные связи и точки входа.

    Args:
        modules: Описания файлов с исходным текстом и границами функций.
    """
    files = {module_name(m["path"]): m["path"] for m in modules}
    names = {module_name(m["path"]) + "." + r["name"]: m["path"] + "|" + r["name"]
             for m in modules for r in m["rows"]}
    types = {name.rsplit(".", 2)[-2]: name.removesuffix(".__init__")
             for name in names if name.endswith(".__init__") and ".mods." not in name}
    for module in modules:
        path = module["path"]
        tree = ast.parse("\n".join(module["source"]))
        aliases, module["imports"] = imports(tree, path, files)
        # Явные связи рабочих объектов приложения. Не угадываем тип по имени метода.
        if path in ("gui.py", "__core/__movement/cycle.py"):
            aliases.update(motion=types["Motion"], machine=types["Motion"], engine=types["_StreamEngine"])
        if path == "__core/__movement/__init__.py":
            aliases["session"] = types["PiBot"]
        for assign in ast.walk(tree):
            if isinstance(assign, ast.Assign) and isinstance(assign.value, ast.Call):
                ctor = ast.unparse(assign.value.func)
                if ctor in types:
                    for target in assign.targets:
                        if isinstance(target, ast.Name):
                            aliases[target.id] = types[ctor]
        rows = {r["start"]: r for r in module["rows"]}
        for node in [tree, *(n for n in ast.walk(tree) if isinstance(n, FUNCTION))]:
            row = module if node is tree else rows[node.lineno]
            scope = module_name(path)
            local = aliases.copy()
            if node is not tree:
                scope += "." + row["name"]
                local["self"] = scope.rpartition(".")[0]
                local["cls"] = local["self"]
            if path == "gui.py" and scope.startswith("gui._StreamEngine."):
                local["neural"] = types["NeuralManager"]
            if path == "__core/__movement/__init__.py":
                local["self._require().move"] = types["PiBot"] + ".move"
                local["self._require().pump"] = types["PiBot"] + ".pump"
            if path.endswith("/manager.py"):
                local["w"] = types["_ModWrapper"]
                local["m"] = "__core.__camera.__neural.metrics.ModMetrics"
                for member in ("get_or_create", "record_drop", "record_frame"):
                    local["self._metrics." + member] = (
                        "__core.__camera.__neural.metrics.PipelineMetrics." + member
                    )
            effects = dict(out=set(), writes=set(), refs=set())
            row["logic"] = analyze(node.body, scope, local, names, effects)
            row.update({key: sorted(items) for key, items in effects.items()})
