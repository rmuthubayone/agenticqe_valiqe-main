"""Execution report of a Robot Framework run: one self-contained HTML page per test (and a PDF of it), and an index
page when the run has several tests: each test with its result, and a data summary of the values each test wrote.

    python Libraries/ExecutionReport.py [output.xml] [--out <folder>] [--pdf | --no-pdf] [--title <text>]
                                        [--read <keyword>]... [--write <keyword>]... [--base <folder>]
    robot --listener Libraries/ExecutionReport.py ...      made when robot has written output.xml

run.ps1 makes the report after the run (after the rerun merge too), the E2E runner after its merge, and the listener
after a run started from VS Code or the workbook. EXECUTION_REPORT in config.json lists the formats: html and / or pdf
(printed from the page by Microsoft Edge); [] for no report. Default: html.

Each page has five sections, each one collapsible:
1. Execution summary: result, duration, steps passed, validations passed, screenshots, environment and data row.
2. Input test data: the values the test read with its read keyword (Get Data; --read names others), where each came
   from, and the common row of the environment. Secrets (passwords, keys, PINs, card numbers) are masked in full,
   e-mail addresses and user names partly, everywhere in the report.
3. Output test data: the values the test wrote with its write keyword (Set Data; --write names others) and the step
   that wrote them. The value before the run is known only when the test read that column first (a write overwrites
   the data file).
4. Validation points: every check, with the field checked, the value expected and the value found. A check is a
   keyword named with Should, Validate or Verify that runs no such keyword itself (a wrapper counts as the checks
   inside it), or a Browser getter with an assertion (Get Text  locator  ==  value). Checks inside Run Keyword And
   Return Status / Ignore Error are probes, not validations; of Wait Until Keyword Succeeds only the last attempt
   counts. The suite setup and test teardown are not validated.
5. Execution report: one card per step with its duration, result and screenshots. The steps are the keywords of the
   test (when its body is one keyword, the keywords inside it); the data keywords are left out; the suite setup and
   the test teardown are the first and last steps.

Pages go to <folder of output.xml>/report/<suite> - <test>.html (--out changes the folder), with the screenshots in
them, so a page can be mailed alone.

The same file is in every framework of a scenario project and in the scenario project: change it in one and copy it
to the others.
A problem making the report is printed as a warning: it never changes the run's result.
"""
import argparse
import base64
import html
import json
import mimetypes
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import warnings
from datetime import datetime
from pathlib import Path

warnings.filterwarnings('ignore', category=UserWarning, module='robot')
from robot.api import ExecutionResult  # noqa: E402

PROJECT = Path(__file__).resolve().parents[1]
FORMATS = ('html', 'pdf')
# agent/src/secret_values.py's rule with secret_words.json's words (this library runs in a framework's own Python,
# so it keeps a copy; a test checks they agree): whole secret words of the column name, split at camelCase,
# letters and digits, _ - . and spaces
SECRET = re.compile(r'\b(?:pass|password|passwd|passphrase|passcode|pwd|secret|token|csrf|xsrf|api ?key|pin ?code|pin|otp|totp|cvv|cvc|security ?code|card ?number|card ?no|card ?num|ssn|social ?security)s?\b')
USER = re.compile(r'user', re.I)
EMAIL = re.compile(r'^([^@\s]{1,2})[^@\s]*@([^@\s.])[^@\s]*(\.[^@\s.]+)$')
# the keywords through which a test reads and writes its data: the Robot family's (e2e/framework_maps/robot.json),
# as a listener in a framework; the Scenario Builder's runner passes each framework's own (--read / --write)
READ_KEYWORDS = ('Get Data',)
WRITE_KEYWORDS = ('Set Data',)
CHECK = re.compile(r'\b(should|validate|verify)\b', re.I)
OPERATORS = {'==', '!=', '<', '>', '<=', '>=', '*=', '^=', '$=', 'equal', 'equals', 'should be', 'inequal',
             'should not be', 'contains', 'not contains', 'starts', 'ends', 'matches', 'validate', 'then'}
PROBES = {'run keyword and return status', 'run keyword and ignore error', 'run keyword and expect error',
          'run keyword and warn on failure'}
UTILITY_LIBRARIES = {'BuiltIn', 'Collections', 'String', 'DateTime', 'OperatingSystem'}  # not steps (checks are)
RETRY = 'wait until keyword succeeds'
NAMED = re.compile(r'^[a-z_]+=')                          # a named argument: msg=..., ignore_case=True
ASSIGN = re.compile(r'^([$@&]\{[^}]+\}) = (.*)$', re.S)
VARIABLE = re.compile(r'[$@&%]\{([^}]+)\}')
GETTER_LOG = re.compile(r'^[A-Z][\w ]{0,30}?(?: is)?: (.*)$', re.S)  # Browser: "Text: ['x']", "Attribute is: 'y'"
IMG = re.compile(r'<img src="([^"]+)"')
EDGE = (r'C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe',
        r'C:\Program Files\Microsoft\Edge\Application\msedge.exe')
e = html.escape


# ---------------------------------------------------------------- values

def secret_column(name):
    text = re.sub(r'([a-z0-9])([A-Z])', r'\1 \2', str(name or ''))
    text = re.sub(r'([A-Z])([A-Z][a-z])', r'\1 \2', text)
    text = re.sub(r'([A-Za-z])([0-9])', r'\1 \2', text)
    text = re.sub(r'([0-9])([A-Za-z])', r'\1 \2', text)
    return bool(SECRET.search(re.sub(r'[^A-Za-z0-9]+', ' ', text).strip().lower()))


def mask(column, value):
    """The value as the report shows it, and whether it is masked."""
    value = '' if value is None else str(value)
    if not value:
        return value, False
    if secret_column(column):
        return '••••••••', True
    match = EMAIL.match(value)
    if match:
        return f"{match[1]}••••@{match[2]}••••{match[3]}", True
    if USER.search(column):
        return value[:2] + '••••', True
    return value, False


def humanize(variable):
    """${gift_card_balance} -> Gift card balance."""
    return VARIABLE.sub(lambda match: match[1], variable).replace('_', ' ').strip().capitalize()


def duration(seconds):
    seconds = int(round(seconds))
    return f"{seconds // 60}m {seconds % 60:02d}s" if seconds < 3600 else \
        f"{seconds // 3600}h {seconds % 3600 // 60:02d}m"


def when(moment):
    return moment.strftime('%d %b %Y, %H:%M:%S') if moment else ''


def safe(name):
    return re.sub(r'[<>:"/\\|?*]+', '_', name).strip()[:120]


def norm(name):
    """A keyword name as Robot compares it: case, spaces and underscores ignored."""
    return re.sub(r'[\s_]', '', str(name)).lower()


def keywords(item):
    return [child for child in getattr(item, 'body', ()) if child.type == 'KEYWORD']


def positional(keyword):
    return [arg for arg in keyword.args if not NAMED.match(arg)]


def resolve(text, scope):
    """text with the variables known in scope (name -> (value, field)) replaced by their values."""
    def value(match):
        if match[1] == 'SPACE':
            return ' '
        return scope.get('${%s}' % match[1], (match[0],))[0]
    return VARIABLE.sub(value, text)


