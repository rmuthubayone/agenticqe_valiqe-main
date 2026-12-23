"""References to values in a scenario, written {{...}} in a step's data, args, variables and fixtures:

    {{order.Order Number}}   column Order Number of step order: what it produced (written, assign, capture), else
                             the value its data sheet had (an input of that step)
    {{scenario.Email}}       column Email of the scenario's data row
    {{Order Number}}         the latest value produced under that name: the last earlier step that produced it,
                             else the scenario's data row
    {{secret:Portal Password}}  a secret: the environment variable PORTAL_PASSWORD, else the step framework's .env
    {{run.number}}           a number new for each run (each data row of it): the seconds from 2020-01-01 UTC to
                             when the row started, e.g. 217238400, or the next one when a run on this machine
                             took that one already (side by side, BUG-80). For values an application refuses twice
                             (a username, an ID number): "user{{run.number}}" is new on every run.
    {{run.number:8}}         its last 8 digits (zero-padded): a value of a fixed length ("9{{run.number:8}}" is
                             a 9-digit number); 8 digits change for 3 years before one comes back

A text that is a single reference keeps the value as it is; references inside a longer text are replaced by their
text. While planning (nothing run yet) the values of earlier steps are Pending: what will be there.

A value a step reads by its name (a column, {{Name}}) is looked for, in this order:
    1. the scenario's "shared" value of that field: one value for every step (but the step it is taken from, and
       the steps before that one)
    2. the latest earlier step that gave it, under its name or a name of the same field (fields.json: one
       framework's Article is another's SKU)
    3. the scenario's data row, under its name or a name of the same field
"""
import re
import time
from dataclasses import dataclass
from datetime import datetime, timezone

# {{run.number}}: seconds from this moment
RUN_EPOCH = datetime(2020, 1, 1, tzinfo=timezone.utc).timestamp()
RUN_NUMBER = re.compile(r"^number(?::(\d{1,2}))?$")


def simple(name):
    """A column name as fields are compared: case and extra spaces ignored."""
    return " ".join(str(name).split()).lower()

REF = re.compile(r"\{\{\s*(.+?)\s*\}\}")


@dataclass(frozen=True)
class Pending:
    """A value an earlier step will produce (planning only)."""
    step: str
    column: str

    def __str__(self):
        return f"<{self.step}.{self.column}>"


@dataclass(frozen=True)
class Ref:
    text: str           # as written, without the braces
    kind: str           # step | scenario | run | latest | secret
    column: str
    step: str = None


class RefError(ValueError):
    pass


def parse(text, step_ids):
    """A reference's parts: {{step.Column}} when the part before the first '.' is a step id (or scenario)."""
    if text.lower().startswith("secret:"):
        return Ref(text, "secret", text.split(":", 1)[1].strip())
    head, dot, rest = text.partition(".")
    if dot and head == "scenario":
        return Ref(text, "scenario", rest.strip())
    if dot and head == "run":
        return Ref(text, "run", rest.strip())
    if dot and head in step_ids:
        return Ref(text, "step", rest.strip(), head)
    return Ref(text, "latest", text)


def refs_in(value, step_ids):
    if not isinstance(value, str):
        return []
    return [parse(m.group(1), step_ids) for m in REF.finditer(value)]


