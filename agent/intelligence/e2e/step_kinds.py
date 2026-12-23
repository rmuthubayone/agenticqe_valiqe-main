"""The registry of scenario step kinds (ARC-58): ONE place where a kind of step declares what it is, so a new kind
costs one declaration instead of an "if step.api" in six places.

A kind declares:
    name, key    its name ("wait") and the field of the step that marks it ({"id": "pause", "wait": 5})
    label        what the page calls it (the Type of its row, its card, its palette box); noun: "a wait" for messages
    fields       its schema: [Field(...)], what the page's form asks and checks (the property panel is built from it)
    parse        the settings checked (raises `error`), words: the step's default title from its settings
    run          how it runs: run(runner, plan, step_dir) -> (produced, {}, rc, record file); first_failure(output)
    plan         optional: plan(step, context, planning) -> StepPlan (default: texts' references resolvable)
    texts        the texts of a step that may hold {{references}} and {{secret:Name}}; outputs: the columns it keeps
    summary      the card's one line (default: words)
    uses_environment   the step may name the environment it runs against ("environment", GAP-65)
    needs_framework    False: the step has no framework (every kind here); True: a test or keyword of a framework

The framework kinds (test, keyword) are listed too (needs_framework), but run through their framework's adapter.

Usage:
    step_kinds.register(StepKind(...))           # a new kind: the scenario reader, the planner, the runner and the
                                                 # page (GET /api/step-kinds) know it from then on
    step_kinds.of_entry(entry) / of_step(step)   # the kind of a scenario's step (None: a framework step)
    step_kinds.catalog()                         # what the page's palette and property panels are built from
"""
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace

BASE_KEYS = {"id", "title", "comment", "disabled", "stage"}
FIELD_TYPES = ("text", "textarea", "number", "select", "lines", "list", "json")


@dataclass
class Field:
    name: str
    label: str
    type: str = "text"              # one of FIELD_TYPES; lines: {name: value} as "name = value" lines; list: a text per line
    required: bool = False
    default: object = None
    min: float = None
    max: float = None
    exclusive_min: bool = False     # number: above min, not at least min
    choices: list = None            # select
    help: str = ""
    max_length: int = None

    def as_dict(self):
        return {k: v for k, v in self.__dict__.items() if v not in (None, False, "") or k in ("name", "label", "type")}


@dataclass
class StepKind:
    name: str
    key: str
    label: str
    noun: str = ""
    fields: list = field(default_factory=list)
    parse: object = None            # parse(value, where) -> settings; raises `error`
    error: type = ValueError
    words: object = None            # words(settings) -> the step's default title
    run: object = None              # run(runner, plan, step_dir) -> (produced, {}, rc, record file)
    first_failure: object = None
    plan: object = None             # plan(step, context, planning) -> StepPlan
    texts: object = None            # texts(step) -> [text that may hold references]
    outputs: object = None          # outputs(settings) -> [column the step keeps]
    summary: object = None
    extra_keys: tuple = ()          # more fields of the step than BASE_KEYS (retry, until...)
    uses_environment: bool = False
    needs_framework: bool = False
    attr: str = None                # the Step attribute that also holds the settings (old code reads it)
    scalar: str = None              # the key's value IS this one field (wait: the seconds)
    description: str = ""
    note: object = None             # note(settings) -> a word of caution the page says when the step is added (or "")
    framework_object: object = None     # the stand-in framework the runner and planner ask (built when not given)

    @property
    def step_keys(self):
        return BASE_KEYS | {self.key} | set(self.extra_keys) | ({"environment"} if self.uses_environment else set())

    @property
    def framework(self):
        if self.framework_object is None:
            result = {"missing": f"the {self.noun_text} wrote no record", "exit": f"the {self.noun_text} failed"}
            fw = SimpleNamespace(name=self.label, root=Path("."), delimiter=",", family={"result": result, "data": {}},
                                 keywords={}, secret=lambda name: "", kind=self.name)
            fw.adapter = SimpleNamespace(run_step=self.run, problem=lambda f, p: None,
                                         first_failure=self.first_failure or (lambda output, step_dir=None: None))
            self.framework_object = fw
        return self.framework_object

    @property
    def noun_text(self):
        return (self.noun or self.label).split(" ", 1)[-1] if (self.noun or "").split(" ", 1)[0] in ("a", "an") \
            else (self.noun or self.label)

    def check(self, settings, where="the step"):
        """The settings as the scenario reader would take them, or an error naming what is wrong."""
        return self.parse(settings, where)

    def title_of(self, settings):
        return self.words(settings) if self.words else self.label

    def make_plan(self, step, context, planning=False):
        from e2e.planner import StepPlan
        if self.plan:
            return self.plan(step, context, planning)
        from e2e.refs import RefError
        planned = StepPlan(step=step, framework=self.framework, kind=self.name)
        planned.outputs = list(self.outputs(step_settings(step)) if self.outputs else [])
        planned.context = context
        for text in self.texts_of(step):
            try:
                context.resolve(text, step.id, secret=lambda name: "")
            except RefError as error:
                planned.errors.append(str(error))
        return planned

    def texts_of(self, step):
        return [t for t in (self.texts(step) if self.texts else []) if isinstance(t, str)]

    def as_dict(self):
        return {"name": self.name, "key": self.key, "label": self.label, "needs_framework": self.needs_framework,
                "uses_environment": self.uses_environment, "scalar": self.scalar, "description": self.description,
                "fields": [f.as_dict() for f in self.fields],
                "extra_keys": sorted(self.extra_keys), "builtin": self.name in BUILTIN}


