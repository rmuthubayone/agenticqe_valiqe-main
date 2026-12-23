"""
Routes: test cases - the editor and upload, test data, supervisor fixes and concrete steps.

Moved out of api.py (ARC-09), unchanged: api.register_routes calls each register_<section>(k) in the order
the routes were registered before. k: routes.common.RouteKit.
"""

from qeip import supervision
from qeip.testdata import StaleEdit
from qeip.web import ApiError, Response
from qeip.routes.common import _errors


def register_editor(k):
    """test case editor and upload (4.4.6)."""
    add, p = k.add, k.p

    # ---------------- test case editor and upload (4.4.6) ----------------

    def tc_get(req, test):
        try:
            return p.test_cases.get(test)
        except KeyError:
            raise ApiError(404, f"no test {test}")

    def tc_check(req):
        try:
            return p.test_cases.check(req.json())
        except ValueError as exc:
            raise _errors(exc)

    def tc_put(req, test):
        body = req.json()
        try:
            before, after = p.test_cases.save(test, body, body.get("base_modified"))
        except KeyError:
            raise ApiError(404, f"no test {test}")
        except FileExistsError as exc:
            raise ApiError(409, str(exc))
        except ValueError as exc:
            raise _errors(exc)
        p.store.audit("test_case_saved", test, before=before, after=after)
        return p.test_cases.get(test)

    def tc_create(req):
        body = req.json()
        name = body.get("name")
        app = body.get("app") or None
        if app is not None and app not in p.apps.names():
            raise ApiError(400, f"no application {app}")
        try:
            after = p.test_cases.create(name, body)
        except ValueError as exc:
            raise _errors(exc)
        if app:
            p.app_data.assign(name, app)
        p.store.audit("test_case_created", name, after=after)
        return p.test_cases.get(name)

    def tc_version(req, test, version):
        try:
            return p.test_cases.version(test, version)
        except KeyError:
            raise ApiError(404, f"no version {version} of {test}")

    def tc_restore(req, test, version):
        try:
            before, after = p.test_cases.restore(test, version)
        except KeyError:
            raise ApiError(404, f"no version {version} of {test}")
        except ValueError as exc:
            raise _errors(exc)
        p.store.audit("test_case_restored", test, before=before, after=dict(after, version=version))
        return p.test_cases.get(test)

    def tc_upload(req):
        body = req.json()
        try:
            return p.test_cases.parse_upload(body.get("filename"), body.get("content"),
                                             body.get("mapping"), bool(body.get("remember")))
        except ValueError as exc:
            raise _errors(exc)

    def tc_template(req):
        kind = "csv" if req.arg("format") == "csv" else "xlsx"
        data, ctype = p.test_cases.template(kind)
        return Response(data, content_type=ctype,
                        headers={"Content-Disposition": f'attachment; filename="test_case_template.{kind}"'})

    def tc_delete(req, test):
        try:
            info = p.test_cases.delete(test, app=p.app_data.app_of(test))
        except KeyError:
            raise ApiError(404, f"no test case {test}")
        p.store.audit("test_case_deleted", test, after=info)
        return info

    def bin_visible():
        """The bin entries of the request's project (SEC-44): those deleted in it, and older ones of its
        applications (in its own workspace: every one)."""
        own = p.paths.own_workspace() is not None
        return lambda entry: p.projects.owns_record(entry.get("project"), entry.get("app"), own_folder=own)

    def tc_deleted(req):
        return p.test_cases.deleted(req.arg("app") or None, p.app_data.owners(), visible=bin_visible())

    def tc_deleted_restore(req, deleted_id):
        try:
            info = p.test_cases.restore_deleted(deleted_id, p.app_data.owners(), visible=bin_visible())
        except KeyError:
            raise ApiError(404, f"no deleted test case {deleted_id}")
        except ValueError as exc:
            raise _errors(exc)
        if info.get("app") in p.apps.names():
            p.app_data.assign(info["name"], info["app"])
        p.store.audit("test_case_undeleted", info["name"], after=info)
        return p.test_cases.get(info["name"])

    def tc_app(req, test):
        """Records the application a test case belongs to ({"app": name})."""
        app = req.json().get("app")
        if test not in {t["name"] for t in p.commands.test_cases()}:
            raise ApiError(404, f"no test case {test}")
        before = p.app_data.app_of(test)
        try:
            p.app_data.assign(test, app)
        except ValueError as exc:
            raise _errors(exc)
        p.store.audit("test_case_app", test, before={"app": before}, after={"app": app})
        return {"test": test, "app": app}

    def tc_list(req):
        """The application's test cases with their last build and run, and what each one needs."""
        rows = p.files.tests_overview(p.app_data.owned(req.arg("app")))
        by_app = {t: a for a, names in p.app_data.tests_by_app().items() for t in names}
        tests = p.test_cases.overview(rows)
        for t in tests:
            t["kind"], t["app"] = "ui", by_app.get(t["name"]) or ""
        try:                    # NEW-75: the application's API test cases, with the others
            api_cases = p.api_case_jobs.cases(req.arg("app") or None)
        except KeyError:
            api_cases = []
        # NEW-151: built in the project's chosen framework; none chosen: the screen says so, not "not built"
        return {"tests": tests, "api_cases": api_cases, "errors": p.commands.test_case_errors(), **p.built.chosen()}

    def tc_copy(req, test):
        new = req.json().get("name")
        app = p.app_data.app_of(test)
        try:
            after = p.test_cases.copy(test, new)
        except KeyError:
            raise ApiError(404, f"no test case {test}")
        except ValueError as exc:
            raise _errors(exc)
        if app:
            p.app_data.assign(new, app)
        p.store.audit("test_case_created", new, after=dict(after, copied_from=test))
        return p.test_cases.get(new)

    def tc_rename(req, test):
        new = req.json().get("name")
        try:
            info = p.test_cases.rename(test, new)
        except KeyError:
            raise ApiError(404, f"no test case {test}")
        except ValueError as exc:
            raise _errors(exc)
        p.app_data.rename_owner(test, new)
        p.store.audit("test_case_renamed", test, before={"name": test}, after=info)
        return info

    def tc_export(req):
        """?test=a&test=b (none: every test of ?app=) as an upload file."""
        kind = "csv" if req.arg("format") == "csv" else "xlsx"
        names = set(req.query.get("test") or [])
        owned = p.app_data.owned(req.arg("app"))
        if owned is not None:
            names = (names & owned) if names else set(owned)
            if not names:
                raise ApiError(400, f"no test case of {req.arg('app')} to export")
        try:
            data, ctype = p.test_cases.export(kind, names or None)
        except ValueError as exc:
            raise _errors(exc)
        return Response(data, content_type=ctype,
                        headers={"Content-Disposition": f'attachment; filename="test_cases.{kind}"'})

    def api_documents(req, app):
        try:
            return p.api_case_jobs.documents(app)
        except KeyError:
            raise ApiError(404, f"no application {app}")

    def api_generate(req, app):
        body = req.json()
        try:
            job_id = p.api_case_jobs.start(app, body.get("documents"), body.get("env"), bool(body.get("replace")))
        except KeyError:
            raise ApiError(404, f"no application {app}")
        except ValueError as exc:
            raise _errors(exc)
        return {"job_id": job_id}

    def api_build_info(req, app):
        try:
            return p.api_case_jobs.build_info(app)
        except KeyError:
            raise ApiError(404, f"no application {app}")

    def api_build(req, app):
        body = req.json()
        try:
            job_id = p.api_case_jobs.start_build(app, body.get("env"), bool(body.get("discard_edits")))
        except KeyError:
            raise ApiError(404, f"no application {app}")
        except ValueError as exc:
            raise _errors(exc)
        return {"job_id": job_id}

    add("GET", "/api/api-tests/{app}", api_build_info)
    add("POST", "/api/api-tests/{app}/build", api_build)
    add("GET", "/api/api-cases/{app}/documents", api_documents)
    add("POST", "/api/api-cases/{app}/generate", api_generate)
    add("POST", "/api/testcases/{test}/delete", tc_delete)
    add("POST", "/api/testcases/{test}/app", tc_app)
    add("GET", "/api/unassigned-testcases", lambda req: sorted(p.app_data.tests_by_app().get("", [])))
    add("GET", "/api/deleted-testcases", tc_deleted)
    add("POST", "/api/deleted-testcases/{deleted_id}/restore", tc_deleted_restore)
    add("GET", "/api/testcases", tc_list)
    add("GET", "/api/testcases/template", tc_template)
    add("GET", "/api/testcases/export", tc_export)
    add("GET", "/api/testcases/words", lambda req: p.step_words.words(req.arg("app") or None, req.arg("source")))
    add("POST", "/api/testcases/{test}/copy", tc_copy)
    add("POST", "/api/testcases/{test}/rename", tc_rename)
    add("POST", "/api/testcases/check", tc_check)
    add("POST", "/api/testcases/upload", tc_upload)
    add("POST", "/api/testcases", tc_create)
    add("GET", "/api/testcases/{test}", tc_get)
    add("PUT", "/api/testcases/{test}", tc_put)
    add("GET", "/api/testcases/{test}/versions/{version}", tc_version)
    add("POST", "/api/testcases/{test}/versions/{version}/restore", tc_restore)