class Context:
    """The values of one run of a scenario (one data row): the scenario's row, and per step what it produced and
    the data sheet it ran with."""

    def __init__(self, scenario_row, step_ids, frameworks=None, same=None, shared=None, run_number=None):
        """frameworks: step id -> its framework; same: the same-field groups (config.parsed_same_fields);
        shared: the scenario's one-value-for-every-step fields; run_number: {{run.number}} (default: now's)."""
        self.run_number = int(time.time() - RUN_EPOCH) if run_number is None else int(run_number)
        self.scenario = dict(scenario_row)
        self.step_ids = list(step_ids)
        self.frameworks = dict(frameworks or {})
        self.same = list(same or [])
        self.shared = dict(shared or {})
        self.produced = {}      # step id -> {column: value}
        self.sheets = {}        # step id -> {column: value} (the step's data row after its run)
        self.environment = None  # the environment chosen for the run (GAP-26): over all but a step's own
        self._sharing = False

    def record(self, step_id, produced, sheet):
        self.produced[step_id] = dict(produced)
        self.sheets[step_id] = dict(sheet)

    def names(self, column, framework):
        """(the names of column's field: {(framework or None, name)}, the labels of its groups), names simplified."""
        key = simple(column)
        names, labels = {(None, key)}, set()
        for group in self.same:
            if any(simple(n) == key and (f is None or framework is None or f == framework) for f, n in group["fields"]):
                names |= {(f, simple(n)) for f, n in group["fields"]}
                labels.add(simple(group["name"]))
        return names, labels

    def latest(self, column, current_step=None):
        """(value, source) of a value read by its name in step current_step: the shared value of its field, else the
        latest earlier step's under its name or a same field's, else the scenario data's; (None, None)."""
        framework = self.frameworks.get(current_step)
        names, labels = self.names(column, framework)
        if not self._sharing:
            found = self._shared(column, names, labels, current_step)
            if found:
                return found
        for step_id in reversed(self.step_ids):
            produced = self.produced.get(step_id, {})
            if column in produced:
                return produced[column], f"from step {step_id}"
            giver = self.frameworks.get(step_id)
            for name, value in produced.items():
                if any(n == simple(name) and (f is None or f == giver) for f, n in names):
                    return value, f"from step {step_id} (as {name})"
        if self.scenario.get(column) not in (None, ""):
            return self.scenario[column], "scenario data"
        for name, value in self.scenario.items():
            if value not in (None, "") and any(n == simple(name) for _, n in names):
                return value, f"scenario data (as {name})"
        return None, None

    def _shared(self, column, names, labels, current_step):
        for key, text in self.shared.items():
            k = simple(key)
            if not (k in labels or any(n == k for _, n in names)):
                continue
            # taken from a step: that step and the steps before it read their own value
            refs = [r for r in refs_in(text, self.step_ids) if r.kind == "step"]
            if current_step in self.step_ids and any(
                    self.step_ids.index(r.step) >= self.step_ids.index(current_step) for r in refs):
                return None
            self._sharing = True
            try:
                value, sources = self.resolve(text, current_step)
            except RefError:
                return None, f"shared {key}: not given yet"       # e.g. its column not in the test data yet
            finally:
                self._sharing = False
            return value, f"shared {key}: " + (", ".join(sources) or "value")
        return None

    def lookup(self, ref, current_step, after=False):
        """(value, source) of a reference made in step current_step. Fails for a step that is not earlier, or a
        value nothing has. after: made after current_step ran (a condition, e2e/conditions.py): that step's own values
        count too; with current_step None, every step's."""
        if ref.kind == "step":
            if ref.step not in self.step_ids or not self._before(ref.step, current_step, after):
                raise RefError(f"{{{{{ref.text}}}}}: step '{ref.step}' does not come before step '{current_step}'")
            if ref.column in self.produced.get(ref.step, {}):
                return self.produced[ref.step][ref.column], f"from step {ref.step}"
            if ref.step in self.sheets and ref.column in self.sheets[ref.step]:
                return self.sheets[ref.step][ref.column], f"step {ref.step}'s data"
            if ref.step not in self.produced:
                raise RefError(f"{{{{{ref.text}}}}}: step '{ref.step}' has not run")
            raise RefError(f"{{{{{ref.text}}}}}: step '{ref.step}' has no '{ref.column}' (it produced: "
                           f"{', '.join(self.produced[ref.step]) or 'nothing'})")
        if ref.kind == "run":
            found = RUN_NUMBER.match(ref.column.replace(" ", ""))
            if not found:
                raise RefError(f"{{{{{ref.text}}}}}: a run gives {{{{run.number}}}}, or its last digits "
                               f"{{{{run.number:8}}}}")
            digits = str(self.run_number)
            if found.group(1):
                size = int(found.group(1))
                digits = digits[-size:].zfill(size)
            return digits, "run number"
        if ref.kind == "scenario":
            if ref.column not in self.scenario:
                raise RefError(f"{{{{{ref.text}}}}}: the scenario data has no column '{ref.column}'")
            return self.scenario[ref.column], "scenario data"
        if ref.kind == "latest":
            value, source = self.latest(ref.column, None if after else current_step)
            if source is None:
                raise RefError(f"{{{{{ref.text}}}}}: no earlier step produces '{ref.column}' and the scenario data "
                               f"has no value for it (an input of an earlier step: {{{{<step>.{ref.column}}}}})")
            return value, source
        raise RefError(f"{{{{{ref.text}}}}}: a secret is not a value here")

    def _before(self, step, current_step, after=False):
        """Whether step's values are there for current_step (after: also current_step's own; None: every step's)."""
        if current_step is None:
            return True
        at, here = self.step_ids.index(step), self.step_ids.index(current_step)
        return at <= here if after else at < here

    def resolve(self, value, current_step, secret=None, after=False):
        """(value, sources) of a text with references. secret(name) gives a secret's value; without it a secret
        reference fails. after: the text is read after current_step ran (lookup)."""
        if not isinstance(value, str):
            return value, []
        matches = list(REF.finditer(value))
        if not matches:
            return value, []
        sources = []

        def one(match):
            ref = parse(match.group(1), self.step_ids)
            if ref.kind == "secret":
                if secret is None:
                    raise RefError(f"{{{{{ref.text}}}}}: secrets go in \"variables\", fixtures or keyword args")
                sources.append("secret")
                return secret(ref.column)
            found, source = self.lookup(ref, current_step, after)
            sources.append(source)
            return found

        if len(matches) == 1 and matches[0].span() == (0, len(value)):
            return one(matches[0]), sources
        return REF.sub(lambda m: "" if (v := one(m)) is None else str(v), value), sources
