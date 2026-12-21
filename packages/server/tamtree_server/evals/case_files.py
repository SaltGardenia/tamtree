"""A suite's cases as a YAML file, out and back in.

The file is an `EvalSuite` resource (`schemas/EvalSuite.schema.json`), the same
shape a template package carries and `case_template` starts from, so a case
exported here, edited by hand and imported again is one format throughout.

- **Export** writes each case compactly (a fixture's defaults left out) and
  refuses a file that looks like it holds a secret, as a package export does.
  It does not refuse real data: a case saved from a run holds that
  run's payload, and the file's header says so.
- **Import** validates the whole file before anything is written, and every
  error names the case and the field (`cases[2] "Order 42" → fixture.trigger:
  Field required`). A case is matched to the suite's by **name**: the file has
  no ids, so a name is what makes a second import replace rather than repeat.
  Cases the file doesn't name are left alone.
"""

import re
from dataclasses import dataclass, field
from typing import Any

import yaml
from pydantic import ValidationError
from tamtree_ai.skills.scan import scan_skill_markdown
from tamtree_evals import FlowFixture, parse_assertions
from tamtree_kernel import RESOURCE_API_VERSION, EvalSuiteSpec

__all__ = [
    "MAX_IMPORT_BYTES",
    "CaseFileError",
    "ImportedCase",
    "ParsedSuiteFile",
    "export_suite",
    "parse_suite_file",
    "suite_slug",
]

#: A suite file larger than this is refused before it is parsed.
MAX_IMPORT_BYTES = 2_000_000


class CaseFileError(Exception):
    def __init__(self, code: str, message: str, detail: list[str] | None = None):
        super().__init__(message)
        self.code = code
        self.detail = detail or []


