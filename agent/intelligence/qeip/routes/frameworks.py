"""
Routes: frameworks (4.7.7) and framework suite runs (4.5.8).

Moved out of api.py (ARC-09), unchanged: api.register_routes calls each register_<section>(k) in the order
the routes were registered before. k: routes.common.RouteKit.
"""

import json
from pathlib import Path

from qeip.frameworks import family_guide
from qeip.ingest import job_results_folder
from qeip.log_files import require_logs, require_logs_in
from qeip.pipeline_files import RESULT_TYPES, evidence_documents
from qeip.result_links import through_link
from qeip.environments import ApprovalNeeded
from qeip.web import ApiError, Response
from qeip.routes.common import _errors, _job_or_404, _platform_admin


IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".gif", ".webp"}


def register(k):
    """frameworks (4.7.7) and framework suite runs (4.5.8)."""
    p = k.p
    job = k.later("job")
    own_job = k.later("own_job")

    # ---------------- frameworks (4.7.7) and framework suite runs (4.5.8) ----------------

    def frameworks(req):
        """The project's frameworks; ?all=1 (a platform administrator): every one, with the projects using it."""
        everything = req.arg("all") == "1" and _platform_admin(req)
        rows = p.frameworks.list(refresh=req.arg("refresh") == "1", everything=everything)
        if everything:
            used = p.projects.list(archived=True)
            for r in rows:
                r["projects"] = [x["name"] for x in used if x["frameworks"] is None or r["name"] in x["frameworks"]]
                r["in_use"] = p.frameworks.in_use(r["name"])        # why Hide and Remove are refused
        return {"workspace": str(p.frameworks.workspace()), "frameworks": rows, "families": family_guide()}

    def framework_add(req):
        body = req.json()
        try:
            if body.get("git_url"):       # a framework kept in git: the server reads a copy pulled from it (R2)
                p.frameworks.add_git(body.get("git_url"), body.get("branch") or None, body.get("name") or None,
                                     body.get("subdir") or "")
            else:
                p.frameworks.add(body.get("root"), body.get("name") or None)
        except ValueError as exc:
            raise _errors(exc)
        return frameworks(req)

    def framework_remove(req, name):
        try:
            p.frameworks.remove(name)
        except KeyError:
            raise ApiError(404, f"no framework {name}")
        except ValueError as exc:
            raise _errors(exc)
        return frameworks(req)

    def framework_setup(req, name):
        """What a server-started run does to the fresh copy of a git framework first: none, standard, or its own script."""
        body = req.json()
        try:
            p.frameworks.set_setup(name, body.get("mode"), body.get("script") or "")
        except KeyError:
            raise ApiError(404, f"no framework {name}")
        except ValueError as exc:
            raise _errors(exc)
        return frameworks(req)

    def framework_activate(req, name):
        try:
            p.frameworks.activate(name)
        except KeyError:
            raise ApiError(404, f"no framework {name}")
        except ValueError as exc:
            raise _errors(exc)
        return frameworks(req)

    def framework_suites(req, name):
        try:
            return p.frameworks.suites(name)
        except KeyError:
            raise ApiError(404, f"no framework {name}")

    def suite_run(req):
        try:
            return {"jobs": [p.submit_suite_run(req.json())]}
        except ApprovalNeeded as exc:            # its environment needs approval (GAP-22): the request waits
            return Response(json.dumps({"jobs": [], "approval": exc.approval, "message": exc.args[0]["approval"]}),
                            status=202)
        except ValueError as exc:
            raise _errors(exc)

    def suite_file(req, job_id, path):
        """A file of a framework run's results (log.html, report.html, screenshots), sandboxed. A pipeline run job
        (kind run) has kept a copy of each test's results (ingest.keep_job_result): there the path is
        <test>/results/<file> and only images are served (the screenshots of its failure triage)."""
        require_logs(req.user, path)
        job = own_job(req, _job_or_404(p, job_id))
        if job["kind"] == "run":
            test, _sep, path = path.partition("/")
            folder = job_results_folder(p.paths.data, job_id, test)
            if folder is None or not path.startswith("results/") or Path(path).suffix.lower() not in IMAGE_SUFFIXES:
                raise ApiError(404, "not a result image of this run")
            base = folder.resolve()
        elif job["kind"] == "suite":
            base = p.paths.resolve((job.get("params") or {}).get("results") or "").resolve()
        else:
            raise ApiError(404, "not a suite run")
        require_logs_in(req.user, base, path)
        target = (base / path).resolve()
        if base not in target.parents or through_link(base, base / path):
            raise ApiError(403, "outside the run's results")
        # its pages open sandboxed; from a session, through the folder's results link (NEW-188)
        return p.result_links.respond(req, base, path, "/api/suite-runs/{job_id}/files/{path:path}", RESULT_TYPES)

    def suite_documents(req, job_id):
        """The evidence documents (Word, PDF, HTML) in a framework run's result folder."""
        job = own_job(req, _job_or_404(p, job_id))
        if job["kind"] != "suite":
            raise ApiError(404, "not a suite run")
        results = (job.get("params") or {}).get("results")
        return {"documents": evidence_documents(p.paths.resolve(results)) if results else [],
                "files_url": f"/api/suite-runs/{job_id}/files/"}

    k.share(suite_documents=suite_documents, framework_activate=framework_activate, framework_add=framework_add, framework_remove=framework_remove, framework_setup=framework_setup, framework_suites=framework_suites, frameworks=frameworks, suite_file=suite_file, suite_run=suite_run)
