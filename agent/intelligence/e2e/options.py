"""
Run options: the Robot options a person types on the Run form (every step of the run gets them).

Only options that choose what runs and how it is shown are taken: tags, tests, suites, variables, log level,
dry run, stop on failure, console width. An option that loads code (a listener, a pre-run modifier, a Python
path, a variable file, an argument file) or writes output somewhere else is refused, as is a bare path (another
suite to run). A framework's own options (frameworks.json, set by an administrator) are not checked here.

Usage:
    from e2e.options import run_options
    argv += run_options(body.get("options"))      # ValueError names the refused option
"""

# option -> takes a value; short forms map to their long name
VALUED = {"--include", "--exclude", "--test", "--suite", "--variable", "--loglevel", "--skip", "--skiponfailure",
          "--randomize", "--maxerrorlines", "--maxassignlength", "--consolewidth", "--consolecolors",
          "--consolemarkers"}
FLAGS = {"--dryrun", "--exitonfailure", "--rpa"}
SHORT = {"-i": "--include", "-e": "--exclude", "-t": "--test", "-s": "--suite", "-v": "--variable",
         "-L": "--loglevel"}
ALLOWED = sorted(VALUED | FLAGS | set(SHORT))


def headed(options):
    """The browser the run's options ask for: True for -v HEADLESS:False (the Run tab's Headed), False for
    -v HEADLESS:True, None when they say nothing (the test's own choice: headless). The last one given wins, as in
    robot. Every family's step reads it (a Playwright step as its QE_BROWSER)."""
    found, options = None, [str(o) for o in options or []]
    for n, option in enumerate(options):
        if option in ("-v", "--variable") and n + 1 < len(options):
            value = options[n + 1]
        elif option.startswith("--variable="):
            value = option.split("=", 1)[1]
        else:
            continue
        name, _, wanted = value.partition(":")
        if name.strip().upper() == "HEADLESS" and wanted.strip():
            found = wanted.strip().lower() in ("false", "no", "0", "off")
    return found


def run_options(text):
    """The Run form's options as a list of arguments; ValueError naming the first option that is not allowed."""
    tokens = str(text or "").split()
    out, i = [], 0
    while i < len(tokens):
        token = tokens[i]
        if not token.startswith("-") or token in ("-", "--"):
            raise ValueError(f"'{token}' is not a run option: the options take only "
                             f"{', '.join(ALLOWED)}")
        name, value = token, None
        if token.startswith("--") and "=" in token:
            name, value = token.split("=", 1)
        elif not token.startswith("--") and len(token) > 2 and token[:2] in SHORT:
            name, value = token[:2], token[2:]                 # -iTAG
        long = SHORT.get(name, name).lower()
        if long in FLAGS and value is None:
            out.append(token)
        elif long in VALUED:
            if value is None:
                if i + 1 >= len(tokens):
                    raise ValueError(f"{name} needs a value")
                i += 1
                out += [token, tokens[i]]
            else:
                out.append(token)
        else:
            raise ValueError(f"the run option {name} is not allowed here (it can load code or move the results); "
                             f"allowed: {', '.join(ALLOWED)}")
        i += 1
    return out
