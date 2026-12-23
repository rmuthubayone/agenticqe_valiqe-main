"""A step's plan: what it runs, the data sheet it runs with (only the columns it needs, each with where its value comes
from), the variables it gets and what it produces. The same plan is printed by `plan` and run by `run`; while planning
the values of earlier steps are Pending.

The step's data sheet (one row), column by column:
    Environment, Identifier  the step's, else (Environment) the one chosen for the run, else frameworks.json's,
                             else the test's data sheet's, else the scenario data's (an older scenario's column),
                             else the first row of the framework's common data
    test step                the columns of the test's own data sheet (its row data_row): the previous data sheet
    the columns it reads     every column the test / keywords (and their fixtures) read, statically found
    the columns it writes    every column they write (the sheet needs the column), and each keyword's "assign"
    keyword args             an argument with a {{reference}} is read from a column of its own
A column's value:
    1. the step's "data" (a value or a {{reference}})
    2. the scenario's shared value of the field; else a value produced earlier under the same name or a name of the
       same field (fields.json), else the scenario data's: so a value moves between steps by its name alone
    3. the test's own data sheet
    4. empty: the test then reads the framework's common data (a column neither has is reported MISSING)
What a step's tests read and write is found by its framework's family (its adapter's plan, e2e/families.py); the
rest is the same for every family, with the differences in its map (e2e/framework_maps/<family>.json).
"""
import re
from dataclasses import dataclass, field
from pathlib import Path

from e2e import datasheet
from e2e.catalog import Usage, shared
from e2e.refs import Pending, RefError, refs_in

MISSING = "MISSING"


