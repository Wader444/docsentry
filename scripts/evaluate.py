"""Reproducible local evaluation for the DocSentry paper.

1. Controlled mutation benchmark: scripted before/after pairs whose ground
   truth change is known by construction, scored per category.
2. Validator fault injection: valid drafts are corrupted one fault at a
   time (phantom parameter, missing parameter, empty summary, wrong
   symbol, missing return text) and we measure how often the validator
   catches it.
3. Timing: median wall-clock of the offline sample pipeline.

Run:  python scripts/evaluate.py
"""
import asyncio
import statistics
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from docsentry.change_engine.detector import analyze_repository
from docsentry.generation.generator import generate_for_all_changes
from docsentry.llm.schemas import DocumentationContext, GeneratedDocumentation, GeneratedParameter
from docsentry.validation.documentation import DocumentationValidator

NAMES = ["alpha", "beta", "gamma", "delta", "epsilon", "zeta", "eta", "theta"]


def cases():
    """(category, before, after, expected change label or None)"""
    out = []
    for i, n in enumerate(NAMES):
        base = f"def {n}(x, y):\n    \"\"\"Doc.\"\"\"\n    return x + y\n"
        out += [
            ("parameter_added", base,
             f"def {n}(x, y, scale={i}.0):\n    \"\"\"Doc.\"\"\"\n    return (x + y) * scale\n",
             "parameter_added"),
            ("parameter_removed",
             f"def {n}(x, y, scale={i}.0):\n    \"\"\"Doc.\"\"\"\n    return (x + y) * scale\n",
             base, "parameter_removed"),
            ("parameter_renamed", base,
             f"def {n}(x, total):\n    \"\"\"Doc.\"\"\"\n    return x + total\n",
             "parameter_renamed"),
            ("return_annotation_changed", base,
             f"def {n}(x, y) -> float:\n    \"\"\"Doc.\"\"\"\n    return float(x + y)\n",
             "return_annotation_changed"),
            ("parameter_default_changed",
             f"def {n}(x, y={i}):\n    \"\"\"Doc.\"\"\"\n    return x + y\n",
             f"def {n}(x, y={i + 5}):\n    \"\"\"Doc.\"\"\"\n    return x + y\n",
             "parameter_default_changed"),
            ("decorator_changed", base,
             f"@staticmethod\ndef {n}(x, y):\n    \"\"\"Doc.\"\"\"\n    return x + y\n",
             "decorator_changed"),
            ("async_changed", base,
             f"async def {n}(x, y):\n    \"\"\"Doc.\"\"\"\n    return x + y\n",
             "async_changed"),
            ("body_modified", base,
             f"def {n}(x, y):\n    \"\"\"Doc.\"\"\"\n    return x * y + {i}\n",
             "body_modified"),
            ("docstring_changed", base,
             f"def {n}(x, y):\n    \"\"\"Reworded doc.\"\"\"\n    return x + y\n",
             "docstring_changed"),
            ("formatting_only", base,
             f"def {n}(x, y):\n    # a comment\n    \"\"\"Doc.\"\"\"\n    return (\n        x + y\n    )\n",
             None),
            ("symbol_added", base, base + f"\ndef extra_{n}(z):\n    return z\n",
             "symbol_added"),
            ("symbol_removed", base + f"\ndef extra_{n}(z):\n    return z\n", base,
             "symbol_removed"),
        ]
    return out


def mutation_benchmark():
    stats = {}
    for category, before, after, expected in cases():
        records = analyze_repository({"m.py": before}, {"m.py": after})
        predicted = {c for r in records for c in r.changes}
        tp = fp = fn = 0
        if expected is None:
            fp = len([r for r in records if r.documentation_impact.value != "NONE"])
            tp = 0 if fp else 1  # correctly silent
        elif expected in predicted:
            tp = 1
        else:
            fn = 1
        s = stats.setdefault(category, [0, 0, 0, 0])
        s[0] += tp; s[1] += fp; s[2] += fn; s[3] += 1
    print(f"{'category':<28} {'n':>3} {'P':>6} {'R':>6} {'F1':>6}")
    tot = [0, 0, 0]
    for category, (tp, fp, fn, n) in stats.items():
        p = tp / (tp + fp) if tp + fp else 1.0
        r = tp / (tp + fn) if tp + fn else 1.0
        f1 = 2 * p * r / (p + r) if p + r else 0.0
        print(f"{category:<28} {n:>3} {p:>6.2f} {r:>6.2f} {f1:>6.2f}")
        tot[0] += tp; tot[1] += fp; tot[2] += fn
    tp, fp, fn = tot
    p, r = tp / (tp + fp), tp / (tp + fn)
    print(f"{'OVERALL':<28} {sum(s[3] for s in stats.values()):>3} {p:>6.2f} {r:>6.2f} {2*p*r/(p+r):>6.2f}")


def validator_faults():
    validator = DocumentationValidator()
    ctx = DocumentationContext(file="m.py", qualified_name="f", symbol_type="function",
                               new_param_names=["x", "y"], return_annotation="float")
    good = GeneratedDocumentation(
        symbol="f", summary="Adds.", docstring="Adds.\n\nArgs:\n    x: a\n    y: b",
        parameters=[GeneratedParameter(name="x", description="a"),
                    GeneratedParameter(name="y", description="b")],
        returns="The sum.")
    faults = {
        "phantom parameter": good.model_copy(update={
            "parameters": good.parameters + [GeneratedParameter(name="tax", description="invented")]}),
        "missing parameter": good.model_copy(update={"parameters": good.parameters[:1]}),
        "empty summary": good.model_copy(update={"summary": "  "}),
        "wrong symbol": good.model_copy(update={"symbol": "other_function"}),
        "missing return text": good.model_copy(update={"returns": ""}),
    }
    print("\nvalidator fault injection (valid draft corrupted one fault at a time)")
    print("  uncorrupted draft accepted:", validator.validate(good, ctx).is_valid)
    for name, draft in faults.items():
        result = validator.validate(draft, ctx)
        print(f"  {name:<22} caught: {not result.is_valid}  ({'; '.join(result.errors)})")


def timing():
    root = Path(__file__).resolve().parents[1] / "sample_repo"
    before = {"calculator.py": (root / "before/calculator.py").read_text()}
    after = {"calculator.py": (root / "after/calculator.py").read_text()}
    records = analyze_repository(before, after)
    times = []
    for _ in range(20):
        start = time.perf_counter()
        asyncio.run(generate_for_all_changes(records, before, after))
        times.append((time.perf_counter() - start) * 1000)
    print(f"\noffline sample pipeline: {len(records)} findings, "
          f"median {statistics.median(times):.1f} ms over 20 runs "
          f"(min {min(times):.1f}, max {max(times):.1f})")


if __name__ == "__main__":
    mutation_benchmark()
    validator_faults()
    timing()
