"""Проверяет соответствие автономной карты определениям Python и графам процессов."""

import ast
import json

from tools.build_map import FUNCTION, ROOT, module
from tools.logic import enrich


def test_process_links():
    """Проверяет ссылки на функции, состав условий и переходы между схемами."""
    flows = json.loads((ROOT / "tools/flows.json").read_text("utf-8"))
    definitions = {}
    for graph in flows.values():
        nodes = graph["nodes"]
        assert len({(n["x"], n["y"]) for n in nodes.values()}) == len(nodes)
        for src, dst, _, _ in graph["edges"]:
            assert src in nodes and dst in nodes
        for key, node in nodes.items():
            assert not node["go"] or node["go"] in flows
            assert node["inp"] and node["op"] and node["out"] and node["refs"]
            if node["title"].endswith("?"):
                assert len({b for a, b, _, _ in graph["edges"] if a == key}) >= 2
            for ref in node["refs"]:
                path, name = ref.split("|")
                if path not in definitions:
                    definitions[path] = {r["name"] for r in module(ROOT / path)["rows"]}
                assert name in definitions[path], ref


def test_map_covers_branches():
    """Сверяет определения, циклы и обработчики исключений с исходниками."""
    files = list(ROOT.glob("*.py"))
    for folder in ("__core", "tests", "tools"):
        files.extend((ROOT / folder).rglob("*.py"))
    modules = [module(file) for file in files]
    enrich(modules)
    names = {m["path"] + "|" + r["name"] for m in modules for r in m["rows"]}
    for m in modules:
        tree = ast.parse("\n".join(m["source"]))
        expected = {(n.lineno, type(n).__name__) for n in ast.walk(tree) if hasattr(n, "lineno")}
        assert len(m["rows"]) == sum(isinstance(n, FUNCTION) for n in ast.walk(tree))
        seen = set()
        for row in [m, *m["rows"]]:
            assert set(row["refs"]) <= names
            pending = row["logic"].copy()
            while pending:
                start, end, kind, _, refs, _, children = pending.pop()
                assert 1 <= start <= end <= len(m["source"])
                assert set(refs) <= names
                seen.add((start, kind))
                for label, body in children:
                    assert label
                    pending.extend(body)
        for line, kind in expected:
            if kind in {"If", "While", "For", "AsyncFor", "Try", "With", "Return", "Raise"}:
                assert (line, kind) in seen, (m["path"], line, kind)


def test_control_loop_edges():
    """Требует отдельные переходы повтора, завершения и отказа в поиске."""
    flows = json.loads((ROOT / "tools/flows.json").read_text("utf-8"))
    edges = {(a, b) for a, b, _, _ in flows["cycle"]["edges"]}
    assert {("limit", "see"), ("limit", "abort"), ("full", "home"), ("full", "finish")} <= edges
    assert {("frame", "shared"), ("shared", "cycle"), ("stop", "cycle")} <= {
        (a, b) for a, b, _, _ in flows["tasks"]["edges"]
    }


def test_unified_chart():
    """Проверяет связность схемы, развилки, продолжения и привязку всех описаний."""
    flows = json.loads((ROOT / "tools/flows.json").read_text("utf-8"))
    chart = json.loads((ROOT / "tools/chart.json").read_text("utf-8"))
    nodes = chart["nodes"]
    destinations = {node: set() for node in nodes}
    steps = set()
    for src, dst, label, ports, via, _, kind in chart["edges"]:
        assert src in nodes and dst in nodes
        assert dst not in destinations[src]
        destinations[src].add(dst)
        if kind == "jump":
            assert nodes[src]["shape"] == nodes[dst]["shape"] == "link"
            assert nodes[src]["title"] == nodes[dst]["title"]
        else:
            assert len(ports) == 2 and set(ports) <= set("tblrhj")
            assert all(0 <= x <= chart["width"] and 0 <= y <= chart["height"] for x, y in via)
        if nodes[src]["shape"] == "decision":
            assert label.startswith(("Да", "Нет"))
    for key, node in nodes.items():
        if node["shape"] == "link":
            assert len(destinations[key]) == 1
            continue
        assert node["inp"] and node["desc"] and node["out"]
        steps.update(node["refs"])
        if node["shape"] == "decision":
            assert len(destinations[key]) == 2
            assert {e[2].split()[0] for e in chart["edges"] if e[0] == key} == {"Да", "Нет"}
    assert steps == {f"{g}.{k}" for g, graph in flows.items() for k in graph["nodes"]}
    neighbors = {key: set(targets) for key, targets in destinations.items()}
    for key, targets in destinations.items():
        for target in targets:
            neighbors[target].add(key)
    reached = {"start"}
    pending = ["start"]
    while pending:
        for target in neighbors[pending.pop()] - reached:
            reached.add(target)
            pending.append(target)
    assert reached == set(nodes)