_KINDS = {}                      # name -> StepKind, in the order of registration (the order an entry is read in)
_BOUND = []                      # (STEP_KEYS, RUN_RULES) of the scenario reader: they grow with the registry
BUILTIN = set()


def bind(step_keys, run_rules):
    """The scenario reader's key sets: every registered kind's key goes into them, now and later."""
    _BOUND.append((step_keys, run_rules))
    for kind in _KINDS.values():
        _sync(kind, step_keys, run_rules)


def _sync(kind, step_keys, run_rules):
    step_keys.update(kind.step_keys)
    if kind.key not in run_rules:
        run_rules.append(kind.key)


def register(kind):
    """A kind of step, known to the reader, the planner, the runner and the page from now on. A name is taken once."""
    if kind.name in _KINDS:
        raise ValueError(f"the step kind '{kind.name}' is registered already")
    if kind.key in {k.key for k in _KINDS.values()}:
        raise ValueError(f"the step field '{kind.key}' belongs to another kind")
    if not kind.needs_framework and (not kind.parse or not kind.run):
        raise ValueError(f"the step kind '{kind.name}' needs parse and run")
    for f in kind.fields:
        if f.type not in FIELD_TYPES:
            raise ValueError(f"the step kind '{kind.name}': field '{f.name}' has an unknown type '{f.type}'")
    _KINDS[kind.name] = kind
    for step_keys, run_rules in _BOUND:
        _sync(kind, step_keys, run_rules)
    return kind


def unregister(name):
    """Takes a kind out (for tests of a kind added on the way)."""
    kind = _KINDS.pop(name, None)
    if kind:
        for step_keys, run_rules in _BOUND:
            step_keys.discard(kind.key)
            if kind.key in run_rules:
                run_rules.remove(kind.key)


def kinds():
    return [k for k in _KINDS.values() if not k.needs_framework]


def get(name):
    return _KINDS.get(name)


def by_label(label):
    """The kind whose row Type (the page's word) is `label` (any case); None for a test or keyword."""
    wanted = str(label or "").strip().lower()
    return next((k for k in kinds() if k.label.lower() == wanted or k.name == wanted), None)


def of_entry(entry):
    """The kind a scenario's step entry (a dict) is, by its key; None: a framework step."""
    if not isinstance(entry, dict):
        return None
    return next((k for k in kinds() if entry.get(k.key) is not None), None)


def of_step(step):
    """The kind of a Step (None: a framework step)."""
    name = getattr(step, "kind_name", "") or ""
    return _KINDS.get(name) if name else None


def step_settings(step):
    kind = of_step(step)
    if kind is None:
        return None
    return step.settings if step.settings is not None else getattr(step, kind.attr or "settings", None)


def catalog():
    """What the page builds its palette and property panels from (GET /api/e2e/step-kinds): each kind with its
    schema, and the rules any step may have. Framework kinds come first (their steps are the tests of the lists)."""
    framework = [{"name": "test", "label": "Test", "needs_framework": True, "fields": [], "builtin": True,
                  "description": "A whole test of a framework, from the list of tests."},
                 {"name": "keyword", "label": "Keyword", "needs_framework": True, "fields": [], "builtin": True,
                  "description": "Keywords of one framework run as one test (in older scenarios)."}]
    from e2e import conditions
    return {"kinds": framework + [k.as_dict() for k in kinds()],
            "stages": ["setup", "main", "cleanup"],
            "operators": list(conditions.OPERATORS), "no_operand": list(conditions.NO_OPERAND)}


def settings_of_entry(kind, entry, where):
    """The settings of a step entry of this kind, checked (ConfigError-like: the kind's own error)."""
    return kind.parse(entry[kind.key], where)


def new_step_attrs(kind, settings):
    """The Step fields that hold a step of this kind: kind_name and settings, and the kind's own attribute."""
    return {"kind_name": kind.name, "settings": settings, **({kind.attr: settings} if kind.attr else {})}


