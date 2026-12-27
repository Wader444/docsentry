"""Documentation-only source patching.

The injector splices a new docstring into the exact line range the AST
reports for the old docstring (or inserts one after the definition header
when none exists). Everything outside that range is copied byte for byte,
so formatting, comments and logic cannot drift. Before a patch is
returned, the safety invariant is verified: removing every docstring from
the original and patched ASTs must give identical trees.
"""
from __future__ import annotations

import ast
import copy
import difflib
from dataclasses import dataclass


@dataclass
class PatchResult:
    qualified_name: str
    patched_source: str
    changed: bool
    invariant_ok: bool
    diff: str


def _strip_docstrings(tree: ast.AST) -> ast.AST:
    tree = copy.deepcopy(tree)
    for parent in ast.walk(tree):
        body = getattr(parent, "body", None)
        if isinstance(body, list) and body and isinstance(body[0], ast.Expr):
            value = body[0].value
            if isinstance(value, ast.Constant) and isinstance(value.value, str):
                parent.body = body[1:] or [ast.Pass()]
    return tree


def documentation_only_invariant(original: str, patched: str) -> bool:
    """True when original and patched differ only in docstrings."""
    try:
        left = ast.dump(_strip_docstrings(ast.parse(original)))
        right = ast.dump(_strip_docstrings(ast.parse(patched)))
    except SyntaxError:
        return False
    return left == right


def unified_diff(original: str, patched: str, path: str = "module.py") -> str:
    return "".join(
        difflib.unified_diff(
            original.splitlines(keepends=True),
            patched.splitlines(keepends=True),
            fromfile=f"a/{path}",
            tofile=f"b/{path}",
        )
    )


def _find_node(tree: ast.Module, qualified_name: str):
    parts = qualified_name.split(".")
    if len(parts) == 1:
        for node in tree.body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and node.name == parts[0]:
                return node
    elif len(parts) == 2:
        for node in tree.body:
            if isinstance(node, ast.ClassDef) and node.name == parts[0]:
                for item in node.body:
                    if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)) and item.name == parts[1]:
                        return item
    return None


def _docstring_lines(docstring: str, indent: str) -> list[str]:
    body = docstring.strip("\n").replace('"""', '\\"\\"\\"')
    lines = body.splitlines() or [""]
    if len(lines) == 1:
        return [f'{indent}"""{lines[0]}"""\n']
    out = [f'{indent}"""{lines[0]}\n']
    for line in lines[1:]:
        out.append(f"{indent}{line}\n" if line.strip() else "\n")
    out.append(f'{indent}"""\n')
    return out


def apply_docstring(source: str, qualified_name: str, docstring: str,
                    path: str = "module.py") -> PatchResult:
    tree = ast.parse(source)
    node = _find_node(tree, qualified_name)
    if node is None:
        raise ValueError(f"Symbol '{qualified_name}' not found in {path}")
    lines = source.splitlines(keepends=True)
    if lines and not lines[-1].endswith("\n"):
        lines[-1] += "\n"

    first = node.body[0] if node.body else None
    has_docstring = (
        isinstance(first, ast.Expr)
        and isinstance(first.value, ast.Constant)
        and isinstance(first.value.value, str)
    )
    if has_docstring:
        start, end = first.lineno - 1, first.end_lineno
        indent = lines[start][: len(lines[start]) - len(lines[start].lstrip())]
        new_lines = lines[:start] + _docstring_lines(docstring, indent) + lines[end:]
    else:
        # Insert after the header line(s): the line holding the colon that
        # opens the body is the line before the first body statement,
        # unless the body starts on the same line (one-liner) — then we
        # expand it into a block.
        body_first = node.body[0]
        if body_first.lineno == node.lineno:
            raise ValueError(
                f"'{qualified_name}' is a one-line definition; expand it before patching"
            )
        insert_at = body_first.lineno - 1
        indent = lines[insert_at][: len(lines[insert_at]) - len(lines[insert_at].lstrip())]
        new_lines = lines[:insert_at] + _docstring_lines(docstring, indent) + lines[insert_at:]

    patched = "".join(new_lines)
    ok = documentation_only_invariant(source, patched)
    if not ok:
        raise ValueError(f"Patch for '{qualified_name}' would change code, not only documentation")
    return PatchResult(
        qualified_name=qualified_name,
        patched_source=patched,
        changed=patched != source,
        invariant_ok=ok,
        diff=unified_diff(source, patched, path),
    )


def apply_many(source: str, patches: dict[str, str], path: str = "module.py") -> PatchResult:
    """Apply several approved docstrings to one file, bottom-up so line
    numbers from the original parse stay valid."""
    tree = ast.parse(source)
    ordered = sorted(
        patches.items(),
        key=lambda item: getattr(_find_node(tree, item[0]), "lineno", 0),
        reverse=True,
    )
    current = source
    for qualified_name, docstring in ordered:
        current = apply_docstring(current, qualified_name, docstring, path).patched_source
    return PatchResult(
        qualified_name=", ".join(patches),
        patched_source=current,
        changed=current != source,
        invariant_ok=documentation_only_invariant(source, current),
        diff=unified_diff(source, current, path),
    )
