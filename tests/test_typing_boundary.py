"""The typed boundary: parsed once, no Any leaking into the client internals.

Roon sends arbitrary JSON. ``models.py`` names the fields the client reads and casts
each validated mapping once; ``moo.py`` casts the WebSocket protocol. Every other
module works in named types or ``dict[str, object]`` JSON documents, so a return
annotation that mentions ``Any`` is a hole where a Core field can silently become
anything.
"""

from __future__ import annotations

import ast
from pathlib import Path

SRC = Path(__file__).resolve().parents[1] / "src" / "roonctl"
BOUNDARY_MODULES = {"models.py", "moo.py"}


def _tree(path: Path) -> ast.Module:
    return ast.parse(path.read_text(encoding="utf-8"))


def _source_files() -> list[Path]:
    return sorted(path for path in SRC.rglob("*.py") if path.name != "__init__.py" or path.parent == SRC)


def test_no_function_return_annotation_mentions_any() -> None:
    offenders: list[str] = []
    functions = 0
    for path in _source_files():
        for node in ast.walk(_tree(path)):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                functions += 1
                annotation = ast.unparse(node.returns) if node.returns else ""
                if "Any" in annotation:
                    offenders.append(f"{path.relative_to(SRC)}:{node.lineno} {node.name} -> {annotation}")
    assert functions > 400
    assert not offenders, "Any in a return annotation: " + "; ".join(offenders)


def test_a_raw_json_document_is_never_annotated_as_any() -> None:
    for path in _source_files():
        text = path.read_text(encoding="utf-8")
        assert "dict[str, Any]" not in text, f"{path.relative_to(SRC)} still spells dict[str, Any]"
        assert "list[Any]" not in text, f"{path.relative_to(SRC)} still spells list[Any]"


def test_casts_are_confined_to_the_two_boundary_modules() -> None:
    offenders: list[str] = []
    for path in _source_files():
        if path.name in BOUNDARY_MODULES:
            continue
        offenders.extend(
            f"{path.relative_to(SRC)}:{node.lineno}"
            for node in ast.walk(_tree(path))
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "cast"
        )
    assert not offenders, "cast() outside the JSON/MOO boundary: " + ", ".join(offenders)
