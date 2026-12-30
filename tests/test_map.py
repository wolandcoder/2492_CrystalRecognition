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