def register_test_data(k):
    """test data editor (4.4.7)."""
    add, p = k.add, k.p

    # ---------------- test data editor (4.4.7) ----------------

    def td_get(req, test):
        try:
            return p.test_data.get(test)
        except KeyError:
            raise ApiError(404, f"no test {test}")

    def td_put(req, test):
        body = req.json()
        try:
            if "rows" in body:             # a data sheet: its rows, in their new order
                before, after = p.test_data.save_rows(test, body.get("rows"), body.get("version"))
            else:                          # a variable file
                before, after = p.test_data.save(test, body.get("changes"))
        except KeyError:
            raise ApiError(404, f"no test {test}")
        except StaleEdit as exc:
            raise ApiError(409, str(exc))
        except ValueError as exc:
            raise _errors(exc)
        p.store.audit("test_data_saved", test, before=before, after=after)
        return p.test_data.get(test)

    def td_sync(req, test):
        to = req.json().get("to")
        try:
            res = p.test_data.sync(test, to)
        except KeyError:
            raise ApiError(404, f"no test {test}")
        except ValueError as exc:
            raise _errors(exc)
        p.store.audit("test_data_synced", test, after=res)
        return p.test_data.get(test)

    def common_put(req):
        body = req.json()
        try:
            if "delete_column" in body:        # NEW-161: a column out of every row of both copies
                before, after = p.test_data.delete_common_column(body.get("delete_column"), body.get("version"))
                action = "test_data_column_deleted"
            else:
                before, after = p.test_data.save_common(body.get("rows"), body.get("version"))
                action = "test_data_saved"
        except StaleEdit as exc:
            raise ApiError(409, str(exc))
        except ValueError as exc:
            raise _errors(exc)
        p.store.audit(action, "Common Test Data", before=before, after=after)
        return p.test_data.get_common()

    def common_readers(req):
        """NEW-161: the tests and scenario steps that read a column of the common data (asked before deleting it)."""
        column = req.arg("column") or ""
        if not column.strip():
            raise ApiError(400, "name the column", {"column": "required"})
        return {"column": column, **p.e2e.column_readers(column)}

    def common_sync(req):
        try:
            res = p.test_data.sync_common(req.json().get("to"))
        except ValueError as exc:
            raise _errors(exc)
        p.store.audit("test_data_synced", "Common Test Data", after=res)
        return p.test_data.get_common()

    def duplicates(req):
        """The duplicate pairs, each test's build and latest run (keep one with its context)."""
        app = req.arg("app") or None
        owned = p.app_data.owned(app)
        out = p.duplicates.find(owned)
        overview = {t["name"]: t for t in p.files.tests_overview(owned)}
        runs = p.build_review.last_runs(set(overview), app)
        out["status"] = {n: {"built_at": t.get("built_at"), "published": t.get("published"), "last_run": runs.get(n)}
                         for n, t in overview.items()}
        return out

    def duplicate_pair(req):
        try:
            return p.duplicates.pair(req.arg("a") or "", req.arg("b") or "", p.app_data.owned(req.arg("app") or None))
        except KeyError as exc:
            raise ApiError(404, f"no test {exc.args[0]}")

    add("GET", "/api/duplicates", duplicates)
    add("GET", "/api/duplicates/pair", duplicate_pair)

    k.share(common_put=common_put, common_sync=common_sync, common_readers=common_readers, td_get=td_get, td_put=td_put, td_sync=td_sync)


