"""CI evidence for the reviewed bootstrap and local installation commands."""
import json
import re
import sys
import urllib.error
import urllib.request


class ProjectError(ValueError):
    pass


def canonical_json(endpoint):
    """Read bounded public metadata from the one canonical repository."""
    url = 'https://api.github.com/repos/codefusion-repo/project-os-v3/' + endpoint
    request = urllib.request.Request(url, headers={'Accept': 'application/vnd.github+json',
                                                   'User-Agent': 'project-os-v3'})

    class NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, req, fp, code, msg, headers, newurl):
            return None

    try:
        with urllib.request.build_opener(NoRedirect()).open(request, timeout=10) as response:
            if response.status != 200 or response.geturl() != url:
                raise ProjectError('No se pudo verificar el SHA en el repositorio canónico.')
            # A bounded response prevents accepting arbitrary remote content as evidence.
            payload = response.read(1024 * 1024 + 1)
            if len(payload) > 1024 * 1024:
                raise ProjectError('La respuesta del repositorio canónico excede el límite permitido.')
            data = json.loads(payload)
    except (OSError, ValueError, urllib.error.URLError) as exc:
        raise ProjectError('No se pudo verificar el SHA en el repositorio canónico; comprueba acceso y disponibilidad.') from exc
    return data


def bootstrap_wheel(revision, *, api=None):
    """Find the exact integrated push CI and its wheel receipt without a login."""
    api = api or canonical_json
    if not re.fullmatch(r"[0-9a-f]{40}", revision):
        raise ProjectError("Revisión instalada inválida.")
    repo_id = 1456935737
    required = {"tests", "probe", "dependency-evidence", "build-backend-evidence"}
    try:
        # A successful PR/merge-preview run is not an integrated main run.
        evidence = api("actions/runs?head_sha=" + revision + "&event=push&branch=main&per_page=100")
        runs = evidence["workflow_runs"]
        if evidence["total_count"] != len(runs):
            raise ValueError()
        matches = [run for run in runs if run["workflow_id"] == 417662346
                   and run["path"].split("@", 1)[0] == ".github/workflows/selector-ci.yml"
                   and run["event"] == "push" and run["head_branch"] == "main"
                   and run["head_sha"] == revision and run["repository"]["id"] == repo_id
                   and run["head_repository"]["id"] == repo_id]
        run = max(matches, key=lambda value: value["id"])
        run_id, attempt = run["id"], run["run_attempt"]
        if (type(run_id) is not int or run_id <= 0 or type(attempt) is not int or attempt <= 0
                or run["status"] != "completed" or run["conclusion"] != "success"):
            raise ValueError()
        jobs = api(f"actions/runs/{run_id}/attempts/{attempt}/jobs?per_page=100")
        if jobs["total_count"] != len(jobs["jobs"]):
            raise ValueError()
        names = [job["name"] for job in jobs["jobs"] if job["head_sha"] == revision
                 and job["status"] == "completed" and job["conclusion"] == "success"]
        if not required <= set(names) or any(names.count(name) != 1 for name in required):
            raise ValueError()
        artifacts = api(f"actions/runs/{run_id}/artifacts?per_page=100")
        if artifacts["total_count"] != len(artifacts["artifacts"]):
            raise ValueError()
        prefix = f"maintenance-wheel-{attempt}-"
        found = [item for item in artifacts["artifacts"] if item["name"].startswith(prefix)]
        if len(found) != 1:
            raise ValueError()
        artifact = found[0]
        identity = artifact["workflow_run"]
        wheel = artifact["name"][len(prefix):]
        if (artifact["expired"] is not False or not re.fullmatch(r"[0-9a-f]{64}", wheel)
                or identity["id"] != run_id or identity["repository_id"] != repo_id
                or identity["head_repository_id"] != repo_id or identity["head_branch"] != "main"
                or identity["head_sha"] != revision):
            raise ValueError()
        return wheel
    except (KeyError, TypeError, ValueError, AttributeError) as exc:
        raise ProjectError("No se confirmó el CI integrado y el wheel de esta versión. Consulta Actualización o el estado de CI; no se instaló el runtime.") from None


def canonical_main(*, api=None):
    api = api or canonical_json
    try:
        sha = api('git/ref/heads/main')['object']['sha']
        if not re.fullmatch(r'[0-9a-f]{40}', sha):
            raise ValueError()
        return sha
    except (KeyError, TypeError, ValueError) as exc:
        raise ProjectError('No se confirmó main del remoto oficial.') from exc


def approved_bootstrap(revision, *, api=None):
    if canonical_main(api=api) != revision:
        raise ProjectError('main cambió respecto al SHA revisado; se conserva la instalación anterior.')
    wheel = bootstrap_wheel(revision, api=api)
    if canonical_main(api=api) != revision:
        raise ProjectError('main cambió durante la verificación de CI; se conserva la instalación anterior.')
    return wheel


if __name__ == "__main__":
    try:
        print(approved_bootstrap(sys.argv[1]))
    except ProjectError as exc:
        raise SystemExit(str(exc)) from None
