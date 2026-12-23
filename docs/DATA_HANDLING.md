# BayOne VALIQE: data handling and security

This note says what BayOne VALIQE sends out of the machine it runs on, what stays on it, and how access is controlled.
It describes how the product works today, including the limits of its protection.

## What is sent to Claude

BayOne VALIQE uses two kinds of model. A **local model** (run by Ollama on the same machine) does most of the work.
**Claude** is used for the activities an administrator has set to Claude, and as a second try when the local
model could not answer (the choice is one settings file, `agent/model_config.json`). A call to Claude carries text
only. Depending on the activity it contains:

- the **test steps** and the data values they use;
- **page text**: element labels, titles and URL paths taken from the pages the crawler recorded, and page
  structure the model needs to choose an element;
- **failure text**: the error message and the surrounding detail of a step that failed, for diagnosis;
- the **requirement documents** an administrator gives to create API test cases.

Nothing is sent to Claude when every activity is set to the local model.

**Under which account.** By default Claude is reached through the Claude Code command-line tool on the machine,
signed in with the Claude plan (Pro or Team) of the person or company that installed it. No API key is used then:
keys found in the environment are removed from the call. Only when an administrator sets the Claude backend to
the API (`claude.backend: "api"`, `docs/DEPLOYMENT.md`) is a key used, read from the environment or a git-ignored
secrets file and sent only as a request header. How long Anthropic keeps what is sent is set by the terms of that
plan or API agreement, not by BayOne VALIQE; a client who needs different terms should use a plan that has them.
Each command-line call runs with no tools, no project files, no saved session and a temporary working folder, so
Claude can answer the prompt and do nothing else.

**One redaction point.** Every call to Claude, from every agent, goes through one function
(`agent/src/model_backend.py`): the secret values the product knows (the credentials of the configuration, the
secrets a run was given, values marked as secret in test data) are replaced by placeholders before the text leaves
the machine, and put back in the answer.

## What stays on the machine

- The **database** (users, sessions, job history, audit trail) is PostgreSQL for a new installation, on the
  machine or on a database server the client runs (SQLite where chosen on purpose or already in use). The
  **settings**, the **test cases**, the **crawl results** and the **generated tests** are files in the
  installation's own folder. None of it is sent anywhere.
- The **local model** runs on the same machine; its calls do not leave it.
- The portal listens on **this machine only** by default. Opening it to a network is refused unless HTTPS is on and
  sign-in is on, and the host names allowed are listed.
- The crawler **reads** an application and does not change it unless a configuration explicitly allows writes.

## How secrets are kept out

- Passwords and tokens for the application under test are kept only in files that source control ignores, or in
  environment variables. A configuration names a secret (`${secret:NAME}`); it never holds the value.
- Wherever the crawler, a test run or a capture writes a page, a state, a report, a log or a learning record, the
  secret values it knows are replaced by their name first. A value is found as typed, URL-encoded and HTML-escaped,
  in any letter case. The step-checking activity also hides the values of steps and data columns that are about a
  password or PIN before it sends text to Claude.
- Platform backups leave secrets files out unless the administrator asks for them, and say so.

- A build's run report (the error, the trace, the cause of a failure) and the error line of a log pass through the
  same secret-value redaction before they are written; the saved page snapshot of an error has its hidden and
  password fields blanked.

**The limits of this protection:**

- Only values the product knows as secrets are hidden. A password typed into a step's wording or a data column
  that is not marked as a secret is text like any other. Keep real secrets out of step wording and use test
  accounts.
- A saved page snapshot hides the secrets the product knows; other data shown on the page (tokens in the page
  text, customer details) stays in it. Values shorter than four characters are hidden only when they are a whole
  field value.

Treat build reports, run reports and page snapshots as sensitive.

## Sign-in and roles

- Sign-in is **off until the first administrator is created**; until then the portal is open to anyone on the
  machine. Create the administrator before sharing the machine or opening it to a network.
- Passwords are stored only as salted hashes, are never logged, and a new or reset user chooses their own password at
  first sign-in. Ten wrong passwords lock a name for five minutes.
- A sign-in lasts 12 hours and ends after 120 minutes without activity (both can be changed). The session is an
  HttpOnly cookie; only its hash is stored.
- Optional: two-step sign-in with an authenticator app (can be required for everyone or for chosen roles), company
  sign-in, and password reset by a one-time link to the person's email.
- A **platform administrator** may do everything. Everyone else has one role per project (Project admin, Test
  engineer, Executor or Viewer, or a custom role an administrator defines) and can do only what that role allows
  in that project.
- Every change and every start of a job is **audited** with the signed-in name; the audit trail is chained so that
  tampering can be detected.

## Backups

An administrator can make a full backup of the database, settings and the content people made, download it, upload it
to another machine, schedule it daily, and have it copied to a second folder (for example a share). Everything a crawl,
build or run can make again is left out, and the Backups screen lists what is and is not included. Every backup holds
the password hashes and signed-in sessions, so keep backups where only administrators can read them.