def assigned_value(keyword):
    """The value the keyword's first assigned variable got, from its log message; None when not logged."""
    if not keyword.assign:
        return None
    name = keyword.assign[0].rstrip('= ')
    for message in keyword.body:
        if message.type == 'MESSAGE':
            match = ASSIGN.match(message.message)
            if match and match[1] == name:
                return match[2]
    return None


# ---------------------------------------------------------------- test data files

def read_rows(path):
    """The rows of sheet Data of a test data file (.json or .xlsx): column -> text; [] when it cannot be read."""
    try:
        if path.suffix.lower() == '.json':
            rows = json.loads(path.read_text(encoding='utf-8-sig')).get('Data', [])
            return [{column: ','.join(map(str, value)) if isinstance(value, list) else
                     ('' if value is None else str(value)) for column, value in row.items()} for row in rows]
        import openpyxl
        book = openpyxl.load_workbook(path, read_only=True, data_only=True)
        try:
            lines = list(book['Data'].iter_rows(values_only=True))
        finally:
            book.close()
        header = [str(cell).strip() if cell is not None else '' for cell in (lines[0] if lines else ())]
        return [{column: '' if cell is None else str(cell) for column, cell in zip(header, line) if column}
                for line in lines[1:] if any(cell not in (None, '') for cell in line)]
    except Exception:  # a missing, open or broken file: the report goes on without it
        return []


def data_file(folder, stem):
    """folder/stem.json or .xlsx, the format of TEST_DATA_FORMAT (config.json) first; None when neither exists."""
    order = ('.xlsx', '.json') if config().get('TEST_DATA_FORMAT') == 'excel' else ('.json', '.xlsx')
    return next((folder / f"{stem}{ext}" for ext in order if (folder / f"{stem}{ext}").is_file()), None)


def data_files(suite_source):
    """The suite's data file and the common data file, found as Data.resource finds them: Data in the folder with
    app.json above the suite (an application folder), else the project's Test Data."""
    if not suite_source:
        return None, None
    source = Path(suite_source)
    project = next((folder for folder in source.parents if (folder / 'Test Data').is_dir()), None)
    folder = next((folder / 'Data' for folder in source.parents if (folder / 'app.json').is_file()), None)
    folder = folder or (project / 'Test Data' if project else None)
    data = data_file(folder, source.stem) if folder else None
    common = data_file(project / 'Test Data', 'Common Test Data') if project else None
    return data, common


_config = None


def config():
    global _config
    if _config is None:
        try:
            _config = json.loads((PROJECT / 'config.json').read_text(encoding='utf-8-sig'))
        except (OSError, ValueError):
            _config = {}
    return _config


def configured_formats():
    """EXECUTION_REPORT of config.json: a list or a comma-separated text; html when it is not there."""
    value = config().get('EXECUTION_REPORT', ['html'])
    if isinstance(value, str):
        value = value.split(',')
    return [name for name in (str(item).strip().lower() for item in value or []) if name in FORMATS]


# ---------------------------------------------------------------- screenshots

_pabot = {}


def pabot_folders(base):
    """(suite source, test name) -> the pabot_results/<n> folder of the process that ran that test (its screenshots
    are there, numbered from 1 in every process); empty when the run was not a pabot run."""
    if base not in _pabot:
        found = {}
        for output in sorted((base / 'pabot_results').glob('*/output.xml')):
            try:
                for test in ExecutionResult(str(output)).suite.all_tests:
                    found.setdefault((str(test.parent.source).lower(), test.name), output.parent)
            except Exception:  # an unreadable process output: its tests' screenshots show as not found
                continue
        _pabot[base] = found
    return _pabot[base]


def suite_folders(test, base):
    """The folders a test's screenshot paths are relative to, deepest first: the folder of the pabot process that ran
    it, for a merged run (E2E) the folder of each suite the test is in (a suite '01 Order (Orders)' ran in folder
    '01 Order'), and the output.xml folder."""
    folders, folder = [base], base
    process = pabot_folders(base).get((str(test.parent.source).lower(), test.name))
    if process:
        folders.insert(0, process)
    chain = []
    suite = test.parent
    while suite is not None and getattr(suite, 'type', '') == 'SUITE':
        chain.insert(0, suite)
        suite = suite.parent
    for suite in chain:
        name = re.sub(r' \([^)]*\)$', '', suite.name)
        if (folder / name).is_dir():
            folder = folder / name
            folders.insert(0, folder)
    return folders


def locate(src, folders):
    if src.startswith('data:') or Path(src).is_absolute():
        return src
    for folder in folders:
        if (folder / src).is_file():
            return folder / src
    return folders[-1] / src


def screenshots(item, folders):
    """[(caption, path or data URI)] of the screenshots logged below item, in order. The caption is the description
    given to the screenshot or evidence keyword (Capture Evidence  Checkout page, Take Screenshot  Order Details),
    else the name of the keyword that took it."""
    found = []

    def caption_of(keyword, caption):
        if not re.search(r'screenshot|evidence', keyword.name, re.I):
            return keyword.name
        for arg in positional(keyword):
            if arg and not re.search(r'\.(png|jpe?g)$|[\\/]|^EMBED$|\{index\}', arg, re.I):
                return arg
        return caption

    def walk(node, caption):
        for child in getattr(node, 'body', ()):
            if child.type == 'MESSAGE':
                for src in IMG.findall(child.message) if child.html else ():
                    found.append((caption, locate(src, folders)))
            elif child.type == 'KEYWORD':
                walk(child, caption_of(child, caption))
            else:
                walk(child, caption)

    walk(item, getattr(item, 'name', ''))
    return found


def embed(source):
    if isinstance(source, str) and source.startswith('data:'):
        return f'<img src="{e(source)}" alt="Screenshot">'
    path = Path(source)
    if not path.is_file():
        return f'<p class="hint">Screenshot not found: {e(str(path))}</p>'
    mime = mimetypes.guess_type(path.name)[0] or 'image/png'
    data = base64.b64encode(path.read_bytes()).decode('ascii')
    return f'<img src="data:{mime};base64,{data}" alt="{e(path.name)}">'


# ---------------------------------------------------------------- validations

def assertion_at(keyword):
    """The position of the assertion operator in a Browser getter's arguments (Get Text  locator  ==  value: 1);
    None for any other keyword."""
    if not keyword.name.lower().startswith('get '):
        return None
    args = positional(keyword)
    return next((index for index, arg in enumerate(args[1:], 1) if arg.strip().lower() in OPERATORS), None)


def is_check(keyword):
    return bool(CHECK.search(keyword.name)) or assertion_at(keyword) is not None


def field_of(keyword, scope):
    """The field of a desktop application a getter read: the tooltip / id of a Get Value keyword, 'Status bar' for
    the status bar message; None for other keywords."""
    name = keyword.name.lower()
    if 'statusbar' in name or 'status bar' in name:
        return 'Status bar'
    if 'get value' in name and keyword.args:
        field = resolve(keyword.args[0], scope)
        return None if VARIABLE.search(field) else field
    return None


def wrapper_field(wrapper):
    """The field a check wrapper is about, from its name: Validate Container Work Status -> Container Work Status,
    Status Bar Should Not Contain -> Status Bar."""
    if wrapper is None:
        return None
    name = re.sub(r'^\s*(validate|verify|check)\s+|\s+should\b.*$', '', wrapper.name, flags=re.I).strip()
    return name if name and name.lower() != wrapper.name.lower() else None


