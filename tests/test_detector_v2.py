"""Regression tests for the detector/validator fixes (v3.1)."""
from docsentry.change_engine.detector import analyze_repository, compare_symbol
from docsentry.ast_engine.parser import PythonASTParser
from docsentry.llm.schemas import DocumentationContext, GeneratedDocumentation, GeneratedParameter
from docsentry.validation.documentation import DocumentationValidator


def sym(src, name="f"):
    return {s.qualified_name: s for s in PythonASTParser(src, "m.py").extract_symbols()}[name]


def test_comment_and_formatting_edit_is_not_a_body_change():
    before = sym("def f(x):\n    return x + 1\n")
    after = sym("def f(x):\n    # explain\n    return (\n        x + 1\n    )\n")
    assert compare_symbol(before, after) is None


def test_parameter_added_is_named_precisely():
    rec = compare_symbol(sym("def f(x):\n    return x\n"),
                         sym("def f(x, tax=0.0) -> float:\n    return x * (1 + tax)\n"))
    assert "parameter_added" in rec.changes
    assert rec.details["added_params"] == ["tax"]
    assert "return_annotation_changed" in rec.changes
    assert rec.documentation_impact.value == "HIGH"


def test_parameter_rename_detected():
    rec = compare_symbol(sym("def f(price, qty):\n    return price * qty\n"),
                         sym("def f(price, quantity):\n    return price * quantity\n"))
    assert "parameter_renamed" in rec.changes
    assert rec.details["renamed_params"] == ["qty->quantity"]


def test_docstring_only_edit_is_low_impact():
    rec = compare_symbol(sym('def f(x):\n    """Old."""\n    return x\n'),
                         sym('def f(x):\n    """New wording."""\n    return x\n'))
    assert rec.changes == ["docstring_changed"]
    assert rec.documentation_impact.value == "LOW"


def test_async_change_detected():
    rec = compare_symbol(sym("def f(x):\n    return x\n"),
                         sym("async def f(x):\n    return x\n"))
    assert "async_changed" in rec.changes


def test_module_level_change_labelled_honestly():
    recs = analyze_repository({"m.py": "import os\n\ndef f():\n    return 1\n"},
                              {"m.py": "import sys\n\ndef f():\n    return 1\n"})
    assert [r.changes for r in recs] == [["module_level_change"]]


def test_documenting_self_is_a_phantom_parameter():
    ctx = DocumentationContext(file="m.py", qualified_name="C.m", symbol_type="method",
                               new_param_names=["self", "x"])
    gen = GeneratedDocumentation(symbol="C.m", summary="s", docstring="d",
                                 parameters=[GeneratedParameter(name="self", description="d"),
                                             GeneratedParameter(name="x", description="d")])
    result = DocumentationValidator().validate(gen, ctx)
    assert not result.is_valid
    assert any("self" in e for e in result.errors)