def register_supervisor(k):
    """supervisor fixes (agent/src/supervisor.py)."""
    add, p = k.add, k.p

    # ---------------- supervisor fixes (agent/src/supervisor.py) ----------------

    def sup_undo(req):
        body = req.json()
        try:
            undone = supervision.undo(p.paths, body.get("test"), body.get("step"), body.get("stage"))
        except KeyError as exc:
            raise ApiError(404, f"no such test: {exc.args[0]}")
        except ValueError as exc:
            raise _errors(exc)
        if not undone:
            raise ApiError(404, "no applied fix of that step")
        p.store.audit("supervisor_fix_undone", f"{body.get('test')} step {body.get('step')}", before=undone)
        return {"undone": undone}

    def sup_undone(req):
        try:
            return {"undone": supervision.undone(p.paths, req.arg("test"))}
        except KeyError as exc:
            raise ApiError(404, f"no such test: {exc.args[0]}")
        except ValueError as exc:
            raise _errors(exc)

    add("POST", "/api/supervisor/undo", sup_undo)
    add("GET", "/api/supervisor/undone", sup_undone)


def register_concrete(k):
    """concrete steps of an abstract test case (agent/src/concrete_steps.py)."""
    add, p = k.add, k.p

    # ---------------- concrete steps of an abstract test case (agent/src/concrete_steps.py) ----------------

    def cc_get(req, test):
        try:
            return p.concrete.get(test)
        except KeyError:
            raise ApiError(404, f"no test {test}")

    def cc_start(req, test):
        try:
            job_id = p.concrete.start(test, app=p.app_data.app_of(test))
        except KeyError:
            raise ApiError(404, f"no test {test}")
        except ValueError as exc:
            raise _errors(exc)
        return {"job_id": job_id}

    def cc_decide(req, test):
        body = req.json()
        try:
            record = p.concrete.decide(test, body.get("index"), body.get("decision"), body.get("steps"))
        except KeyError:
            raise ApiError(404, f"no test {test}")
        except ValueError as exc:
            raise _errors(exc)
        p.store.audit("concrete_step_decided", f"{test} step {record['index']}",
                      after={"decision": record["decision"], "steps": record["final"]})
        return record

    def cc_save(req, test):
        body = req.json()
        try:
            case = p.concrete.save(test, body.get("name"))
        except KeyError:
            raise ApiError(404, f"no test {test}")
        except ValueError as exc:
            raise _errors(exc)
        if p.app_data.app_of(test):
            p.app_data.assign(body.get("name"), p.app_data.app_of(test))
        p.store.audit("test_case_created", body.get("name"), after=case)
        return p.test_cases.get(body.get("name"))

    add("GET", "/api/testcases/{test}/concrete", cc_get)
    add("POST", "/api/testcases/{test}/concrete", cc_start)
    add("POST", "/api/testcases/{test}/concrete/decide", cc_decide)
    add("POST", "/api/testcases/{test}/concrete/save", cc_save)