def literal_field(wrapper):
    """The field a wrapper names in its first argument (Validate Grid Value  Order Qty  ${qty}): a text without
    variables, of a wrapper with at least two arguments (with one, the argument is the value expected)."""
    args = positional(wrapper) if wrapper is not None else []
    if len(args) >= 2 and args[0] and not VARIABLE.search(args[0]) and not re.fullmatch(r'[\d.,\s-]+', args[0]):
        return args[0]
    return None


def getter_value(keyword):
    """The value a Browser getter logged ("Text: ['$200.00']" -> $200.00)."""
    for message in keyword.body:
        if message.type == 'MESSAGE' and not message.html:
            match = GETTER_LOG.match(message.message)
            if match:
                value = match[1].strip()
                if value.startswith('[') and value.endswith(']'):
                    value = value[1:-1]
                return re.sub(r'(\\n)+', ' / ', value.strip('\'"'))  # Browser logs line breaks as \n
    return ''


OPERATOR_WORDS = {'==': 'is', 'equal': 'is', 'equals': 'is', 'should be': 'is', '!=': 'is not', 'inequal': 'is not',
                  'should not be': 'is not', '*=': 'contains', 'contains': 'contains',
                  'not contains': 'does not contain', '^=': 'starts with', 'starts': 'starts with',
                  '$=': 'ends with', 'ends': 'ends with', 'matches': 'matches', '<': 'is less than',
                  '>': 'is more than', '<=': 'is at most', '>=': 'is at least'}
EQUALITY = {'==', 'equal', 'equals', 'should be'}


def phrase(name, expected):
    """The expected value as a Should... keyword checks it: Should Contain -> contains 'x'."""
    name = name.lower()
    for words, text in (('not contain', 'does not contain'), ('contain', 'contains'), ('match', 'matches'),
                        ('start', 'starts with'), ('end', 'ends with')):
        if words in name:
            return f"{text} '{expected}'"
    if re.search(r'\bnot\b', name):
        return f"is not '{expected}'"
    return expected


def unresolved(text):
    return bool(VARIABLE.search(text or ''))


def describe(check, scope, iteration, wrapper, context, step=None):
    """One validation point: name, status, message, field, expected, actual, item (the loop iteration), check.
    wrapper: the check keyword around it (the step itself when it is one); context: the keyword it ran in, below
    the step."""
    args = positional(check)
    at = assertion_at(check)
    name = check.name.lower()
    if at is not None:                                   # Get Text  locator  ==  value
        locator = args[0]
        field = literal_field(wrapper) or (humanize(locator) if VARIABLE.fullmatch(locator) else locator)
        if at == 2:                                      # Get Attribute  locator  name  ==  value
            field += f" · {resolve(args[1], scope)}"
        operator = args[at].strip().lower()
        value = ' '.join(resolve(arg, scope) for arg in args[at + 1:])
        actual = getter_value(check)
        if unresolved(value):
            value = actual if operator in EQUALITY and check.status == 'PASS' else ''
        words = OPERATOR_WORDS.get(operator, operator)
        expected = (value if words == 'is' else f"{words} '{value}'") if value else ''
    elif len(args) >= 2:                                 # Should Be Equal  ${actual}  ${expected}
        first = scope.get(args[0])
        actual = first[0] if first else ''
        field = (first[1] if first else None) or literal_field(wrapper) or wrapper_field(wrapper) or \
            (humanize(args[0]) if VARIABLE.fullmatch(args[0]) else check.name)
        expected = resolve(args[1], scope)
        equality = ('should be' in name or 'equal' in name) and not re.search(r'\bnot\b', name)
        if unresolved(expected) and equality and check.status == 'PASS':
            expected = actual                            # it passed: the value expected is the value found
        elif unresolved(expected) and wrapper is not None and len(positional(wrapper)) == 1:
            expected = resolve(positional(wrapper)[0], scope)   # Status Bar Should Not Contain  not in the database
        expected = '' if unresolved(expected) else phrase(name, expected)
    else:                                                # Should Not Be Empty  ${values}, ... No More Items  1
        value = resolve(args[0], scope) if args else ''
        tail = re.match(r'should\s+(.*)$', check.name, re.I)
        if tail and args and VARIABLE.fullmatch(args[0]):  # a condition on a value: Should Be True, Not Be Empty
            field = literal_field(wrapper) or wrapper_field(wrapper) or humanize(args[0])
            expected = re.sub(r'\bbe\s+', '', tail[1].lower())
            actual = '' if unresolved(value) else value
        else:                                            # a keyword that checks by itself, with its arguments
            field = literal_field(wrapper) or check.name
            expected, actual = ('' if unresolved(value) else value), ''
    failed = re.match(r"Value should be '(.*)', but was '(.*)'$", check.message or '', re.S)
    if failed:
        expected, actual = failed[1], failed[2]
    where = wrapper.name if wrapper is not None and wrapper is not step else context
    return {'name': check.name, 'status': check.status, 'message': check.message, 'field': field,
            'expected': expected, 'actual': actual[:300], 'item': iteration,
            'check': f"{where} › {check.name}" if where and where != check.name else check.name}


def validations(item, values):
    """The validation points below item (see the module's documentation), in order. values: variable -> value known
    before item."""
    found = []

    def walk(node, scope, iteration, wrapper, context):
        """Walks node's body with the variables assigned so far (scope: name -> (value, field)); the number of
        checks found below node. wrapper: the innermost check keyword around node; context: its keyword."""
        count = 0
        scope = dict(scope)
        body = [child for child in getattr(node, 'body', ()) if child.type != 'MESSAGE']
        if getattr(node, 'type', '') == 'KEYWORD' and node.name.lower() == RETRY:
            body = [child for child in body if child.type == 'KEYWORD'][-1:]  # the last attempt decides
        for child in body:
            if child.type == 'KEYWORD' and child.name.lower() in PROBES:
                continue
            child_iteration = iteration
            if child.type == 'ITERATION':
                child_iteration = sum(1 for sibling in body[:body.index(child) + 1] if sibling.type == 'ITERATION')
                loop_variables = getattr(child, 'assign', None)  # FOR: {name: value}; other loops have none
                for name, value in (loop_variables.items() if isinstance(loop_variables, dict) else ()):
                    scope[name] = (str(value), None)
            inner_wrapper = child if child.type == 'KEYWORD' and CHECK.search(child.name) else wrapper
            inner_context = child.name if child.type == 'KEYWORD' and not child.name.lower().startswith(
                'run keyword') else context
            inner = walk(child, scope, child_iteration, inner_wrapper, inner_context)
            if child.type == 'KEYWORD' and not inner and child.status in ('PASS', 'FAIL') and is_check(child):
                found.append(describe(child, scope, child_iteration, wrapper, context, item))
                inner = 1
            elif child.type == 'KEYWORD' and child.assign:
                value = assigned_value(child)
                if value is not None:
                    scope[child.assign[0].rstrip('= ')] = (value, field_of(child, scope))
            elif child.type == 'VAR' and child.name.startswith('${'):
                scope[child.name] = (resolve(' '.join(child.value), scope), None)
            count += inner
        return count

    if item.name.lower() in PROBES:
        return found
    scope = {name: (value, None) for name, value in values.items()}
    step_wrapper = item if CHECK.search(item.name) else None  # Validate Order: the field of the checks inside
    if not walk(item, scope, None, step_wrapper, None) and is_check(item) and item.status in ('PASS', 'FAIL'):
        found.append(describe(item, scope, None, None, None))  # the step is a check itself: Should Be True  ...
    return found


