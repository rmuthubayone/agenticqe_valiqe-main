"""API steps of a scenario (GAP-27): a call of a service between the steps of the frameworks - to set data up, to check
what a back-end did, to keep a value for the later steps - with no framework of its own:

    {"id": "status", "title": "Order status",
     "api": {"method": "GET", "url": "{{scenario.Service}}/orders/{{order.Order Number}}",
             "headers": {"Authorization": "Bearer {{secret:Service Token}}"},
             "body": {...} or "text",            sent as JSON (an object or list) or as the text
             "status": 200 or [200, 201],        the answer's status the step passes with (default: 200 to 299)
             "expect": {"state": "Shipped", "total": {"is": "more than", "to": "0"}},
                                                 values of the answer: a JSON path (a.b.0.c), "status", "header:Name"
             "keep": {"Order State": "state"},   values kept for the later steps, by the same paths
             "timeout": 30}}

Every text may hold {{references}} (e2e/refs.py); a secret ({{secret:Name}}) is read as a framework reads it - the
environment variable named after it - and never written anywhere: what the step keeps (api.json in its folder, the
run's run.json) shows *** in its place. The step runs as a framework step does (the runner calls run_step of this
module, its "adapter"), so retry, wait-until, branches and loops work for it too; a dry run calls nothing.

A step calls only the hosts an administrator allowed for the run's environment (SEC-73): API_HOSTS of the folder's
config.json, {environment: "host, host:port, *.domain"}, "*" for every environment. Any other host is refused, a
loopback or link-local address included unless it is listed itself; a redirect is followed only to an allowed host
(and loses its Authorization and Cookie headers when the host changes); an answer longer than ANSWER_MAX is refused.

Usage:
    api_steps.parse(entry["api"], where)       # checked, or ApiError
    api_steps.plan(step, context, planning)    # its StepPlan (planner.Planner.plan calls it)
"""
import json
import os
import re
import time
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import urlsplit
from types import SimpleNamespace

from e2e import conditions, secret_columns
from e2e.refs import RefError, refs_in

METHODS = ("GET", "POST", "PUT", "PATCH", "DELETE", "HEAD")
TIMEOUT_MAX = 600
ANSWER_KEPT = 2000              # characters of the answer kept in api.json
ANSWER_MAX = 10 * 1024 * 1024   # bytes of an answer read at most (SEC-73)
HOSTS_KEY = "API_HOSTS"         # config.json: {environment or "*": "host, host:port, *.domain"}
RESULT = {"missing": "the API call wrote no record", "exit": "the API call failed"}


class ApiError(ValueError):
    pass


def secret(name):
    """A secret as the frameworks read it: the environment variable named after it (upper case, other characters _)."""
    return os.environ.get(re.sub(r"[^A-Z0-9]+", "_", str(name).upper()).strip("_"))