def test_chart_paths():
    """Проверяет реальные маршруты данных, повтор чтения и обход сетки."""
    chart = json.loads((ROOT / "tools/chart.json").read_text("utf-8"))
    edges = {(a, b) for a, b, *_ in chart["edges"]}
    for route in (
        "frame ok manager detect pin world nearest snapshot live check offset move",
        "snapshot screen wait toFrame fromFrame frame",
        "check retry live check",
        "check retry timeout",
        "jog toMove fromMove move valid delta adapter device reply confirm",
        "confirm continue take pump cell carry drop advance full toHome fromHome home",
        "confirm stop release",
        "full finish inspect end",
    ):
        steps = route.split()
        assert set(zip(steps, steps[1:])) <= edges
    assert ("overlay", "move") not in edges


def test_overview():
    """Проверяет входы, развилки, повторы и выходы каждого сценария автоцикла."""
    summary = json.loads((ROOT / "tools/overview.json").read_text("utf-8"))
    chart = json.loads((ROOT / "tools/chart.json").read_text("utf-8"))
    nodes = summary["nodes"]
    edges = {(a, b): (label, kind) for a, b, label, *_, kind in summary["edges"]}
    assert len(edges) == len(summary["edges"])
    for key, node in nodes.items():
        assert len(node["details"]) == 3 and all(node["details"])
        assert node["story"] and node["modules"]
        for module_id in node["modules"]:
            assert chart["nodes"][module_id]["refs"]
        outgoing = [v for (a, b), v in edges.items() if a == key]
        if node["shape"] == "decision":
            assert sorted(label.split()[0] for label, _ in outgoing) == ["Да", "Нет"]
        if not outgoing:
            assert key in {"stop", "timeout", "finish"}
    assert {pair for pair, (_, kind) in edges.items() if kind == "data"} == {
        ("snapshot", "check"), ("profile", "offset")
    }
    assert {pair for pair, (_, kind) in edges.items() if kind == "loop"} == {
        ("snapshot", "camera"), ("retry", "check"), ("full", "home")
    }
    visited = set()
    for name, end in (("success", "finish"), ("miss", "timeout"), ("fault", "stop"), ("again", "home")):
        path = summary["cases"][name].split()
        visited.update(path)
        assert path[0] == "start" and path[-1] == end
        # В рассказе есть два переключения между источниками данных и потоком станка.
        assert set(zip(path, path[1:])) - edges.keys() <= {("home", "camera"), ("check", "profile")}
        if name == "miss":
            assert "move" not in path and path.count("retry") == 2
        if name == "fault":
            assert "take" not in path and "drop" not in path
    assert visited == set(nodes)


def test_cycle_responsibilities():
    """Сверяет ответственных за допуск цели и перенос в таблице и справочнике."""
    structure = json.loads((ROOT / "tools/structure.json").read_text("utf-8"))
    cycle = module(ROOT / "__core/__movement/cycle.py")
    owners = {r["name"]: r["owner"] for r in cycle["rows"]}
    assert owners["fresh_target"] == 2
    assert owners["run_cycle"] == owners["run_cycle.pause"] == 3
    assert {node[3]: node[4] for node in structure["nodes"] if node[3].startswith("cycle.py|")} == {
        "cycle.py|fresh_target": owners["fresh_target"],
        "cycle.py|run_cycle": owners["run_cycle"],
    }