# ---------------------------------------------------------------- one test

class TestReport:
    """What one test did, read from its result (and its suite's setup)."""

    def __init__(self, test, base, read=READ_KEYWORDS, write=WRITE_KEYWORDS):
        self.test = test
        self.read, self.write = {norm(k) for k in read}, {norm(k) for k in write}
        self.write_names = tuple(dict.fromkeys(write))          # as the page names them
        self.folders = suite_folders(test, base)
        self.values = {}        # variable name -> value, as resolved from assignments
        self.masked = {}        # variable name -> masked value, for variables holding masked values
        self.secrets = set()    # values that are masked wherever they show
        self.inputs = {}        # column -> value read with a read keyword
        self.outputs = []       # (column, value, step number)
        self.steps = []         # dicts: number, name, label, status, seconds, message, shots, checks
        self._collect()
        self.data_file, self.common_file = data_files(test.parent.source)
        self.scenario = self._scenario_row()
        self.common = next((row for row in (read_rows(self.common_file) if self.common_file else [])
                            if row.get('Environment') == self.scenario.get('Environment')
                            and row.get('Identifier') == self.scenario.get('Identifier')), {})
        for column, value in list(self.inputs.items()) + list(self.common.items()):
            if mask(column, value)[1]:
                self.secrets.add(str(value))

    def _collect(self):
        suite = self.test.parent
        number = 0
        if suite.setup:
            number += 1
            self._add_step(number, suite.setup, 'Suite setup')
        body = keywords(self.test)
        while len(body) == 1 and keywords(body[0]):  # one wrapper keyword: its keywords are the steps
            body = keywords(body[0])
        for keyword in body:
            if self._is_data(keyword):
                self._data_keyword(keyword, number)
                continue
            if getattr(keyword, 'owner', None) in UTILITY_LIBRARIES and not is_check(keyword) \
                    and not re.match(r'(run keyword|wait until|repeat keyword)', keyword.name, re.I) \
                    and not screenshots(keyword, self.folders):
                self._scan_data(keyword, number)  # Set Variable, Log, Evaluate...: its values, not a step
                continue
            number += 1
            self._scan_data(keyword, number)
            self._add_step(number, keyword)
        if self.test.teardown:
            self._add_step(number + 1, self.test.teardown, 'Test teardown')

    def _is_data(self, keyword):
        return norm(keyword.name) in self.read | self.write

    def _resolve(self, text):
        def value(match):
            name = '${%s}' % match[1]
            if match[1] == 'SPACE':
                return ' '
            if name not in self.values:
                return match[0]
            return self.masked.get(name, self.values[name])
        return VARIABLE.sub(value, text)

    def _data_keyword(self, keyword, step):
        args = [self._resolve(arg) if index == 0 else arg for index, arg in enumerate(keyword.args)]
        if args and VARIABLE.search(args[0]):
            return  # a column named by a variable that was not logged
        if norm(keyword.name) in self.read and args:
            column, value = args[0], assigned_value(keyword)
            self.inputs.setdefault(column, value)
            if keyword.assign and value is not None:
                name = keyword.assign[0].rstrip('= ')
                self.values[name] = value
                shown, masked = mask(column, value)
                if masked:
                    self.masked[name] = shown
        elif norm(keyword.name) in self.write and len(args) > 1:
            value = self._resolve(args[1])
            self.outputs.append((args[0], None if VARIABLE.search(value) else value, step))

    def _scan_data(self, keyword, step):
        """Records the step's result and the read / write data calls anywhere inside it, resolving their values
        from the assignments logged before them."""
        outer = dict(self.values)  # the step's own variables do not outlive it

        def walk(node):
            for child in getattr(node, 'body', ()):
                if child.type == 'MESSAGE':
                    continue
                if child.type == 'KEYWORD' and self._is_data(child):
                    self._data_keyword(child, step)
                    continue
                walk(child)
                if child.type == 'KEYWORD' and child.assign and assigned_value(child) is not None:
                    self.values[child.assign[0].rstrip('= ')] = assigned_value(child)
                elif child.type == 'ITERATION' and isinstance(getattr(child, 'assign', None), dict):
                    self.values.update({name: str(value) for name, value in child.assign.items()})

        walk(keyword)
        self.values = outer
        result = assigned_value(keyword)
        if keyword.assign and result is not None:
            self.values[keyword.assign[0].rstrip('= ')] = result

    def _add_step(self, number, keyword, label=''):
        self.steps.append({
            'number': number, 'name': keyword.name, 'label': label, 'status': keyword.status,
            'seconds': keyword.elapsed_time.total_seconds(), 'message': keyword.message,
            'shots': screenshots(keyword, self.folders), 'checks': [] if label else validations(keyword, self.values)})

    def _scenario_row(self):
        """The data file's row whose values match everything the test read and did not write (its Environment and
        Identifier pick the common row)."""
        written = {column for column, _, _ in self.outputs}
        for row in read_rows(self.data_file) if self.data_file else []:
            if all(str(row.get(column, '')) == str(value) for column, value in self.inputs.items()
                   if value is not None and column not in written and row.get(column)):
                return row
        return {}

    def shown(self, column, value):
        """(text to show, masked): masked by its column, or because it is a secret value shown elsewhere."""
        text, masked = mask(column, value)
        if not masked and text in self.secrets:
            return mask('password', text)
        return text, masked


# ---------------------------------------------------------------- pages