def suite_slug(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-") or "tests"


def _is_flow_suite(kind: str) -> bool:
    return kind == "flow_tests"


def _secret_findings(text: str) -> list[str]:
    """The package scanner's secret rules, block tier only (its advisory tier
    and the skill-only `size` rule are not about secrets)."""
    return [
        f"{finding.rule} — {finding.detail}"
        for finding in scan_skill_markdown(text).findings
        if finding.severity == "block" and finding.rule != "size"
    ]


def _compact_fixture(raw: dict[str, Any]) -> dict[str, Any]:
    """The fixture as a person would write it: defaults (`v`, `scope`, empty
    maps) left out. `trigger` stays, since a whole-flow case needs one."""
    try:
        fixture = FlowFixture.model_validate(raw)
    except ValidationError:
        return raw  # exported as stored; the import says what is wrong with it
    doc = fixture.model_dump(mode="json", exclude_defaults=True)
    doc.setdefault("trigger", {})
    return doc


def export_suite(
    *,
    suite_name: str,
    suite_kind: str,
    description: str,
    flow_name: str | None,
    cases: list[dict[str, Any]],
) -> str:
    """The suite's cases (each `{name, input, assertions, weight, fixture}`)
    as YAML. Raises `CaseFileError` when the file looks like it holds a
    secret."""
    spec: dict[str, Any] = {"suite_kind": suite_kind}
    if flow_name is not None and _is_flow_suite(suite_kind):
        spec["flow"] = suite_slug(flow_name)
    if description:
        spec["description"] = description
    written: list[dict[str, Any]] = []
    for case in cases:
        entry: dict[str, Any] = {"name": case.get("name") or "Untitled case"}
        if case.get("input"):
            entry["input"] = case["input"]
        if isinstance(case.get("fixture"), dict):
            entry["fixture"] = _compact_fixture(case["fixture"])
        entry["assertions"] = case.get("assertions") or []
        weight = float(case.get("weight") or 1)
        if weight != 1:
            entry["weight"] = weight
        written.append(entry)
    spec["cases"] = written
    doc = {
        "apiVersion": RESOURCE_API_VERSION,
        "kind": "EvalSuite",
        "metadata": {"name": suite_slug(suite_name), "display_name": suite_name},
        "spec": spec,
    }
    subject = f"test cases for {flow_name}" if flow_name else f"cases of {suite_name}"
    header = (
        f"# Tamtree {subject}. Schema: schemas/EvalSuite.schema.json\n"
        "# A case saved from a run holds that run's real input: review before sharing.\n"
        "# Import on the Evals page: a case with the same name as an existing one replaces it.\n"
    )
    text = header + yaml.safe_dump(doc, sort_keys=False, allow_unicode=True, width=100)
    findings = _secret_findings(text)
    if findings:
        raise CaseFileError(
            "secret_material_found",
            "the cases contain material that looks like secrets, so they can't be exported",
            detail=findings,
        )
    return text


@dataclass
class ImportedCase:
    name: str
    input: dict[str, Any]
    assertions: list[dict[str, Any]]
    weight: float
    fixture: FlowFixture | None


@dataclass
class ParsedSuiteFile:
    cases: list[ImportedCase]
    warnings: list[str] = field(default_factory=list)


def _where(case_index: int | None, name: str | None, loc: tuple[Any, ...]) -> str:
    path = ""
    for part in loc:
        path += f"[{part}]" if isinstance(part, int) else (f".{part}" if path else str(part))
    if case_index is None:
        return path or "file"
    label = f"cases[{case_index}]" + (f' "{name}"' if name else "")
    return f"{label} → {path}" if path else label


def _errors(
    exc: ValidationError, case_index: int | None, name: str | None, prefix: str = ""
) -> list[str]:
    out: list[str] = []
    for error in exc.errors():
        loc = tuple(error.get("loc", ()))
        if prefix:
            loc = (prefix, *loc)
        out.append(f"{_where(case_index, name, loc)}: {error.get('msg')}")
    return out


def parse_suite_file(  # noqa: C901, PLR0912, PLR0915
    text: str,
    *,
    suite_kind: str,
    flow_slug: str | None,
    draft_hash: str | None,
) -> ParsedSuiteFile:
    """Validate a whole suite file for import into a suite of `suite_kind`.
    Raises `CaseFileError` with every problem found; returns the cases and
    the warnings worth showing before they are written."""
    if len(text.encode()) > MAX_IMPORT_BYTES:
        raise CaseFileError(
            "file_too_large", f"the file is over {MAX_IMPORT_BYTES // 1_000_000} MB"
        )
    try:
        doc = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        mark = getattr(exc, "problem_mark", None)
        where = f" at line {mark.line + 1}, column {mark.column + 1}" if mark else ""
        problem = getattr(exc, "problem", None) or str(exc)
        raise CaseFileError("invalid_yaml", f"the file isn't valid YAML{where}: {problem}") from exc
    if not isinstance(doc, dict):
        raise CaseFileError("invalid_file", "the file must be an EvalSuite resource (a mapping)")
    problems: list[str] = []
    if doc.get("apiVersion") != RESOURCE_API_VERSION:
        problems.append(f"apiVersion: must be {RESOURCE_API_VERSION}")
    if doc.get("kind") != "EvalSuite":
        problems.append("kind: must be EvalSuite")
    raw_spec = doc.get("spec")
    if not isinstance(raw_spec, dict):
        problems.append("spec: missing")
        raise CaseFileError("invalid_file", "the file isn't a valid suite", detail=problems)
    raw_cases = raw_spec.get("cases")
    if not isinstance(raw_cases, list) or not raw_cases:
        problems.append("spec.cases: the file has no cases")
        raise CaseFileError("invalid_file", "the file isn't a valid suite", detail=problems)

    # The spec without its cases first, then each case on its own, so an
    # error says which case it is in by name.
    try:
        spec = EvalSuiteSpec.model_validate({**raw_spec, "cases": []})
    except ValidationError as exc:
        problems += [f"spec.{line}" for line in _errors(exc, None, None)]
        spec = None
    flow_file = spec is not None and _is_flow_suite(spec.suite_kind)
    if spec is not None and flow_file != _is_flow_suite(suite_kind):
        held = "a workflow's test cases" if flow_file else "conversation cases"
        wanted = "a workflow's test cases" if _is_flow_suite(suite_kind) else "conversation cases"
        problems.append(f"spec.suite_kind: the file holds {held}; this suite holds {wanted}")
        # Every case would fail the same way; saying so once is the answer.
        raise CaseFileError("invalid_file", "the file is for another kind of suite", problems)

    cases: list[ImportedCase] = []
    names: dict[str, int] = {}
    stale_basis: list[str] = []
    for index, raw in enumerate(raw_cases):
        name = raw.get("name") if isinstance(raw, dict) else None
        name = name.strip() if isinstance(name, str) else ""
        try:
            parsed = EvalSuiteSpec.model_validate({"cases": [raw]}).cases[0]
        except ValidationError as exc:
            problems += [
                f"{_where(index, name, tuple(e['loc'][2:]))}: {e['msg']}" for e in exc.errors()
            ]
            continue
        if not name:
            problems.append(f"{_where(index, None, ('name',))}: every case needs a name")
        elif name in names:
            problems.append(
                f"{_where(index, name, ('name',))}: cases[{names[name]}] has the same name;"
                " names must be unique, since import matches cases by name"
            )
        else:
            names[name] = index
        fixture: FlowFixture | None = None
        if _is_flow_suite(suite_kind):
            if parsed.fixture is None:
                problems.append(f"{_where(index, name, ('fixture',))}: a workflow case needs one")
            else:
                try:
                    fixture = FlowFixture.model_validate(parsed.fixture)
                except ValidationError as exc:
                    problems += _errors(exc, index, name, "fixture")
        elif parsed.fixture is not None:
            problems.append(f"{_where(index, name, ('fixture',))}: a conversation case has none")
        assertions = list(parsed.assertions)
        try:
            parse_assertions(assertions)  # stored the way every other write stores them
        except ValidationError as exc:
            problems += _errors(exc, index, name, "assertions")
            assertions = []
        if (
            fixture is not None
            and fixture.basis is not None
            and draft_hash is not None
            and fixture.basis.definition_hash != draft_hash
        ):
            stale_basis.append(name or f"cases[{index}]")
        cases.append(
            ImportedCase(
                name=name,
                input=parsed.input,
                assertions=assertions,
                weight=parsed.weight,
                fixture=fixture,
            )
        )
    if problems:
        raise CaseFileError("invalid_file", "the file has problems; nothing was imported", problems)

    warnings: list[str] = []
    if flow_file and spec is not None and spec.flow and flow_slug and spec.flow != flow_slug:
        warnings.append(f"The file was written for workflow “{spec.flow}”, not “{flow_slug}”.")
    if stale_basis:
        warnings.append(
            "Written against another version of the workflow — check they still fit: "
            + ", ".join(stale_basis)
        )
    findings = _secret_findings(text)
    if findings:
        warnings.append("The file has material that looks like secrets: " + "; ".join(findings))
    return ParsedSuiteFile(cases=cases, warnings=warnings)
