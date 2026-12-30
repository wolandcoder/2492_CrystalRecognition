"""Строит автономный справочник из исходников и плана команды."""

import ast
import json
from pathlib import Path
import re

if __package__:
    from .logic import enrich
else:
    from logic import enrich

ROOT = Path(__file__).resolve().parents[1]
FUNCTION = (ast.FunctionDef, ast.AsyncFunctionDef)


def owner(path, function=None):
    """Определяет ответственного за модуль или функцию общего файла.

    Args:
        path: Путь относительно корня проекта.
        function: Полное имя функции внутри файла.

    Returns:
        Индекс участника в плане или None для общего кода.
    """
    if path == "__core/__movement/cycle.py" and function:
        if function == "fresh_target":
            return 2
        if function.split(".")[0] == "run_cycle":
            return 3
    if path.startswith("tests/") or path.endswith("/calibration.py"):
        return 3
    if "__camera" in path or path in ("view_camera.py", "tools/evaluate_cv.py"):
        return 2
    return None


def module(path):
    """Извлекает классы, функции, сигнатуры и границы исходного текста.

    Args:
        path: Абсолютный путь к Python-модулю.

    Returns:
        Словарь для поиска и просмотра кода без доступа к сети.
    """
    source = path.read_text(encoding="utf-8")
    tree = ast.parse(source)
    rel = path.relative_to(ROOT).as_posix()
    rows = []
    classes = []
    parents = {child: node for node in ast.walk(tree) for child in ast.iter_child_nodes(node)}
    for node in ast.walk(tree):
        if isinstance(node, ast.ClassDef):
            classes.append(node.name)
        if not isinstance(node, FUNCTION):
            continue
        names = [node.name]
        parent = node
        while parent in parents:
            parent = parents[parent]
            if isinstance(parent, (*FUNCTION, ast.ClassDef)):
                names.insert(0, parent.name)
        doc = ast.get_docstring(node)
        if not doc:
            raise ValueError(f"{rel}:{node.lineno} — нет docstring")
        name = ".".join(names)
        signature = f"{name}({ast.unparse(node.args)})"
        if node.returns:
            signature += " → " + ast.unparse(node.returns)
        rows.append(
            dict(
                name=name, owner=owner(rel, name), sig=signature, doc=doc,
                start=node.lineno, end=node.end_lineno
            )
        )
    return dict(
        path=rel,
        owner=owner(rel),
        source=source.splitlines(),
        about=(ast.get_docstring(tree) or "").splitlines()[0],
        classes=classes,
        rows=sorted(rows, key=lambda r: r["start"]),
    )


def build():
    """Пересобирает docs/index.html по файлам в известных каталогах проекта."""
    files = list(ROOT.glob("*.py"))
    for folder in ("__core", "tests", "tools"):
        files.extend((ROOT / folder).rglob("*.py"))
    modules = [module(p) for p in sorted(files)]
    enrich(modules)
    sections = (ROOT / "ROADMAP.md").read_text(encoding="utf-8").split("\n## ")[1:]
    team = []
    for section in sections[:4]:
        title, intro, steps, done = section.strip().split("\n\n")
        name, role = title.split(" · ")
        team.append(dict(name=name, role=role, intro=intro, steps=steps.splitlines(), done=done))
    sha = re.search(r"@([a-f0-9]{40})", (ROOT / "requirements.txt").read_text()).group(1)
    data = json.dumps(
        dict(modules=modules, team=team, sha=sha,
             overview=json.loads((ROOT / "tools/overview.json").read_text("utf-8")),
             chart=json.loads((ROOT / "tools/chart.json").read_text("utf-8")),
             flows=json.loads((ROOT / "tools/flows.json").read_text("utf-8")),
             structure=json.loads((ROOT / "tools/structure.json").read_text("utf-8")),
             gates=sections[4].strip().splitlines()[2:]),
        ensure_ascii=False,
    )
    template = (ROOT / "tools/map.html").read_text(encoding="utf-8")
    for asset in ("logic.css", "logic.js", "atlas.css", "atlas.js", "overview.css", "overview.js"):
        template = template.replace("/*" + asset + "*/", (ROOT / "tools" / asset).read_text("utf-8"))
    html = template.replace("/*DATA*/", data.replace("<", r"\u003c"))
    (ROOT / "docs").mkdir(exist_ok=True)
    (ROOT / "docs/index.html").write_text(html, encoding="utf-8")
    print(len(modules), "модулей,", sum(len(m["rows"]) for m in modules), "функций")


if __name__ == "__main__":
    build()