def render(report, generator, project):
    test, suite = report.test, report.test.parent
    passed = test.status == 'PASS'
    status_class = 'pass' if passed else 'fail' if test.status == 'FAIL' else 'skip'
    steps_passed = sum(step['status'] == 'PASS' for step in report.steps)
    shot_count = sum(len(step['shots']) for step in report.steps)
    checks = [check for step in report.steps for check in step['checks']]
    checks_passed = sum(check['status'] == 'PASS' for check in checks)
    failed = next((step for step in report.steps if step['status'] == 'FAIL'), None)
    data_name = report.data_file.name if report.data_file else 'the test data'
    common_name = report.common_file.name if report.common_file else 'the common data'

    # 1. Summary
    details = [('Environment', e(report.scenario.get('Environment', '') or '—')),
               ('Data row', e(report.scenario.get('Identifier', '') or '—')),
               ('Started', e(when(test.start_time))), ('Ended', e(when(test.end_time))),
               ('Suite file', e(Path(suite.source).name if suite.source else suite.name)),
               ('Tags', ''.join(f'<span class="tag">{e(tag)}</span> ' for tag in test.tags) or '—'),
               ('Executed with', e(generator))]
    detail_html = ''.join(f"<div><dt>{label}</dt><dd>{value}</dd></div>" for label, value in details)
    alert = ''
    if not passed:
        where = f"Step {failed['number']}, {e(failed['name'])}. " if failed else ''
        alert = f'<div class="alert"><b>{e(test.status.title())}:</b> {where}{e(test.message)}</div>'

    # 2. Input
    def input_row(column, value, source):
        text, masked = report.shown(column, value)
        tag = ' <span class="tag mask">masked</span>' if masked else ''
        return (f'<tr><td>{e(column)}</td><td class="mono{" masked" if masked else ""}">{e(text) or "—"}{tag}</td>'
                f'<td>{e(source)}</td></tr>')

    scenario_rows, common_rows = [], []
    for column, value in report.inputs.items():
        from_common = not report.scenario.get(column) and column in report.common
        (common_rows if from_common else scenario_rows).append(
            input_row(column, value, common_name if from_common else data_name))
    for column, value in report.common.items():
        if column not in ('Environment', 'Identifier') and column not in report.inputs and value:
            common_rows.append(input_row(column, value, common_name))
    rows = []
    if scenario_rows:
        rows += ['<tr class="group"><td colspan="3">Scenario data</td></tr>'] + scenario_rows
    if common_rows:
        rows += [f'<tr class="group"><td colspan="3">Common data ({e(report.scenario.get("Environment", ""))})'
                 f'</td></tr>'] + common_rows
    input_html = ''.join(rows) or '<tr><td colspan="3" class="hint">The test read no test data.</td></tr>'

    # 3. Output
    out_rows = []
    for column, value, step in report.outputs:
        before = report.inputs.get(column)
        after = e(report.shown(column, value)[0]) if value is not None else '<span class="hint">not logged</span>'
        if before is None or value is None:
            state = '<span class="tag">written</span>'
            before_html = e(report.shown(column, before)[0]) if before is not None else \
                '<span class="hint">not read</span>'
        else:
            before_html = e(report.shown(column, before)[0]) or '—'
            state = '<span class="tag">unchanged</span>' if str(before) == str(value) else \
                '<span class="tag new">updated</span>'
        step_name = next((s['name'] for s in report.steps if s['number'] == step), '')
        out_rows.append(f"<tr><td>{e(column)}</td><td class=\"mono\">{before_html}</td>"
                        f"<td class=\"mono\"><b>{after or '—'}</b></td>"
                        f"<td>{step} · {e(step_name)}</td><td>{state}</td></tr>")
    output_html = ''.join(out_rows) or '<tr><td colspan="5" class="hint">The test wrote no data.</td></tr>'

    # 4. Validation points
    check_rows = []
    for step in report.steps:
        for index, check in enumerate(step['checks']):
            first = f'<td rowspan="{len(step["checks"])}">{step["number"]} · {e(step["name"])}</td>' \
                if index == 0 else ''
            field = e(check['field']) + (f' <span class="tag" title="Loop iteration">#{check["item"]}</span>'
                                         if check['item'] else '')
            expected = e(report.shown(check['field'], check['expected'])[0]) or '—'
            actual = e(report.shown(check['field'], check['actual'])[0]) or \
                ('<span class="hint">(empty)</span>' if check['field'] == 'Status bar' else '—')
            pill = 'pass' if check['status'] == 'PASS' else 'fail'
            message = f'<div class="msg">{e(check["message"])}</div>' if check['status'] == 'FAIL' else ''
            check_rows.append(f'<tr class="{pill}-row">{first}<td>{field}<div class="hint">{e(check["check"])}'
                              f'</div>{message}</td><td class="mono">{expected}</td><td class="mono">{actual}</td>'
                              f'<td><span class="pill {pill}">{e(check["status"])}</span></td></tr>')
    check_html = ''.join(check_rows) or '<tr><td colspan="5" class="hint">The test ran no validations.</td></tr>'

    # 5. Steps
    step_html = []
    for step in report.steps:
        status = step['status']
        css = 'fail' if status == 'FAIL' else 'skip' if status != 'PASS' or step['label'] == 'Test teardown' else ''
        title = f"{step['label']}: {step['name']}" if step['label'] else step['name']
        body = ''
        if status == 'FAIL' and step['message']:
            body += f'<div class="msg">{e(step["message"])}</div>'
        if step['shots']:
            body += '<div class="shots">' + ''.join(
                f'<figure>{embed(source)}<figcaption>{e(caption)}</figcaption></figure>'
                for caption, source in step['shots']) + '</div>'
        pill = 'pass' if status == 'PASS' else 'fail' if status == 'FAIL' else 'skip'
        step_html.append(
            f'<li class="step {css}"><div class="head"><span class="n">{step["number"]}</span>'
            f'<div class="title">{e(title)}</div>'
            f'<span class="dur">{duration(step["seconds"])}</span><span class="pill {pill}">{e(status)}</span></div>'
            + (f'<div class="body">{body}</div>' if body else '') + '</li>')

    return PAGE.format(
        style=STYLE, script=SCRIPT, project=e(project), title=e(test.name), suite=e(suite.name),
        status=e({'PASS': 'PASSED', 'FAIL': 'FAILED', 'SKIP': 'SKIPPED'}.get(test.status, test.status)),
        status_class=status_class, generated=datetime.now().strftime('%d %b %Y, %H:%M'),
        run_id=test.start_time.strftime('%Y%m%d-%H%M%S') if test.start_time else '',
        result={'PASS': 'Passed', 'FAIL': 'Failed'}.get(test.status, test.status.title()),
        duration=duration(test.elapsed_time.total_seconds()), steps=f"{steps_passed} / {len(report.steps)}",
        shots=shot_count, checks=f"{checks_passed} / {len(checks)}",
        checks_class=' fail' if checks_passed < len(checks) else '', details=detail_html, alert=alert,
        data_file=e(data_name), common_file=e(common_name), inputs=input_html, outputs=output_html,
        validations=check_html, step_list=''.join(step_html), generator=e(generator),
        write_keyword=e(' / '.join(report.write_names)))


def render_index(result, pages, generator, project):
    """The run's page: every test with its result, duration, steps, validations and a link to its page."""
    suite = result.suite
    stats = suite.statistics
    rows = []
    for test, report, page in pages:
        checks = [check for step in report.steps for check in step['checks']]
        ok = sum(check['status'] == 'PASS' for check in checks)
        pill = 'pass' if test.status == 'PASS' else 'fail' if test.status == 'FAIL' else 'skip'
        rows.append(f'<tr class="{pill}-row"><td class="test"><a href="{e(page.name)}">{e(test.name)}</a>'
                    f'<div class="hint">{e(test.parent.name)}</div></td>'
                    f'<td class="nowrap"><span class="pill {pill}">{e(test.status)}</span></td>'
                    f'<td class="nowrap">{duration(test.elapsed_time.total_seconds())}</td>'
                    f'<td class="nowrap">{sum(s["status"] == "PASS" for s in report.steps)} / {len(report.steps)}</td>'
                    f'<td class="nowrap">{ok} / {len(checks)}</td>'
                    f'<td class="hint">{e(test.message[:160]) if test.status != "PASS" else ""}</td></tr>')
    checks = [check for _, report, _ in pages for step in report.steps for check in step['checks']]
    status = 'pass' if suite.status == 'PASS' else 'fail' if suite.status == 'FAIL' else 'skip'
    # a merged output.xml (rebot) has no start time of its own: its first test's
    started = suite.start_time or min((test.start_time for test, _, _ in pages if test.start_time), default=None)
    return INDEX.format(
        style=STYLE, project=e(project), title=e(suite.name), status_class=status,
        status=e({'PASS': 'PASSED', 'FAIL': 'FAILED', 'SKIP': 'SKIPPED'}.get(suite.status, suite.status)),
        generated=datetime.now().strftime('%d %b %Y, %H:%M'), started=e(when(started)), data=data_summary(pages),
        tests=stats.total, passed=stats.passed, failed=stats.failed, skipped=stats.skipped,
        failed_class=' fail' if stats.failed else '',
        duration=duration(suite.elapsed_time.total_seconds()),
        checks=f"{sum(c['status'] == 'PASS' for c in checks)} / {len(checks)}",
        rows=''.join(rows), generator=e(generator),
        write_keyword=e(' / '.join(dict.fromkeys(name for _, report, _ in pages for name in report.write_names))))