def _first_failure(output, step_dir=None):
    try:
        record = json.loads(Path(output).read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return None
    if not record.get("problem"):
        return None
    return {"test": record.get("title") or "", "keyword": f"{record.get('method')} {record.get('url')}",
            "message": record["problem"], "screenshot": None}


# the stand-in of a framework the runner and the planner ask (name, delimiter, family, adapter, secret)
FRAMEWORK = SimpleNamespace(name="API", root=Path("."), delimiter=",", family={"result": RESULT, "data": {}},
                            keywords={}, secret=secret, kind="api")


def parse(value, where):
    """A step's "api", checked."""
    if not isinstance(value, dict):
        raise ApiError(f"{where}: \"api\" is {{\"method\": \"GET\", \"url\": \"...\", ...}}")
    unknown = set(value) - {"method", "url", "headers", "body", "status", "expect", "keep", "timeout"}
    if unknown:
        raise ApiError(f"{where}: unknown field(s) of \"api\": {', '.join(sorted(unknown))}")
    method = str(value.get("method") or "GET").upper()
    if method not in METHODS:
        raise ApiError(f"{where}: \"method\" is one of {', '.join(METHODS)}")
    if not isinstance(value.get("url"), str) or not value["url"].strip():
        raise ApiError(f"{where}: \"url\" is the address called (http or https)")
    for key in ("headers", "expect", "keep"):
        if not isinstance(value.get(key, {}), dict):
            raise ApiError(f"{where}: \"{key}\" is an object (name -> value)")
    for column, path in value.get("keep", {}).items():
        if not isinstance(path, str):
            raise ApiError(f"{where}: keep '{column}' is a path of the answer (a.b.0.c, status, header:Name)")
    for path, want in value.get("expect", {}).items():
        if isinstance(want, dict):
            try:
                conditions.parse({"value": path, **want}, f"{where}, expect '{path}'")
            except conditions.ConditionError as error:
                raise ApiError(str(error)) from None
    status = value.get("status")
    statuses = status if isinstance(status, list) else [status] if status is not None else []
    if not all(isinstance(s, int) and not isinstance(s, bool) and 100 <= s <= 599 for s in statuses):
        raise ApiError(f"{where}: \"status\" is an answer status (200) or a list of them")
    timeout = value.get("timeout", 30)
    if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or not 1 <= timeout <= TIMEOUT_MAX:
        raise ApiError(f"{where}: \"timeout\" is a number of seconds, 1 to {TIMEOUT_MAX}")
    out = dict(value, method=method, timeout=timeout)
    if statuses:
        out["status"] = statuses
    return out


def texts(step):
    """Every text of an API step that may hold references."""
    api = step.api or {}
    found = [api.get("url", "")]
    for key in ("headers", "expect"):
        for value in (api.get(key) or {}).values():
            found += [value] if isinstance(value, str) else [v for v in (value or {}).values() if isinstance(v, str)]
    found += _strings(api.get("body"))
    return [t for t in found if isinstance(t, str)]


def _strings(value):
    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        return [s for v in value.values() for s in _strings(v)]
    if isinstance(value, list):
        return [s for v in value for s in _strings(v)]
    return []


def typed_secrets(api):
    """UX-32: the header and body fields of an API step whose name says secret (or Authorization) and whose value is
    typed in rather than read with {{secret:Name}}: such a value is written into the scenario file as it is."""
    found = []
    def walk(value, name):
        if isinstance(value, dict):
            for key, inner in value.items():
                walk(inner, key)
        elif isinstance(value, list):
            for inner in value:
                walk(inner, name)
        elif (isinstance(value, str) and value.strip() and name and "{{secret:" not in value
              and (secret_columns.is_secret(name) or name.strip().lower() in ("authorization", "proxy-authorization"))):
            found.append(name)
    api = api if isinstance(api, dict) else {}
    walk(api.get("headers") or {}, None)
    walk(api.get("body"), None)
    return list(dict.fromkeys(found))


def typed_secrets_note(api):
    names = typed_secrets(api)
    return (f"{', '.join(names)} holds a value typed in, which is saved in the scenario file as it is: read it with "
            "{{secret:Name}} instead.") if names else ""


def secrets_of(step):
    """The names of the secrets an API step reads."""
    return list(dict.fromkeys(r.column for t in texts(step) for r in refs_in(t, []) if r.kind == "secret"))


def plan(step, context, planning=False):
    """The step's plan: its references resolvable (a value of a step that has not run yet is Pending while planning),
    the secrets it reads set, what it keeps."""
    from e2e.planner import StepPlan
    planned = StepPlan(step=step, framework=FRAMEWORK, kind="api")
    planned.outputs = list((step.api or {}).get("keep", {}))
    planned.context = context                   # the run's values, for run_step
    for text in texts(step):
        try:
            context.resolve(text, step.id, secret=lambda name: "")
        except RefError as error:
            planned.errors.append(str(error))
    for name in secrets_of(step):
        if secret(name) is None:
            variable = re.sub(r"[^A-Z0-9]+", "_", name.upper()).strip("_")
            planned.warnings.append(f"secret '{name}' is not set (environment variable {variable})")
    if typed_secrets(step.api):
        planned.warnings.append(typed_secrets_note(step.api))
    return planned


def problem(fw, plan):
    return None


def _resolve(value, context, step_id, used):
    """value with its references filled in; the secrets' values go into used (to hide them in what is kept)."""
    if isinstance(value, dict):
        return {k: _resolve(v, context, step_id, used) for k, v in value.items()}
    if isinstance(value, list):
        return [_resolve(v, context, step_id, used) for v in value]
    if not isinstance(value, str):
        return value

    def read(name):
        found = secret(name)
        if found:
            used.add(found)
        return found or ""
    resolved, _ = context.resolve(value, step_id, secret=read)
    return resolved


def _hidden(text, used):
    text = "" if text is None else str(text)
    for value in sorted(used, key=len, reverse=True):
        text = text.replace(value, secret_columns.MASK)
    return text


def value_at(answer, path):
    """A value of the answer: "status", "header:Name", "" or "$" (all of its text), or a JSON path a.b.0.c."""
    if path in ("", "$"):
        return answer["text"]
    if path == "status":
        return str(answer["status"])
    if path.lower().startswith("header:"):
        return answer["headers"].get(path.split(":", 1)[1].strip().lower())
    node = answer.get("json")
    for part in path.lstrip("$.").split("."):
        if isinstance(node, list) and part.isdigit() and int(part) < len(node):
            node = node[int(part)]
        elif isinstance(node, dict) and part in node:
            node = node[part]
        else:
            return None
    return node if isinstance(node, str) or node is None else json.dumps(node) if isinstance(node, (dict, list)) \
        else str(node).lower() if isinstance(node, bool) else str(node)


def allowed_hosts(config, environment):
    """The hosts API steps may call in this environment (lower case): API_HOSTS's "*" entry and the environment's."""
    table = (config or {}).get(HOSTS_KEY) or {}
    if isinstance(table, (list, str)):
        table = {"*": table}
    if not isinstance(table, dict):
        return []
    wanted = {"*", str(environment or "").strip().lower()} - {""}
    hosts = []
    for name, value in table.items():
        if str(name).strip().lower() in wanted:
            items = value if isinstance(value, list) else re.split(r"[,\s]+", str(value or ""))
            hosts += [str(h).strip().lower().rstrip(".") for h in items if str(h).strip()]
    return list(dict.fromkeys(hosts))


def host_allowed(url, hosts):
    """True when the address's host (and port) is one of hosts: "name", "name:port" or "*.domain" (its sub-domains,
    never an address in numbers)."""
    try:
        parts = urlsplit(str(url))
        host, port = (parts.hostname or "").lower().rstrip("."), parts.port
    except ValueError:
        return False
    if parts.scheme.lower() not in ("http", "https") or not host:
        return False
    port = port or (443 if parts.scheme.lower() == "https" else 80)
    numeric = bool(re.fullmatch(r"[0-9.]+|[0-9a-f:]+", host)) and ("." in host or ":" in host)
    for entry in hosts:
        found = re.fullmatch(r"\[([^\]]+)\](?::(\d+))?|([^:]+)(?::(\d+))?", entry)
        name, wanted_port = ((found.group(1) or found.group(3), found.group(2) or found.group(4)) if found
                             else (entry, None))                 # an IPv6 address without brackets
        if wanted_port and int(wanted_port) != port:
            continue
        if name == host or (name.startswith("*.") and not numeric and host.endswith(name[1:])):
            return True
    return False


EDITION_ENV = "VALIQE_EDITION"      # the edition a run's job was started by (the bridge sets it for the run's process)
HOSTS_FIELD = "Hosts API steps may call"                         # its label (e2e/folder_admin.py FOLDER_FIELDS)


def hosts_screen(edition=None):
    """Where an administrator finds the field, in the words of the edition's own screens (config/editions.json,
    "folder_settings"): the full portal and the Scenario Builder edition keep the folder's settings in different
    places. edition: its name; None: the run's (EDITION_ENV), else the full portal."""
    from qeip import editions
    try:
        where = editions.load(edition or os.environ.get(EDITION_ENV) or None).get("folder_settings")
    except ValueError:
        where = None
    return f"{where or editions.load()['folder_settings']} > Runs"


def server_name(url):
    """The server of an address as it is shown: host (and port) without any user name, lower case."""
    try:
        return urlsplit(str(url).strip()).netloc.rpartition("@")[2].lower() or str(url)
    except ValueError:
        return str(url)


def _where(environment):
    return f"the environment '{environment}'" if environment else "a run with no environment"


def not_allowed_message(found, scope="run", listed=None, edition=None):
    """The one plain message of a server an API step may not call (DEC-07), for a run (scope "run": nothing was run),
    a step (scope "step") or a redirect (scope "redirect"). found: {environment: [hosts]} (an environment of "" or
    None: a run with none); listed: {environment: True when the environment has any server listed}, for the no-list
    wording. The same words at the start of a run and at a step."""
    found = {e: list(dict.fromkeys(h)) for e, h in found.items() if h}
    names = [h for hosts in found.values() for h in hosts]
    many = len(names) > 1
    if len(found) == 1:
        environment = next(iter(found))
        who = f"{_where(environment)}: {', '.join(names)}"
        none = not (listed or {}).get(environment, True)
    else:
        who = "their environments: " + "; ".join(f"{_where(e)}: {', '.join(h)}" for e, h in found.items())
        none = False
    if none:                    # nothing is listed for it at all: say so first
        subject = {"step": "this step", "redirect": "this step's redirect"}.get(scope, "this run")
        end = {"step": " Nothing was sent.", "redirect": " The call was stopped."}.get(scope, " Nothing was run.")
        return (f"No servers are listed yet for API steps in {_where(next(iter(found)))}: {subject} calls "
                f"{', '.join(names)}.{end} An administrator adds {'them' if many else 'it'} in {hosts_screen(edition)} "
                f"({HOSTS_FIELD}).")
    are, a = ("are", "servers") if many else ("is", "a server")
    if scope == "step":
        head, tail = f"This step calls {a} that {are} not allowed for {who}.", " Nothing was sent."
    elif scope == "redirect":
        head, tail = f"This step was sent on to {a} that {are} not allowed for {who}.", " The call was stopped."
    else:
        head, tail = f"This run calls {a} that {are} not allowed for {who}.", " Nothing was run."
    return f"{head}{tail} An administrator adds {'them' if many else 'it'} in {hosts_screen(edition)} ({HOSTS_FIELD})."


def refusal(url, environment, shown=None, hosts=None, scope="step", edition=None):
    return ApiError(not_allowed_message({environment or None: [shown or server_name(url)]}, scope,
                                        {environment or None: True if hosts is None else bool(hosts)}, edition))


def literal_url(url):
    """The address when it names its server in plain words (http or https, nothing from data or variables before the
    path), else None: an address built from a value is checked when its step runs."""
    url = url.strip() if isinstance(url, str) else None
    found = re.match(r"^(https?)://([^/?#]*)", url, re.I) if url else None
    return url if found and "{" not in found.group(2) else None


def scenario_message(scenario, config, environment, first, end, edition=None):
    """The message that refuses a whole run (DEC-07), or None: the API addresses of the steps the run would run (not
    commented out; from index first to end, and the clean-up steps that always run) that name
    a server in plain words, each checked against the list of its environment (the step's own, GAP-65, else the
    run's). One check for the portal (before the job), the run itself and the dry run."""
    found, listed = {}, {}
    for i, step in enumerate(scenario.steps):
        if step.disabled or not (first <= i <= end or step.stage == "cleanup"):
            continue
        urls = [(getattr(step, "api", None) or {}).get("url")]
        urls.append(((getattr(step, "until", None) or {}).get("check") or {}).get("url"))
        env = getattr(step, "environment", None) or environment or None
        hosts = allowed_hosts(config, env)
        for url in urls:
            url = literal_url(url)
            if url and not host_allowed(url, hosts):
                found.setdefault(env, []).append(server_name(url))
                listed[env] = bool(hosts)
    return not_allowed_message(found, "run", listed, edition) if found else None


class _Redirects(urllib.request.HTTPRedirectHandler):
    """Follows a redirect only to an allowed host; drops the Authorization and Cookie headers when the host changes."""

    def __init__(self, hosts, environment, edition=None):
        super().__init__()
        self.hosts, self.environment, self.edition = hosts, environment, edition

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not host_allowed(newurl, self.hosts):
            raise refusal(newurl, self.environment, hosts=self.hosts, scope="redirect", edition=self.edition)
        new = super().redirect_request(req, fp, code, msg, headers, newurl)
        if new is not None and (urlsplit(newurl).hostname or "").lower() != (urlsplit(req.full_url).hostname or
                                                                             "").lower():
            for name in ("Authorization", "Cookie", "Proxy-authorization"):     # urllib's spelling of the names
                new.headers.pop(name, None)
                new.unredirected_hdrs.pop(name, None)
        return new


def _read(stream):
    data = stream.read(ANSWER_MAX + 1)
    if len(data) > ANSWER_MAX:
        raise ApiError(f"the answer is longer than {ANSWER_MAX // (1024 * 1024)} MB: it was not read")
    return data.decode("utf-8", "replace")


def call(method, url, headers, body, timeout, hosts=None, environment=None, edition=None):
    """(status, headers in lower case, text) of an HTTP call; an answer with an error status is an answer too.
    hosts: the allowed hosts (allowed_hosts); the call and every redirect go only to them."""
    hosts = list(hosts or [])
    if not host_allowed(url, hosts):
        raise refusal(url, environment, hosts=hosts, edition=edition)
    data = None
    headers = dict(headers)
    if body is not None:
        if isinstance(body, (dict, list)):
            data = json.dumps(body).encode("utf-8")
            headers.setdefault("Content-Type", "application/json")
        else:
            data = str(body).encode("utf-8")
    request = urllib.request.Request(url, data=data, method=method, headers=headers)
    opener = urllib.request.build_opener(_Redirects(hosts, environment, edition))
    try:
        with opener.open(request, timeout=timeout) as response:
            return response.status, {k.lower(): v for k, v in response.headers.items()}, _read(response)
    except urllib.error.HTTPError as error:
        with error:
            return error.code, {k.lower(): v for k, v in (error.headers or {}).items()}, _read(error)


def run_step(runner, plan, step_dir):
    """Calls the API (nothing in a dry run): (produced, {}, rc 0 passed / 1 failed, its record api.json)."""
    step, api = plan.step, plan.step.api
    step_dir = Path(step_dir)
    step_dir.mkdir(parents=True, exist_ok=True)
    output = step_dir / "api.json"
    used = set()
    record = {"title": step.title, "method": api["method"]}
    produced, problems = {}, []
    try:
        context = plan.context
        url = _resolve(api["url"], context, step.id, used)
        record["url"] = _hidden(url, used)
        if not re.match(r"^https?://", str(url), re.I):
            raise ApiError(f"the address is not http or https: {record['url']}")
        environment = getattr(step, "environment", None) or getattr(context, "environment", None)   # a step's own (GAP-65)
        hosts = allowed_hosts(getattr(runner, "config", None), environment)
        if not host_allowed(url, hosts):
            raise refusal(url, environment, shown=_hidden(urlsplit(str(url)).hostname or url, used), hosts=hosts,
                          edition=getattr(runner, "edition", None))
        if runner.dryrun:
            record["dry"] = True
            output.write_text(json.dumps(record, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
            return {}, {}, 0, output
        headers = {k: str(_resolve(v, context, step.id, used)) for k, v in (api.get("headers") or {}).items()}
        body = _resolve(api.get("body"), context, step.id, used) if "body" in api else None
        started = time.monotonic()
        status, answer_headers, text = call(api["method"], url, headers, body, api["timeout"], hosts, environment,
                                           getattr(runner, "edition", None))
        record.update(status=status, seconds=round(time.monotonic() - started, 2),
                      answer=_hidden(text[:ANSWER_KEPT], used))
        try:
            parsed = json.loads(text) if text.strip() else None
        except ValueError:
            parsed = None
        answer = {"status": status, "headers": answer_headers, "text": text, "json": parsed}
        allowed = api.get("status")
        if (status not in allowed) if allowed else not 200 <= status < 300:
            problems.append(f"the answer's status is {status}, not {', '.join(map(str, allowed)) if allowed else '2xx'}")
        for path, want in (api.get("expect") or {}).items():
            got = value_at(answer, path)
            rule = want if isinstance(want, dict) else {"is": "equals", "to": want}
            to = _resolve(str(rule.get("to", "")), context, step.id, used)
            operator = " ".join(str(rule.get("is") or "equals").lower().split())
            if not conditions.compare(got, operator, "" if to is None else str(to)):
                wanted = operator if operator in conditions.NO_OPERAND else f"{operator} '{_hidden(to, used)}'"
                problems.append(f"'{path}' is '{_hidden(got, used)[:80]}', expected {wanted}")
        for column, path in (api.get("keep") or {}).items():
            value = value_at(answer, path)
            if value is None:
                problems.append(f"the answer has no '{path}' to keep as {column}")
            else:
                produced[column] = value
    except (ApiError, RefError, urllib.error.URLError, OSError, ValueError) as error:
        problems.append(f"{type(error).__name__}: {_hidden(error, used)}" if not isinstance(error, ApiError)
                        else str(error))
    record["kept"] = {c: secret_columns.masked(c, _hidden(v, used)) for c, v in produced.items()}
    if problems:
        record["problem"] = "; ".join(problems)
    output.write_text(json.dumps(record, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    runner.say(f"    API      {record['method']} {record.get('url', '')} -> {record.get('status', 'no answer')}")
    return produced, {}, 1 if problems else 0, output


def first_failure(output, step_dir=None):
    return _first_failure(output, step_dir)


FRAMEWORK.adapter = SimpleNamespace(run_step=run_step, first_failure=first_failure, problem=problem)
