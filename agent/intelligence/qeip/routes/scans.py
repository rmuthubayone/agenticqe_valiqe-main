"""
Routes: page scans (4.3.8), the scan browser and the recorder (4.3.7).

Moved out of api.py (ARC-09), unchanged: api.register_routes calls each register_<section>(k) in the order
the routes were registered before. k: routes.common.RouteKit.
"""

from qeip.web import ApiError, image_response
from qeip.routes.common import _Body, _errors, _job_or_404


def register(k):
    """page scans (4.3.8) and recorder (4.3.7)."""
    add, p = k.add, k.p
    job = k.later("job")
    result = k.later("result")
    start = k.later("start")

    # ---------------- page scans (4.3.8) and recorder (4.3.7) ----------------

    def scans_list(req):
        return p.page_scans.list(req.arg("app"), req.arg("status"), job=req.arg("job") or None,
                                 light=req.arg("light") == "1")

    def scans_clear_failed(req):
        app = req.json().get("app")
        if not isinstance(app, str) or app not in p.apps.names():
            raise ApiError(400, "validation failed", {"app": "choose an application"})
        n = p.page_scans.clear_failed(app)
        p.store.audit("page_scans_cleared", app, after={"failed_removed": n})
        return {"removed": n}

    def scans_move_saved(req):
        body = req.json()
        app = body.get("app")
        if not isinstance(app, str) or app not in p.apps.names():
            raise ApiError(400, "validation failed", {"app": "choose an application"})
        old = body.get("old_folder")
        if old is not None and (not isinstance(old, str) or not p.paths.resolve(old).is_dir()):
            raise ApiError(400, "validation failed", {"old_folder": "a folder of the old crawl output"})
        try:
            out = p.page_scans.move_saved(app, body.get("source"), p.paths.resolve(old) if old else None,
                                          dry=bool(body.get("dry")))
        except KeyError as exc:
            raise ApiError(404, f"not found: {exc.args[0]}")
        except ValueError as exc:
            raise _errors(exc)
        except RuntimeError as exc:
            raise ApiError(409, str(exc))
        if not out["dry"]:
            p.store.audit("page_scans_moved", app, after={"source": out["source"], "moved": len(out["moved"])})
        return out

    def scan_item(req, item_id):
        try:
            return p.page_scans.get(item_id)
        except KeyError:
            raise ApiError(404, f"no page scan {item_id}")

    def scan_save(req, item_id):
        try:
            body = req.json()
            item = p.page_scans.save(item_id, body.get("source"), body.get("mode") or "replace", body.get("state"))
        except KeyError:
            raise ApiError(404, f"no page scan {item_id}")
        except RuntimeError as exc:
            raise ApiError(409, str(exc))
        except ValueError as exc:
            raise _errors(exc)
        p.store.audit("page_scan_saved", item_id, after=item.get("saved"))
        return item

    def scan_move(req, item_id):
        to = req.json().get("app")
        try:
            item = p.page_scans.move(item_id, to)
        except KeyError:
            raise ApiError(404, f"no page scan {item_id}")
        except ValueError as exc:
            raise _errors(exc)
        p.store.audit("page_scan_moved", item_id, before={"app": item.get("moved_from")}, after={"app": to})
        return item

    def scan_discard(req, item_id):
        try:
            item = p.page_scans.discard(item_id)
        except KeyError:
            raise ApiError(404, f"no page scan {item_id}")
        except ValueError as exc:
            raise _errors(exc)
        p.store.audit("page_scan_discarded", item_id)
        return item

    def scan_recrawl(req, item_id):
        body = dict(req.json(), item=item_id)
        if not p.page_scans.exists(item_id):
            raise ApiError(404, f"no page scan {item_id}")
        return start("recrawl")(_Body(req, body))

    def scan_image(req):
        try:
            data, ctype = p.page_scans.image(req.arg("path") or "")
        except PermissionError as exc:
            raise ApiError(403, str(exc))
        except FileNotFoundError:
            raise ApiError(404, "image not found")
        return image_response(req, data, ctype)

    def page_history(req, app, folder):
        try:
            return p.page_scans.history(app, folder, req.arg("source"))
        except KeyError as exc:
            raise ApiError(404, f"not found: {exc.args[0]}")

    def record_stop(req, job_id):
        job = _job_or_404(p, job_id)
        try:
            p.recordings.stop(job)
        except ValueError as exc:
            raise _errors(exc)
        p.store.audit("recording_stopped", job_id)
        return {"stopping": True}

    def recordings(req):
        app = req.arg("app")
        if not app:
            raise ApiError(400, "app is required")
        try:
            return p.recordings.list(app, req.arg("env") or "default")
        except KeyError:
            raise ApiError(404, f"no application {app}")
        except ValueError as exc:
            raise _errors(exc)

    add("GET", "/api/scans/image", scan_image)
    add("GET", "/api/scans", scans_list)
    add("POST", "/api/scans", start("scan"))
    add("POST", "/api/scans/clear-failed", scans_clear_failed)
    add("POST", "/api/scans/move-saved", scans_move_saved)
    add("GET", "/api/scans/{item_id}", scan_item)
    add("POST", "/api/scans/{item_id}/save", scan_save)
    add("POST", "/api/scans/{item_id}/discard", scan_discard)
    add("POST", "/api/scans/{item_id}/move", scan_move)
    add("POST", "/api/scans/{item_id}/recrawl", scan_recrawl)
    add("POST", "/api/recrawl", start("recrawl"))
    add("GET", "/api/appmap/{app}/page/{folder}/history", page_history)

    def page_states_delete(req, app, folder):
        body = req.json()
        try:
            result = p.page_scans.remove_states(app, folder, body.get("states"), body.get("source"))
        except KeyError as exc:
            raise ApiError(404, f"not found: {exc.args[0]}")
        except RuntimeError as exc:
            raise ApiError(409, str(exc))
        except ValueError as exc:
            raise _errors(exc)
        p.store.audit("page_states_removed", f"{app}/{folder}", after={"removed": result["removed"],
                                                                      "renumbered": result["renumbered"]})
        return result

    add("POST", "/api/appmap/{app}/page/{folder}/states/delete", page_states_delete)

    def page_delete(req, app, folder):
        try:
            result = p.page_scans.remove_page(app, folder, req.json().get("source"))
        except KeyError as exc:
            raise ApiError(404, f"not found: {exc.args[0]}")
        except RuntimeError as exc:
            raise ApiError(409, str(exc))
        p.store.audit("page_removed", f"{app}/{folder}", before={"url": result.get("url"), "states": result.get("states")})
        return result

    add("POST", "/api/appmap/{app}/page/{folder}/delete", page_delete)
    def scan_browser(req):
        return p.page_scans.tabs()

    def scan_browser_open(req):
        body = req.json()
        app = body.get("app")
        if not isinstance(app, str) or app not in p.apps.names():
            raise ApiError(400, "choose an application")
        try:
            # An empty tab: the person goes wherever the page to scan is.
            state = p.page_scans.open_browser(app)
        except RuntimeError as exc:
            raise ApiError(400, str(exc))
        p.store.audit("scan_browser_open", app, after={"port": state["port"]})
        return state

    add("GET", "/api/scan-browser", scan_browser)
    add("POST", "/api/scan-browser/open", scan_browser_open)
    add("GET", "/api/rebuilds", lambda req: p.page_scans.pending_rebuilds(req.arg("app")))
    add("POST", "/api/record", start("record"))
    add("POST", "/api/record/{job_id}/stop", record_stop)
    def recording_detail(req, file):
        app = req.arg("app")
        if not app:
            raise ApiError(400, "app is required")
        try:
            return p.recordings.detail(app, req.arg("env") or "default", file)
        except KeyError:
            raise ApiError(404, f"no recording {file} of {app}")
        except ValueError as exc:
            raise _errors(exc)

    def recording_try(req):
        body = req.json()
        app, journey = body.get("app"), body.get("journey")
        if not isinstance(app, str) or app not in p.apps.names():
            raise ApiError(400, "validation failed", {"app": "choose an application"})
        if not isinstance(journey, str) or not journey:
            raise ApiError(400, "validation failed", {"journey": "name the journey"})
        try:
            return {"jobs": [p.submit_journey_try(app, body.get("env") or "default", journey)]}
        except ValueError as exc:
            raise _errors(exc)

    def recording_test_case(req, file):
        app = req.arg("app")
        if not app:
            raise ApiError(400, "app is required")
        try:
            draft = p.recordings.test_case_draft(app, req.arg("env") or "default", file)
        except KeyError:
            raise ApiError(404, f"no recording {file} of {app}")
        except ValueError as exc:
            raise _errors(exc)
        draft["taken"] = draft["name"] in {t["name"] for t in p.commands.test_cases()}
        return draft

    def recording_move(req, file):
        body = req.json()
        app, to = body.get("app"), body.get("to")
        if not app or not to:
            raise ApiError(400, "validation failed", {"to": "app and to are required"})
        try:
            result = p.recordings.move(app, body.get("env") or "default", file, to)
        except KeyError:
            raise ApiError(404, f"no recording {file} of {app}")
        except ValueError as exc:
            raise _errors(exc)
        p.store.audit("recording_moved", file, before={"app": app}, after=result)
        return result

    def recorder_profile_delete(req):
        app = req.json().get("app")
        if not isinstance(app, str) or app not in p.apps.names():
            raise ApiError(400, "choose an application")
        try:
            p.recordings.delete_profile(app)
        except KeyError:
            raise ApiError(404, f"{app} has no saved sign-in to delete")
        except ValueError as exc:
            raise _errors(exc)
        p.store.audit("recorder_profile_deleted", app)
        return {"deleted": True}

    add("POST", "/api/recordings/profile/delete", recorder_profile_delete)
    add("GET", "/api/recordings", recordings)
    add("POST", "/api/recordings/try", recording_try)
    add("POST", "/api/recordings/{file}/move", recording_move)
    add("GET", "/api/recordings/{file}/test-case", recording_test_case)
    add("GET", "/api/recordings/{file}", recording_detail)