def data_summary(pages):
    """The index's data summary: per test, the values it wrote (the last value of each field, masked
    as on its page) and the step that wrote it."""
    rows = []
    for test, report, page in pages:
        last = {}
        for column, value, step in report.outputs:
            last.pop(column, None)
            last[column] = (value, step)
        pill = 'pass' if test.status == 'PASS' else 'fail' if test.status == 'FAIL' else 'skip'
        head = (f'<td class="test" rowspan="{max(len(last), 1)}"><b>{e(test.name)}</b>'
                f'<div class="hint">{e(test.parent.name)}</div> <span class="pill {pill}">{e(test.status)}</span></td>')
        if not last:
            rows.append(f'<tr class="first">{head}<td colspan="3" class="hint">No values written.</td></tr>')
            continue
        for index, (column, (value, step)) in enumerate(last.items()):
            shown = ((f'<span class="{"masked" if report.shown(column, value)[1] else ""}">'
                      f'{e(report.shown(column, value)[0]) or "—"}</span>') if value is not None else
                     '<span class="hint">not logged</span>')
            step_name = next((s['name'] for s in report.steps if s['number'] == step), '')
            rows.append(f'<tr{" class=first" if not index else ""}>{head if not index else ""}<td>{e(column)}</td>'
                        f'<td class="mono"><b>{shown}</b></td><td class="hint">{step} · {e(step_name)}</td></tr>')
    return ''.join(rows)


def pdf_browser():
    """The browser that prints the PDF: Edge on Windows, else Edge, Chrome or Chromium found on the path."""
    found = next((path for path in EDGE if Path(path).is_file()), None) if os.name == 'nt' else None
    for name in ('msedge', 'microsoft-edge', 'google-chrome', 'google-chrome-stable', 'chromium', 'chromium-browser'):
        found = found or shutil.which(name)
    return found


