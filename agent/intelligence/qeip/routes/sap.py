"""
Routes: SAP Automation - the object spy and SAP recordings.

Moved out of api.py (ARC-09), unchanged: api.register_routes calls each register_<section>(k) in the order
the routes were registered before. k: routes.common.RouteKit.
"""

import json
import re

from qeip import sap_spy
from qeip.sap_spy import SapUnavailable
from qeip.web import ApiError, Response
from qeip.routes.common import _errors, _int_arg


def _windows_only(add):
    """add, but each handler refuses with a plain message off Windows (DEP-05): the SAP GUI is a Windows program."""
    def guarded(method, path, fn):
        def handler(req, **params):
            if not sap_spy.supported():
                raise ApiError(503, sap_spy.NOT_WINDOWS)
            return fn(req, **params)
        return add(method, path, handler)
    return guarded


def register_spy(k):
    """SAP spy."""
    add, p = _windows_only(k.add), k.p

    # SAP Automation, the object spy (4.3.10): SAP GUI on this machine, through its scripting
    def sap_call(fn, *args):
        try:
            return fn(*args)
        except SapUnavailable as exc:
            raise ApiError(503, str(exc))

    def sap_tree(req):
        return p.sap_spy.tree(req.arg("id"))

    def sap_element(req):
        return sap_call(p.sap_spy.element, req.arg("id") or "")

    def sap_find(req):
        return sap_call(p.sap_spy.find, req.arg("q"), req.arg("scope"))

    def sap_export(req):
        data = sap_call(p.sap_spy.export, req.arg("id"))
        name = re.sub(r'[\\/:*?"<>|]+', " ", data["title"]).strip()[:60] or "sap-window"
        return Response(json.dumps(data["tree"], indent=2, ensure_ascii=False, default=str),
                        headers={"Content-Disposition": f'attachment; filename="{name}.json"'})

    def sap_highlight(req):
        return sap_call(p.sap_spy.highlight, req.json().get("id"))

    def sap_spy_get(req):
        return p.sap_spy.spy_state(_int_arg(req, "since", 0, 0, 10 ** 9), _int_arg(req, "rsince", 0, 0, 10 ** 9))

    def sap_spy_set(req):
        body = req.json()
        return p.sap_spy.spy(bool(body.get("on")), bool(body.get("paused")), body.get("mode") or "spy")

    def sap_validate(req):
        return p.sap_spy.validate(req.json().get("kind"))

    add("POST", "/api/sap-spy/validate", sap_validate)

    k.share(sap_element=sap_element, sap_export=sap_export, sap_find=sap_find, sap_highlight=sap_highlight, sap_spy_get=sap_spy_get, sap_spy_set=sap_spy_set, sap_tree=sap_tree)


def register_recordings(k):
    """SAP recordings: saved scripts, built into framework tests."""
    add, p = _windows_only(k.add), k.p
    sap_element = k.later("sap_element")
    sap_export = k.later("sap_export")
    sap_find = k.later("sap_find")
    sap_highlight = k.later("sap_highlight")
    sap_spy_get = k.later("sap_spy_get")
    sap_spy_set = k.later("sap_spy_set")
    sap_tree = k.later("sap_tree")
    storage_clean = k.later("storage_clean")
    storage_get = k.later("storage_get")

    # ---------------- SAP recordings: saved scripts, built into framework tests ----------------

    def sap_recordings_list(req):
        return {"recordings": p.sap_recordings.list()}

    def sap_recording_save(req):
        body = req.json() or {}
        try:
            rec = p.sap_recordings.save(body.get("name"), body.get("steps"))
        except ValueError as exc:
            raise _errors(exc)
        p.store.audit("sap_recording_saved", rec["slug"], after={"name": rec["name"], "steps": len(rec["steps"])})
        return rec

    def sap_recording_get(req, slug):
        try:
            return p.sap_recordings.get(slug)
        except KeyError:
            raise ApiError(404, f"no recording {slug}")

    def sap_recording_delete(req, slug):
        try:
            p.sap_recordings.delete(slug)
        except KeyError:
            raise ApiError(404, f"no recording {slug}")
        p.store.audit("sap_recording_deleted", slug)
        return {"ok": True}

    def sap_recording_build(req, slug):
        """Preview the test a recording becomes ({suite, data, files, mapped, problems}); write=true writes it into
        the framework (force=true over existing files) and dry-runs it."""
        body = req.json() or {}
        try:
            out = p.sap_recordings.build(slug, framework=body.get("framework"), write=bool(body.get("write")),
                                         force=bool(body.get("force")), test_name=body.get("test_name"),
                                         folder=body.get("folder"), values=body.get("values"))
        except KeyError as exc:
            raise ApiError(404, f"not found: {exc}")
        except ValueError as exc:
            raise _errors(exc)
        if out.get("written"):
            p.store.audit("sap_test_written", slug, after={"files": out["written"]})
            p.store.event("sap_test_written", f"test written from SAP recording {slug}: {', '.join(out['written'])}",
                          ref={"files": out["written"], "dry_run_ok": (out.get("dry_run") or {}).get("ok")})
        return out

    def sap_draft_put(req):
        try:
            return p.sap_recordings.save_draft((req.json() or {}).get("steps"))
        except ValueError as exc:
            raise _errors(exc)

    add("GET", "/api/sap-spy/draft", lambda req: p.sap_recordings.draft())
    add("PUT", "/api/sap-spy/draft", sap_draft_put)
    add("GET", "/api/sap-spy/recordings", sap_recordings_list)
    add("POST", "/api/sap-spy/recordings", sap_recording_save)
    add("GET", "/api/sap-spy/recordings/{slug}", sap_recording_get)
    add("POST", "/api/sap-spy/recordings/{slug}/delete", sap_recording_delete)
    add("POST", "/api/sap-spy/recordings/{slug}/build", sap_recording_build)
    add("GET", "/api/sap-spy/events", lambda req: p.sap_spy.events())
    add("GET", "/api/sap-spy/tree", sap_tree)
    add("GET", "/api/sap-spy/element", sap_element)
    add("GET", "/api/sap-spy/find", sap_find)
    add("GET", "/api/sap-spy/export", sap_export)
    add("POST", "/api/sap-spy/highlight", sap_highlight)
    add("GET", "/api/sap-spy/spy", sap_spy_get)
    add("POST", "/api/sap-spy/spy", sap_spy_set)
    k.add("GET", "/api/storage", storage_get)     # not SAP: stays open on every host
    k.add("POST", "/api/storage/clean", storage_clean)