# ---------------------------------------------------------------- the built-in kinds

def _register_builtin():
    from e2e import api_steps, checkpoint_steps, db_steps, wait_steps
    register(StepKind(
        name="checkpoint", key="checkpoint", label="Checkpoint", noun="a checkpoint", attr="checkpoint",
        description="The run stops until a person confirms or rejects, within a time.",
        fields=[Field("message", "What the person is asked", "text", required=True, max_length=checkpoint_steps.MESSAGE_MAX),
                Field("within", "Seconds to wait for the answer", "number", required=True, default=600, min=0,
                      exclusive_min=True, max=checkpoint_steps.WITHIN_MAX),
                Field("on_timeout", "When no one answers", "select", default="fail", choices=list(checkpoint_steps.OUTCOMES),
                      help="fail: the step fails; pass: the run goes on")],
        parse=checkpoint_steps.parse, error=checkpoint_steps.CheckpointError, words=checkpoint_steps.words,
        run=checkpoint_steps.run_step, first_failure=checkpoint_steps.first_failure,
        framework_object=checkpoint_steps.FRAMEWORK, plan=lambda step, context, planning=False: checkpoint_steps.plan(step, context)))
    register(StepKind(
        name="wait", key="wait", label="Wait", noun="a wait", attr="wait", scalar="seconds",
        description="The run pauses for some seconds, with no framework.",
        fields=[Field("seconds", "Seconds to wait", "number", required=True, default=5, min=0, exclusive_min=True,
                      max=wait_steps.WAIT_MAX)],
        parse=wait_steps.parse, error=wait_steps.WaitError, words=wait_steps.words,
        run=wait_steps.run_step, first_failure=wait_steps.first_failure,
        framework_object=wait_steps.FRAMEWORK, plan=lambda step, context, planning=False: wait_steps.plan(step, context)))
    register(StepKind(
        name="api", key="api", label="API", noun="an API", attr="api", extra_keys=("retry", "until"),
        uses_environment=True, description="A call of a web service; keeps values of its answer for later steps.",
        fields=[Field("method", "Method", "select", default="GET", choices=list(api_steps.METHODS)),
                Field("url", "Address", "text", required=True, help="http or https; {{step.Column}} fills in a value"),
                Field("status", "Expected status", "number", min=100, max=599, help="Empty: any 2xx"),
                Field("timeout", "Seconds to wait for the answer", "number", default=30, min=1, max=api_steps.TIMEOUT_MAX),
                Field("headers", "Headers", "lines", help="One per line: Name = value"),
                Field("body", "Body", "json", help="Text, or JSON"),
                Field("keep", "Values to keep", "lines", help="One per line: Column = path of the answer (a.b.0.c, status, header:Name)")],
        parse=api_steps.parse, error=api_steps.ApiError, note=api_steps.typed_secrets_note,
        words=lambda api: f"{api['method']} {api['url']}",
        run=api_steps.run_step, first_failure=api_steps.first_failure, framework_object=api_steps.FRAMEWORK,
        plan=lambda step, context, planning=False: api_steps.plan(step, context, planning),
        texts=api_steps.texts, outputs=lambda api: list((api or {}).get("keep", {}))))
    register(StepKind(
        name="database", key="database", label="Database", noun="a database", attr="database",
        uses_environment=True,
        description="A read-only query of a configured database connection; keeps values of its first rows.",
        fields=[Field("connection", "Connection", "text", required=True,
                      help="A name an administrator set up for the environment (Settings, Database connections)"),
                Field("query", "Query", "textarea", required=True, help="One read-only statement; ? stands for a parameter"),
                Field("params", "Parameters", "list", help="One value per line, in the order of the ?; {{step.Column}} fills in a value"),
                Field("keep", "Values to keep", "lines", help="One per line: Name = column, or Name = column@2 (the 2nd row)"),
                Field("expect_rows", "Rows expected", "number", min=0, help="Empty: any number"),
                Field("expect_column", "Column checked in the first row", "text"),
                Field("expect_equals", "It equals", "text")],
        parse=db_steps.parse, error=db_steps.DbError, words=db_steps.words,
        run=db_steps.run_step, first_failure=db_steps.first_failure, framework_object=db_steps.FRAMEWORK,
        plan=lambda step, context, planning=False: db_steps.plan(step, context, planning),
        texts=db_steps.texts, outputs=lambda db: list((db or {}).get("keep", {})),
        note=lambda db: ("This statement could write (" + db_steps.writes(db["query"]) + "): a run refuses it unless an "
                         "administrator allows writes on the connection.") if db_steps.writes(db["query"]) else ""))
    BUILTIN.update(_KINDS)


_register_builtin()