def print_pdf(page):
    """page printed to PDF by Microsoft Edge (headless); None when that did not work."""
    edge = pdf_browser()
    if not edge:
        print("Execution report: no PDF, no Edge, Chrome or Chromium was found", file=sys.stderr)
        return None
    pdf = page.with_suffix('.pdf')
    pdf.unlink(missing_ok=True)
    # a profile of its own: with the user's profile, an Edge window already open takes the job over and it hangs
    with tempfile.TemporaryDirectory(prefix='execution-report-edge-', ignore_cleanup_errors=True) as profile:
        try:
            edge_process = subprocess.Popen(
                [edge, '--headless', '--disable-gpu', '--no-first-run', '--no-pdf-header-footer',
                 f'--user-data-dir={profile}', f'--print-to-pdf={pdf}', page.resolve().as_uri()],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except OSError as error:
            print(f"Execution report: no PDF of {page.name}: {error}", file=sys.stderr)
            return None
        # Edge sometimes stays open after writing the PDF: done once the file is there and its size has settled
        deadline, size = time.monotonic() + 120, -1
        while edge_process.poll() is None and time.monotonic() < deadline:
            time.sleep(0.5)
            if pdf.is_file() and pdf.stat().st_size == size > 0:
                break
            size = pdf.stat().st_size if pdf.is_file() else -1
        if edge_process.poll() is None:
            edge_process.kill()
            edge_process.wait()
    if not pdf.is_file():
        print(f"Execution report: no PDF of {page.name} (Microsoft Edge did not print it)", file=sys.stderr)
    return pdf if pdf.is_file() else None


def write_reports(output, out_dir=None, formats=None, title=None, quiet=False, read=None, write=None, base=None):
    """The report pages of output (an output.xml) in out_dir (default <its folder>/report), in formats (default
    EXECUTION_REPORT); the paths written. read / write: the names of the keywords through which the tests read and
    write their data (default the Robot family's Get Data / Set Data). base: the folder the run wrote output.xml in,
    which its screenshot paths are relative to (default the folder of output: a copy read elsewhere names it)."""
    formats = configured_formats() if formats is None else formats
    if not formats:
        return []
    output = Path(output).resolve()
    result = ExecutionResult(str(output))
    out_dir = Path(out_dir) if out_dir else output.parent / 'report'
    out_dir.mkdir(parents=True, exist_ok=True)
    generator = re.sub(r'\s*\(.*\)', '', result.generator or 'Robot Framework')
    project = title or config().get('REPORT_TITLE') or re.sub(r'[-_ ]?Framework$', '', PROJECT.name) or PROJECT.name
    pages, written, names = [], [], set()
    for test in result.suite.all_tests:
        name = f"{safe(test.parent.name)} - {safe(test.name)}"
        while name.lower() in names:  # the same test twice (a rerun kept apart, several data rows)
            name += '+'
        names.add(name.lower())
        page = out_dir / f"{name}.html"
        report = TestReport(test, Path(base).resolve() if base else output.parent, read or READ_KEYWORDS,
                            write or WRITE_KEYWORDS)
        page.write_text(render(report, generator, project), encoding='utf-8')
        pages.append((test, report, page))
        if 'pdf' in formats:
            pdf = print_pdf(page)
            if pdf:
                written.append(pdf)
        if 'html' in formats:
            written.append(page)
        else:
            page.unlink()
    if len(pages) > 1 and 'html' in formats:
        index = out_dir / 'index.html'
        index.write_text(render_index(result, pages, generator, project), encoding='utf-8')
        written.insert(0, index)
    if not quiet:
        for path in written:
            print(f"Execution report: {path}")
    return written


class ExecutionReport:
    """As a listener (robot --listener Libraries/ExecutionReport.py): the report of the run, made when robot has
    written output.xml, in EXECUTION_REPORT's formats."""

    ROBOT_LISTENER_API_VERSION = 3

    def output_file(self, path):
        try:
            write_reports(path)
        except Exception as error:  # the report must never fail the run
            print(f"[ WARN ] Execution report not made: {error}", file=sys.__stderr__)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('output', nargs='?', default='output.xml', help='Robot Framework output.xml')
    parser.add_argument('--out', help='folder for the pages (default: <folder of output.xml>/report)')
    pdf = parser.add_mutually_exclusive_group()
    pdf.add_argument('--pdf', action='store_true', help='also a PDF of every page, whatever EXECUTION_REPORT says')
    pdf.add_argument('--no-pdf', action='store_true', help='no PDF, whatever EXECUTION_REPORT says')
    parser.add_argument('--title', help='the name in the page header (default: REPORT_TITLE in config.json, else '
                                        'the project folder without -Framework)')
    parser.add_argument('--read', action='append', metavar='KEYWORD',
                        help='a keyword through which a test reads its data (repeatable; default: Get Data)')
    parser.add_argument('--write', action='append', metavar='KEYWORD',
                        help='a keyword through which a test writes a value (repeatable; default: Set Data)')
    parser.add_argument('--base', help='the folder the run wrote output.xml in, which its screenshots are found from '
                                       '(default: the folder of output.xml)')
    options = parser.parse_args(argv)
    if not Path(options.output).is_file():
        print(f"Execution report: no {options.output}", file=sys.stderr)
        return 1
    formats = configured_formats()
    if options.pdf or options.no_pdf:
        formats = [f for f in formats if f != 'pdf'] or ['html']
        formats += ['pdf'] if options.pdf else []
    try:
        write_reports(options.output, options.out, formats, options.title, read=options.read, write=options.write,
                      base=options.base)
    except Exception as error:  # reported, but a run's script goes on
        print(f"Execution report not made: {error}", file=sys.stderr)
        return 1
    return 0


STYLE = """
:root {
  --ink: #1d2733; --muted: #5b6878; --line: #dde3ea; --soft: #f4f6f9; --paper: #fff;
  --brand: #0a4f8a; --pass: #1a7f37; --pass-bg: #e7f5ec; --fail: #c62828; --fail-bg: #fdecec;
  --skip: #8a6d00; --skip-bg: #fff6d6; --mask: #6b4fbb; --mask-bg: #f1edfb;
}
* { box-sizing: border-box; }
body { margin: 0; background: #e9edf2; color: var(--ink); font: 14px/1.45 "Segoe UI", Arial, sans-serif; }
a { color: var(--brand); }
.page { max-width: 1040px; margin: 24px auto; background: var(--paper); box-shadow: 0 1px 4px rgba(0,0,0,.12); }
header.top { background: var(--brand); color: #fff; padding: 24px 32px; display: flex; justify-content: space-between; gap: 16px; flex-wrap: wrap; }
header.top .kicker { font-size: 12px; letter-spacing: .08em; text-transform: uppercase; opacity: .8; }
header.top h1 { margin: 4px 0 2px; font-size: 24px; font-weight: 600; overflow-wrap: anywhere; }
header.top .sub { opacity: .85; }
header.top .meta { text-align: right; font-size: 12px; opacity: .9; }
.pill { display: inline-block; padding: 2px 10px; border-radius: 999px; font-weight: 600; font-size: 12px; letter-spacing: .03em; }
.pill.pass { background: var(--pass-bg); color: var(--pass); }
.pill.fail { background: var(--fail-bg); color: var(--fail); }
.pill.skip { background: var(--skip-bg); color: var(--skip); }
header.top .pill { font-size: 14px; padding: 4px 14px; margin-top: 8px; }
section { padding: 24px 32px; border-top: 1px solid var(--line); }
h2 { font-size: 17px; margin: 0; display: flex; align-items: center; gap: 10px; }
h2 .num { background: var(--brand); color: #fff; width: 24px; height: 24px; border-radius: 50%; display: inline-grid; place-items: center; font-size: 13px; }
summary { list-style: none; cursor: pointer; display: flex; align-items: center; justify-content: space-between; }
summary::-webkit-details-marker { display: none; }
summary::after { content: ""; width: 8px; height: 8px; border-right: 2px solid var(--muted); border-bottom: 2px solid var(--muted); transform: rotate(-45deg); transition: transform .15s; margin-right: 6px; }
details[open] > summary { margin-bottom: 14px; }
details[open] > summary::after { transform: rotate(45deg); }
summary:hover h2 { color: var(--brand); }
summary:focus-visible { outline: 2px solid var(--brand); outline-offset: 4px; }
.toggle-all { display: flex; justify-content: flex-end; gap: 8px; padding: 10px 32px 0; }
.toggle-all button { font: inherit; font-size: 12px; color: var(--brand); background: none; border: 1px solid var(--line); border-radius: 4px; padding: 3px 10px; cursor: pointer; }
.toggle-all button:hover { background: var(--soft); }
.hint { color: var(--muted); font-size: 12px; }
p.hint { margin: 0 0 12px; }
.kpis { display: grid; grid-template-columns: repeat(5, 1fr); gap: 12px; margin-bottom: 16px; }
.kpi { border: 1px solid var(--line); border-radius: 6px; padding: 12px 14px; }
.kpi .label { color: var(--muted); font-size: 12px; }
.kpi .value { font-size: 22px; font-weight: 600; margin-top: 2px; }
.kpi.pass { border-color: #bfe3cb; background: var(--pass-bg); } .kpi.pass .value { color: var(--pass); }
.kpi.fail { border-color: #f3c1c1; background: var(--fail-bg); } .kpi.fail .value { color: var(--fail); }
.kpi.skip { border-color: #f0dc9a; background: var(--skip-bg); } .kpi.skip .value { color: var(--skip); }
.details { display: grid; grid-template-columns: repeat(2, 1fr); gap: 0 32px; margin: 0; }
.details div { display: flex; padding: 6px 0; border-bottom: 1px dashed var(--line); }
.details dt { width: 140px; color: var(--muted); flex: none; }
.details dd { margin: 0; overflow-wrap: anywhere; }
.alert { margin-top: 16px; border-left: 4px solid var(--fail); background: var(--fail-bg); padding: 10px 14px; border-radius: 0 6px 6px 0; overflow-wrap: anywhere; }
.alert b { color: var(--fail); }
table { width: 100%; border-collapse: collapse; }
th, td { text-align: left; padding: 7px 10px; border-bottom: 1px solid var(--line); vertical-align: top; overflow-wrap: anywhere; }
th { background: var(--soft); font-size: 12px; color: var(--muted); font-weight: 600; text-transform: uppercase; letter-spacing: .04em; }
.mono { font-family: Consolas, "Courier New", monospace; }
.masked { color: var(--mask); }
.tag { display: inline-block; font-size: 11px; padding: 1px 7px; border-radius: 4px; background: var(--soft); color: var(--muted); border: 1px solid var(--line); font-family: "Segoe UI", Arial, sans-serif; }
.tag.mask { background: var(--mask-bg); color: var(--mask); border-color: #dcd3f3; }
.tag.new { background: var(--pass-bg); color: var(--pass); border-color: #bfe3cb; }
.group td { background: #fafbfc; font-weight: 600; color: var(--muted); font-size: 12px; }
table.checks td[rowspan] { border-right: 1px solid var(--line); font-weight: 600; }
table.checks .hint { font-size: 11px; }
td .msg { color: var(--fail); font-size: 12px; margin-top: 4px; }
tr.fail-row td { background: var(--fail-bg); }
.steps { list-style: none; margin: 0; padding: 0; }
.step { border: 1px solid var(--line); border-radius: 6px; margin-bottom: 12px; }
.step > .head { display: grid; grid-template-columns: 34px 1fr auto auto; gap: 12px; align-items: center; padding: 10px 14px; break-inside: avoid; }
.step .n { width: 26px; height: 26px; border-radius: 50%; display: grid; place-items: center; font-weight: 600; font-size: 12px; background: var(--pass-bg); color: var(--pass); }
.step.fail { border-color: #f3c1c1; } .step.fail .n { background: var(--fail); color: #fff; }
.step.skip .n { background: var(--soft); color: var(--muted); }
.step .title { font-weight: 600; overflow-wrap: anywhere; }
.step .dur { color: var(--muted); font-size: 12px; font-variant-numeric: tabular-nums; }
.step .body { padding: 0 14px 14px 60px; }
.step .msg { color: var(--fail); background: var(--fail-bg); padding: 8px 10px; border-radius: 4px; font-size: 13px; margin-bottom: 10px; overflow-wrap: anywhere; }
.shots { display: grid; grid-template-columns: 1fr; gap: 14px; }
figure { margin: 0; break-inside: avoid; }
figure img { display: block; max-width: 100%; border: 1px solid var(--line); border-radius: 3px; }
figcaption { font-size: 12px; color: var(--muted); margin-top: 4px; }
footer { padding: 14px 32px; color: var(--muted); font-size: 12px; border-top: 1px solid var(--line); display: flex; justify-content: space-between; gap: 16px; flex-wrap: wrap; }
table.runs th, .nowrap { white-space: nowrap; overflow-wrap: normal; }
table.runs td.test { min-width: 220px; }
table.data td.test { width: 30%; background: #fafbfc; border-right: 1px solid var(--line); }
table.data tr.first td { border-top: 2px solid var(--line); }
@media (max-width: 720px) {
  .kpis { grid-template-columns: repeat(2, 1fr); } .details { grid-template-columns: 1fr; }
  section, header.top, footer, .toggle-all { padding-left: 16px; padding-right: 16px; } .step .body { padding-left: 14px; }
  .page { margin: 0; } table { font-size: 12px; } header.top .meta { text-align: left; }
  .step > .head { grid-template-columns: 34px 1fr; }
}
@page { size: A4; margin: 14mm 12mm; }
@media print {
  body { background: #fff; } .page { box-shadow: none; margin: 0; max-width: none; }
  * { -webkit-print-color-adjust: exact; print-color-adjust: exact; }
  section.execution { break-before: page; } tr { break-inside: avoid; }
  .toggle-all, summary::after { display: none; }
}
"""

SCRIPT = """<script>
// Expand / collapse all sections; every section is printed open
document.querySelectorAll('.toggle-all button').forEach(function (button) {
  button.addEventListener('click', function () {
    document.querySelectorAll('section > details').forEach(function (d) { d.open = !!button.dataset.open; });
  });
});
window.addEventListener('beforeprint', function () {
  document.querySelectorAll('section > details').forEach(function (d) { d.open = true; });
});
</script>"""

PAGE = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{title}</title>
<style>{style}</style>
</head>
<body>
<div class="page">

<header class="top">
  <div>
    <div class="kicker">Test Execution Report · {project}</div>
    <h1>{title}</h1>
    <div class="sub">Suite: {suite}</div>
    <span class="pill {status_class}">{status}</span>
  </div>
  <div class="meta">Report generated<br><b>{generated}</b><br><br>Run ID<br><b>{run_id}</b></div>
</header>

<div class="toggle-all"><button type="button" data-open="1">Expand all</button><button type="button" data-open="">Collapse all</button></div>

<section><details open>
  <summary><h2><span class="num">1</span>Execution Summary</h2></summary>
  <div class="kpis">
    <div class="kpi {status_class}"><div class="label">Result</div><div class="value">{result}</div></div>
    <div class="kpi"><div class="label">Duration</div><div class="value">{duration}</div></div>
    <div class="kpi"><div class="label">Steps passed</div><div class="value">{steps}</div></div>
    <div class="kpi{checks_class}"><div class="label">Validations passed</div><div class="value">{checks}</div></div>
    <div class="kpi"><div class="label">Screenshots</div><div class="value">{shots}</div></div>
  </div>
  <dl class="details">{details}</dl>
  {alert}
</details></section>

<section><details open>
  <summary><h2><span class="num">2</span>Input Test Data</h2></summary>
  <p class="hint">Values the test read, from <span class="mono">{data_file}</span> and <span class="mono">{common_file}</span>. <span class="tag mask">masked</span> values are hidden: passwords, keys, PINs and card numbers in full, e-mail addresses and user names partly.</p>
  <table>
    <thead><tr><th style="width:34%">Field</th><th>Value</th><th style="width:24%">Source</th></tr></thead>
    <tbody>{inputs}</tbody>
  </table>
</details></section>

<section><details open>
  <summary><h2><span class="num">3</span>Output Test Data</h2></summary>
  <p class="hint">Values the test wrote to <span class="mono">{data_file}</span> with <span class="mono">{write_keyword}</span>. The value before the run is shown when the test read that field first.</p>
  <table>
    <thead><tr><th style="width:20%">Field</th><th>Before run</th><th>After run</th><th>Set in step</th><th style="width:11%">Status</th></tr></thead>
    <tbody>{outputs}</tbody>
  </table>
</details></section>

<section><details open>
  <summary><h2><span class="num">4</span>Validation Points</h2></summary>
  <p class="hint">Every check the test made, in order: the field checked, the value expected and the value found in the application.</p>
  <table class="checks">
    <thead><tr><th style="width:24%">Step</th><th style="width:30%">Field</th><th>Expected</th><th>Actual</th><th style="width:9%">Result</th></tr></thead>
    <tbody>{validations}</tbody>
  </table>
</details></section>

<section class="execution"><details open>
  <summary><h2><span class="num">5</span>Execution Report</h2></summary>
  <p class="hint">One line per step of the test, with the screenshots it took. The values and validations are in sections 2 to 4.</p>
  <ol class="steps">{step_list}</ol>
</details></section>

<footer><span>{project} · {generator} · full details: log.html</span><span>{title}</span></footer>
</div>
{script}
</body>
</html>
"""

INDEX = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{title}</title>
<style>{style}</style>
</head>
<body>
<div class="page">

<header class="top">
  <div>
    <div class="kicker">Test Execution Report · {project}</div>
    <h1>{title}</h1>
    <div class="sub">Started {started}</div>
    <span class="pill {status_class}">{status}</span>
  </div>
  <div class="meta">Report generated<br><b>{generated}</b></div>
</header>

<section>
  <div class="kpis">
    <div class="kpi"><div class="label">Tests</div><div class="value">{tests}</div></div>
    <div class="kpi pass"><div class="label">Passed</div><div class="value">{passed}</div></div>
    <div class="kpi{failed_class}"><div class="label">Failed</div><div class="value">{failed}</div></div>
    <div class="kpi"><div class="label">Duration</div><div class="value">{duration}</div></div>
    <div class="kpi"><div class="label">Validations passed</div><div class="value">{checks}</div></div>
  </div>
  <table class="runs">
    <thead><tr><th>Test</th><th>Result</th><th>Duration</th><th>Steps passed</th><th>Validations passed</th><th>Message</th></tr></thead>
    <tbody>{rows}</tbody>
  </table>
  <p class="hint" style="margin-top:12px">Each test's page has its data, validation points and screenshots. Skipped: {skipped}.</p>
</section>

<section>
  <h2>Data Summary</h2>
  <p class="hint" style="margin-top:8px">The values each test wrote with <span class="mono">{write_keyword}</span>: the last value of each field and the step that wrote it. <span class="tag mask">masked</span> values are hidden as on the test's page.</p>
  <table class="data">
    <thead><tr><th>Test</th><th style="width:24%">Field</th><th>Value</th><th style="width:28%">Set in step</th></tr></thead>
    <tbody>{data}</tbody>
  </table>
</section>

<footer><span>{project} · {generator} · full details: log.html</span><span>{title}</span></footer>
</div>
</body>
</html>
"""

if __name__ == '__main__':
    sys.exit(main())