def __getattr__(name):
    """literal and FIXTURE_KEYS, of Robot steps, live in e2e/robot_steps.py (still found here)."""
    if name in ("literal", "FIXTURE_KEYS"):
        from e2e import robot_steps
        return getattr(robot_steps, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


@dataclass
class StepPlan:
    step: object
    framework: object
    kind: str
    suite_source: Path = None
    tests: list = None
    columns: list = field(default_factory=list)
    sheet: dict = field(default_factory=dict)
    sources: dict = field(default_factory=dict)
    variables: dict = field(default_factory=dict)
    secret_variables: dict = field(default_factory=dict)
    outputs: list = field(default_factory=list)
    usage: Usage = field(default_factory=Usage)
    resources: list = field(default_factory=list)
    fixtures: dict = field(default_factory=dict)        # keyword step: fixture -> [robot lines]
    body: list = field(default_factory=list)            # keyword step: the test's robot lines
    borrowed: list = field(default_factory=list)        # keyword step: the test suites its calls were taken from
    skip: dict = field(default_factory=dict)            # test step: test -> component numbers left out
    step_values: dict = field(default_factory=dict)     # Playwright step: step id / keyword -> column it produces
    defaults: dict = field(default_factory=dict)        # the test's own data sheet row (its default values)
    warnings: list = field(default_factory=list)
    errors: list = field(default_factory=list)

    @property
    def ok(self):
        return not self.errors


def inside(fw, name, plan, what):
    """A file a scenario names, resolved inside its framework's folder; None (a plan error: the step never runs)
    when the name leads out of it ('..', an absolute path or another drive)."""
    root = fw.root.resolve()
    path = (root / str(name or "")).resolve()
    if path != root and root not in path.parents:
        plan.errors.append(f"{what} '{name}' is outside the framework folder of {fw.name}: a step runs only "
                           f"files of its own framework")
        return None
    return path


def unfit_script(plan, path):
    """True (a plan error naming the file: the step never runs) when the script a step runs is empty or cut short -
    framework_writes.run_problems, the one check before every run (NEW-283)."""
    from e2e import agent_source
    problems = agent_source.by_name("framework_writes").run_problems([path])
    plan.errors += [f"{problem} (the file the step runs)" for problem in problems]
    return bool(problems)


class Planner:
    def __init__(self, frameworks, aliases=None):
        from e2e import config as settings
        self.frameworks = frameworks
        self.aliases = settings.load_aliases() if aliases is None else aliases
        self.catalogs = {}
        self.common = {}

    def catalog(self, fw):
        if fw.name not in self.catalogs:
            # kept between plans while the framework's files are unchanged
            self.catalogs[fw.name] = shared(fw.root, keywords=fw.keywords)
        return self.catalogs[fw.name]

    def common_rows(self, fw):
        if fw.name not in self.common:
            file = fw.common_data_file
            self.common[fw.name] = (file, datasheet.read_rows(file, fw.delimiter) if file else [])
        return self.common[fw.name]

    # ---------------------------------------------------------------- the plan

    def plan(self, step, context, planning=False):
        from e2e import step_kinds
        kind = step_kinds.of_step(step)
        if kind is not None:                            # wait, checkpoint, API, database...: no framework (ARC-58)
            return kind.make_plan(step, context, planning)
        fw = self.frameworks[step.framework]
        plan = StepPlan(step=step, framework=fw, kind=step.kind)
        if not fw.root.is_dir():
            plan.errors.append(f"framework folder not found: {fw.root} (frameworks.json, '{fw.name}')")
            return plan
        try:
            base, arg_columns = fw.adapter.plan(self, plan, context)       # its family's adapter
        except Exception as error:  # a file that does not parse, a sheet that cannot be read
            plan.errors.append(f"{type(error).__name__}: {error}")
            return plan
        if plan.errors:
            return plan
        plan.defaults = dict(base or {})
        self._sheet(plan, base, arg_columns, context)
        self._variables(plan, context, planning)
        plan.outputs = list(dict.fromkeys(list(plan.usage.writes) + [c.assign for c in step.calls or [] if c.assign]
                                          + list(step.capture)))
        for line in plan.usage.dynamic:
            plan.warnings.append(f"column not known before the run: {line}")
        for name in plan.usage.secrets:
            if fw.secret(name) is None:
                plan.warnings.append(f"secret '{name}' is not set (environment variable or "
                                     f"{fw.root / fw.family['data']['secrets_file']})")
        return plan

    # ---------------------------------------------------------------- the data sheet

    def _sheet(self, plan, base, arg_columns, context):
        step, fw = plan.step, plan.framework
        common_file, common_rows = self.common_rows(fw)
        # a family whose tests may read no data, or theirs without Environment / Identifier: then they are left out
        optional = fw.family["data"]["environment_identifier"] == "optional"
        if optional and not (base or plan.usage.reads or step.data or step.environment or step.identifier):
            return

        # Environment / Identifier
        for column, own, configured in (("Environment", step.environment, fw.environment),
                                        ("Identifier", step.identifier, fw.identifier)):
            chosen = getattr(context, "environment", None) if column == "Environment" else None
            for value, source in ((own, "step"), (chosen, "the run's environment"), (configured, "frameworks.json"),
                                  (base.get(column), "test data sheet"),
                                  (context.scenario.get(column), "scenario data"),
                                  (common_rows[0].get(column) if common_rows else None, "common data, first row")):
                if value not in (None, ""):
                    try:
                        value, _ = context.resolve(value, step.id)
                    except RefError as error:
                        plan.errors.append(f"{column}: {error}")
                    plan.sheet[column], plan.sources[column] = value, source
                    break
            else:
                if not optional:
                    plan.errors.append(f"no {column} for the step (set \"{column.lower()}\" on the step or in "
                                       f"frameworks.json)")
        if plan.errors:
            return
        first = [c for c in ("Environment", "Identifier") if c in plan.sheet]
        common = None
        if len(first) < 2:
            pass                                    # a test without both (optional): no common data row to find
        elif common_file is None:
            if not optional:
                data = fw.family["data"]
                plan.warnings.append(f"no common data in {fw.root / data['folder']} ({data['common_sheet']}): the "
                                     f"test data cannot start ({fw.keywords.get('initialize') or 'its first step'} "
                                     f"will fail)")
        else:
            common = next((r for r in common_rows if r.get("Environment") == str(plan.sheet["Environment"])
                           and r.get("Identifier") == str(plan.sheet["Identifier"])), None)
            pending = any(isinstance(plan.sheet[c], Pending) for c in ("Environment", "Identifier"))
            if common is None and not pending:
                plan.errors.append(f"{common_file} has no row Environment '{plan.sheet['Environment']}' / Identifier "
                                   f"'{plan.sheet['Identifier']}'")
                return

        columns = first + list(base) + list(plan.usage.reads) + list(plan.usage.writes) \
            + list(step.data) + list(arg_columns)
        plan.columns = list(dict.fromkeys(columns))
        for column in plan.columns[len(first):]:
            value, source = None, None
            if column in step.data:
                try:
                    value, sources = context.resolve(step.data[column], step.id)
                    source = "step data" + (f" ({', '.join(sources)})" if sources else "")
                except RefError as error:
                    plan.errors.append(f"data '{column}': {error}")
            elif column in arg_columns:
                try:
                    value, sources = context.resolve(arg_columns[column], step.id)
                    source = ", ".join(sources)
                except RefError as error:
                    plan.errors.append(f"argument column '{column}': {error}")
            else:
                # a column the step reads gets the value an earlier step gave; one it only carries in its sheet (a
                # column of another test of the suite) keeps the sheet's value. A Get Data ${variable} may read
                # any column: then every column of the sheet is filled
                if column in plan.usage.reads or (column in base and plan.usage.dynamic):
                    value, source = context.latest(column, step.id)      # shared, same fields, by name
                    if source and source.startswith("shared") and value in (None, ""):
                        source = MISSING
                        plan.warnings.append(f"column '{column}' is one value for every step and has none yet: VALIQE can "
                                             f"take it from an earlier step, or re-link it to a column of the test data")
                if source is None and base.get(column) not in (None, ""):
                    value, source = base[column], "test data sheet"
                if source is None:
                    if column in plan.usage.writes and column not in plan.usage.reads:
                        source = "output"
                    elif column in plan.usage.reads:
                        if common is not None and common.get(column) not in (None, ""):
                            source = "common data"
                        elif column in plan.usage.writes:
                            source = "output"
                        elif column in base or (common is not None and column in common):
                            # present with an empty value on purpose: given (blank), only a note (NEW-187)
                            value = ""
                            source = "test data sheet" if column in base else "common data"
                            plan.warnings.append(f"column '{column}' is blank in the {source}: the test reads it "
                                                 f"empty")
                        else:
                            source = MISSING
                            plan.warnings.append(f"column '{column}' has no value ({plan.framework.keywords.get('read') or 'the data call'} in "
                                                 f"{plan.usage.reads[column]}): VALIQE can take it from an earlier step, or "
                                                 f"re-link it to a column of the test data")
                    else:
                        source = "empty"
                if isinstance(value, str) and "{{" in value:
                    value = self._sheet_value(plan, context, column, value, step.id)
            plan.sheet[column], plan.sources[column] = value, source

    @staticmethod
    def _sheet_value(plan, context, column, value, step_id):
        """A value typed in the data sheet with references in it ({{run.number}}, {{scenario.X}}, a step's
        output): filled in like a step's own data (BUG-38). A secret cannot go there: the sheet is written to the
        data file the framework reads, so it would be kept in plain text."""
        if any(r.kind == "secret" for r in refs_in(value, context.step_ids)):
            plan.errors.append(f"test data '{column}': a {{{{secret:...}}}} cannot go in the data sheet (the sheet "
                               f"is written to a data file); VALIQE can pass it to the step that needs it as a "
                               f"variable or keyword argument")
            return None
        try:
            resolved, _ = context.resolve(value, step_id)
            return resolved
        except RefError as error:
            plan.errors.append(f"test data '{column}': {error}")
            return value

    # ---------------------------------------------------------------- variables

    def _variables(self, plan, context, planning):
        step, fw = plan.step, plan.framework
        for name, value in step.variables.items():
            name = name.strip("${}") if name.startswith("${") else name
            refs = refs_in(value, context.step_ids)
            if any(r.kind == "secret" for r in refs):
                if planning:
                    plan.secret_variables[name] = "<secret>"
                    continue
                try:
                    resolved, _ = context.resolve(value, step.id, secret=lambda n: self._secret(fw, n))
                    plan.secret_variables[name] = resolved
                except (RefError, KeyError) as error:
                    plan.errors.append(f"variable {name}: {error}")
                continue
            try:
                resolved, sources = context.resolve(value, step.id)
            except RefError as error:
                plan.errors.append(f"variable {name}: {error}")
                continue
            plan.variables[name] = resolved
            if sources:
                plan.sources[f"${{{name}}}"] = ", ".join(sources)

    @staticmethod
    def _secret(fw, name):
        value = fw.secret(name)
        if value is None:
            raise KeyError(f"secret '{name}' is not set (environment variable or "
                           f"{fw.root / fw.family['data']['secrets_file']})")
        return value


# ---------------------------------------------------------------- values given to columns the test does not read

def unread_values(plan, same_fields=()):
    """The values a step gives (its "data") under columns its test or keywords do not read (NEW-128): the test would
    quietly use its own defaults. [{"column", "reads", "nearest"}]; none when the step is not planned, or its reads
    are not all known (a Get Data ${variable}, a data row used whole). Read: a column the test reads, Environment /
    Identifier, or a field of a same-fields group (fields.json; same_fields: config.parsed_same_fields) with one it
    reads. nearest: the column it reads that is clearly the same one (nearest_column), or None."""
    step, usage = plan.step, plan.usage
    if not getattr(step, "data", None) or plan.errors or usage.dynamic or usage.partial:
        return []
    from e2e.config import simple
    reads = list(usage.reads)
    known = set(reads) | {"Environment", "Identifier"}
    read_names = {simple(c) for c in reads}
    grouped = set()
    for group in same_fields or ():
        names = {simple(c) for fw, c in group["fields"] if fw in (None, plan.framework.name)}
        if names & read_names:
            grouped |= names
    return [{"column": column, "reads": reads, "nearest": nearest_column(plan, column, reads)}
            for column in step.data if column not in known and simple(column) not in grouped]


def _words(name):
    text = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", str(name))
    text = re.sub(r"(?<=[A-Za-z])(?=[0-9])|(?<=[0-9])(?=[A-Za-z])", " ", text)        # "Step7" / "step_7" alike
    return sorted(set(re.findall(r"[0-9a-z]+", text.lower())))


def nearest_column(plan, column, reads):
    """The column the test reads that is clearly the one a value was given for: the only one of the same words
    ("customer_name" / "Customer Name"), else the only one the test keeps in a variable of those words (a rebuild
    that renamed the column kept its variable: accountNameStep7 = row["From Account"] for "Account Name Step 7";
    usage.names), else the only one with the same default value in the test's data sheet (the old column's
    default, or the value given when the sheet has no old column). None when none or several."""
    free = [c for c in reads if c not in plan.step.data]
    same = [c for c in free if _words(c) == _words(column)]
    if len(same) == 1:
        return same[0]
    kept = getattr(plan.usage, "names", None) or {}
    same = [c for c in free if kept.get(c) and _words(kept[c]) == _words(column)]
    if len(same) == 1:
        return same[0]
    old = plan.defaults.get(column)
    given = plan.step.data.get(column)
    wanted = old if old not in (None, "") else (given if isinstance(given, str) and "{{" not in given else None)
    if wanted in (None, ""):
        return None
    same = [c for c in free if str(plan.defaults.get(c) or "") == str(wanted)]
    return same[0] if len(same) == 1 else None


def unread_message(number, step, item):
    """The words of one value given under a column the test does not read (the check before a run, the editor)."""
    calls = ", ".join(c.keyword for c in getattr(step, "calls", None) or [])
    what = getattr(step, "title", "") or getattr(step, "test", "") or calls or getattr(step, "id", "")
    reads = item["reads"]
    shown = ", ".join(f'"{c}"' for c in reads[:12]) + (f" and {len(reads) - 12} more" if len(reads) > 12 else "")
    text = (f'step {number} ({what}) gives "{item["column"]}" but the test reads no such column '
            f'({f"it reads: {shown}" if reads else "it reads no column"})')
    if item["nearest"]:
        text += f'; "{item["nearest"]}" looks like the same column: VALIQE can re-link the value to it'
    return text


def varying_defaults(plan):
    """The columns a planned step takes from its test's data sheet default (no value from the scenario: its data,
    test data or an earlier step) although the build found that default differs between runs - an account ending,
    a balance, a date (NEW-254: the publish's data record, publish_data.varying_defaults, decided at the build by
    dated_values' one rule). A cell a person changed is theirs, not the build's default. [] when the step is not
    planned or its data file no publish wrote."""
    sheet = plan.sources.get("(base sheet)")
    relied = [c for c, source in plan.sources.items() if source == "test data sheet" and c in plan.usage.reads]
    if not sheet or plan.errors or not relied:
        return []
    try:
        from qeip.frameworks import agent_module
        publish_data = agent_module("publish_data")
        varies = publish_data.varying_defaults(sheet)
    except (ImportError, OSError, ValueError):
        return []
    return [c for c in relied if c in varies and publish_data.same_value(plan.defaults.get(c, ""), varies[c])]


def varying_message(number, step, column):
    """The words of a step that relies on a data sheet default that differs between runs (the check, the editor)."""
    what = getattr(step, "title", "") or getattr(step, "test", "") or getattr(step, "id", "")
    return (f'step {number} ({what}) takes "{column}" from its test\'s data sheet, but the build found that this '
            f'value differs between runs (a date or a record of the application, such as an account or a balance): '
            f'give the step its value (its data, the scenario\'s test data, or an earlier step)')


def expected(plan):
    """What a planned step will produce, as Pending values (for planning the steps after it)."""
    return {column: Pending(plan.step.id, column) for column in plan.outputs}

