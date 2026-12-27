from __future__ import annotations

import ast

from docsentry.ast_engine.models import ChangeRecord, DocumentationImpact, SymbolInfo
from docsentry.ast_engine.parser import PythonASTParser


def _collapse_whitespace(value: str | None) -> str:
    if value is None:
        return ""
    return " ".join(value.split())


def _is_whitespace_only_change(before: str | None, after: str | None) -> bool:
    return before is not None and after is not None and before != after and _collapse_whitespace(before) == _collapse_whitespace(after)


def _symbol_map(symbols: list[SymbolInfo]) -> dict[str, SymbolInfo]:
    return {symbol.qualified_name: symbol for symbol in symbols}


def _parse_symbols(file_name: str, source: str) -> list[SymbolInfo]:
    try:
        return PythonASTParser(source, file_name).extract_symbols()
    except SyntaxError:
        return []


def analyze_repository(before_files: dict[str, str], after_files: dict[str, str]) -> list[ChangeRecord]:
    results: list[ChangeRecord] = []
    all_files = sorted(set(before_files) | set(after_files))

    for file_name in all_files:
        before_source = before_files.get(file_name)
        after_source = after_files.get(file_name)

        if before_source is None and after_source is None:
            continue

        if before_source is None or after_source is None:
            before_symbols = _parse_symbols(file_name, before_source or "") if before_source is not None else []
            after_symbols = _parse_symbols(file_name, after_source or "") if after_source is not None else []
            for symbol in before_symbols or after_symbols:
                if symbol.qualified_name:
                    results.append(
                        ChangeRecord(
                            file=file_name,
                            symbol_name=symbol.symbol_name,
                            qualified_name=symbol.qualified_name,
                            change_type="added" if after_source is not None else "removed",
                            changes=["symbol_added" if after_source is not None else "symbol_removed"],
                            documentation_impact=DocumentationImpact.HIGH,
                            confidence=0.95,
                        )
                    )
            continue

        if before_source == after_source:
            continue

        if _is_whitespace_only_change(before_source, after_source):
            results.append(
                ChangeRecord(
                    file=file_name,
                    symbol_name="<file>",
                    qualified_name="<file>",
                    change_type="modified",
                    changes=["formatting_only"],
                    documentation_impact=DocumentationImpact.NONE,
                    confidence=1.0,
                    details={"reason": "Formatting-only change"},
                )
            )
            continue

        before_symbols = _parse_symbols(file_name, before_source)
        after_symbols = _parse_symbols(file_name, after_source)
        symbol_names = sorted(set(_symbol_map(before_symbols)) | set(_symbol_map(after_symbols)))

        for qualified_name in symbol_names:
            before_symbol = _symbol_map(before_symbols).get(qualified_name)
            after_symbol = _symbol_map(after_symbols).get(qualified_name)
            record = compare_symbol(before_symbol, after_symbol)
            if record is not None:
                results.append(record)

        # Only report a file-level change when code outside the tracked
        # symbols actually changed. A formatting/comment edit inside a
        # symbol produces no symbol record and must stay silent.
        if not any(record.file == file_name for record in results) and (
            _module_level_fingerprint(before_source) != _module_level_fingerprint(after_source)
        ):
            results.append(
                ChangeRecord(
                    file=file_name,
                    symbol_name="<file>",
                    qualified_name="<file>",
                    change_type="modified",
                    changes=["module_level_change"],
                    documentation_impact=DocumentationImpact.MEDIUM,
                    confidence=0.7,
                    details={"reason": "File changed outside any tracked symbol (imports or module-level code)"},
                )
            )

    return results


def compare_symbol(before: SymbolInfo | None, after: SymbolInfo | None) -> ChangeRecord | None:
    if before is None and after is None:
        return None
    if before is None:
        return ChangeRecord(
            file=after.file, symbol_name=after.symbol_name,
            qualified_name=after.qualified_name, change_type="added",
            changes=["symbol_added"], documentation_impact=DocumentationImpact.HIGH,
            confidence=0.95,
        )
    if after is None:
        return ChangeRecord(
            file=before.file, symbol_name=before.symbol_name,
            qualified_name=before.qualified_name, change_type="removed",
            changes=["symbol_removed"], documentation_impact=DocumentationImpact.HIGH,
            confidence=0.95,
        )

    changes: list[str] = []
    details: dict = {}
    old = {p.name: p for p in before.parameters}
    new = {p.name: p for p in after.parameters}
    added = [n for n in new if n not in old]
    removed = [n for n in old if n not in new]
    # A rename shows up as one removal + one addition at the same position
    # with the same kind; report it as a rename instead of add+remove.
    renamed: list[tuple[str, str]] = []
    old_names = [p.name for p in before.parameters]
    new_names = [p.name for p in after.parameters]
    if len(old_names) == len(new_names):
        for o, n in zip(old_names, new_names):
            if o != n and o in removed and n in added and old[o].kind == new[n].kind:
                renamed.append((o, n))
        for o, n in renamed:
            removed.remove(o)
            added.remove(n)
    if renamed:
        changes.append("parameter_renamed")
        details["renamed_params"] = [f"{o}->{n}" for o, n in renamed]
    if added:
        changes.append("parameter_added")
        details["added_params"] = added
    if removed:
        changes.append("parameter_removed")
        details["removed_params"] = removed
    for name in old.keys() & new.keys():
        if old[name].annotation != new[name].annotation:
            if "parameter_annotation_changed" not in changes:
                changes.append("parameter_annotation_changed")
        if old[name].default != new[name].default:
            if "parameter_default_changed" not in changes:
                changes.append("parameter_default_changed")
        if old[name].kind != new[name].kind:
            if "parameter_kind_changed" not in changes:
                changes.append("parameter_kind_changed")
    if [p.name for p in before.parameters] != [p.name for p in after.parameters] and not (
        added or removed or renamed
    ):
        changes.append("parameter_reordered")
    if before.return_annotation != after.return_annotation:
        changes.append("return_annotation_changed")
    if before.is_async != after.is_async:
        changes.append("async_changed")
    if before.bases != after.bases:
        changes.append("base_class_changed")
    if before.decorators != after.decorators:
        changes.append("decorator_changed")
    if before.docstring != after.docstring:
        changes.append("docstring_changed")
    # Fingerprint is AST-based: whitespace, comments and line wrapping
    # cannot trigger this, only a real body edit can.
    if before.body_fingerprint and after.body_fingerprint:
        if before.body_fingerprint != after.body_fingerprint:
            changes.append("body_modified")
    elif before.source != after.source and not changes:
        changes.append("body_modified")

    if not changes:
        return None

    high = {
        "parameter_added", "parameter_removed", "parameter_renamed",
        "return_annotation_changed", "base_class_changed",
    }
    medium = {
        "parameter_annotation_changed", "parameter_default_changed",
        "parameter_kind_changed", "parameter_reordered", "async_changed",
        "decorator_changed", "body_modified",
    }
    if high & set(changes):
        impact = DocumentationImpact.HIGH
    elif medium & set(changes):
        impact = DocumentationImpact.MEDIUM
    else:
        impact = DocumentationImpact.LOW  # docstring-only edit
    return ChangeRecord(
        file=before.file,
        symbol_name=before.qualified_name,
        qualified_name=before.qualified_name,
        change_type="modified",
        changes=changes,
        documentation_impact=impact,
        confidence=0.98 if not renamed else 0.85,
        details=details,
    )


def _module_level_fingerprint(source: str) -> str:
    """AST dump of everything except top-level function/class definitions,
    so imports and module-level statements are compared structurally."""
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return source
    rest = [n for n in tree.body
            if not isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))]
    # A module docstring edit is documentation, not a code change.
    if rest and isinstance(rest[0], ast.Expr) and isinstance(rest[0].value, ast.Constant) \
            and isinstance(rest[0].value.value, str):
        rest = rest[1:]
    return ast.dump(ast.Module(body=rest, type_ignores=[]))
