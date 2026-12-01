import json
import subprocess
import tempfile
import unittest
import uuid
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import httpx

from project_os_bridge.core import Jobs
from project_os_bridge.execution import WorkspaceWSL
from project_os_bridge.infisical import (
    BINDINGS, CREATE, ENROLL, ENROLLMENT, FOLDERS, PROJECTS, PUBLIC_MARKER, READ, USE, WRITE,
    InfisicalBindings, InfisicalClient, InfisicalError, creation_description, profile_marker, reservation, validate_binding, validate_enrollment,
)
from project_os_bridge.worker import run_pending
from project_os_bridge.workspace_jobs import (
    SUPERVISED_EXECUTION, SUPERVISED_GRANTS, SupervisedWorkspacePolicy,
    load_supervised_workspace_backend, require_workspace_job, submit_workspace,
)

ORG = "10000000-0000-4000-8000-000000000000"
PROJECT = "20000000-0000-4000-8000-000000000000"
ENTRY = "30000000-0000-4000-8000-000000000000"
REGISTRATION = "40000000-0000-4000-8000-000000000000"
NEW = {"slug": "sandbox-qa", "name": "Sandbox QA", "registration": REGISTRATION}
PRIVATE = "synthetic-private-fixture"
BOOTSTRAP = "synthetic-auth-fixture"
BEARER = "synthetic-bearer-fixture"
PUBLIC_KEY = "EXPO_PUBLIC_API_ORIGIN"
PRIVATE_KEY = "APP_TEST_TOKEN"
OPS = [USE, READ, ENROLL, CREATE, WRITE]


def config():
    return {"region": "eu", "organization_id": ORG, "organization_slug": "synthetic",
            "project_id": PROJECT, "environment": "dev", "reader": "reader", "writer": "writer",
            "public_keys": [PUBLIC_KEY], "public_path": "/public", "private_path": "/test",
            "profiles": {"flutter-test": [PUBLIC_KEY], "expo-apk-qa": [PUBLIC_KEY],
                         "expo-test": [PRIVATE_KEY]}}


def write_private(path, content):
    path.touch(mode=0o600, exist_ok=True)
    path.write_text(json.dumps(content))


def enroll(root, binding):
    identities = root / "infisical-identities"
    identities.mkdir(mode=0o700, exist_ok=True)
    for role in ("reader", "writer", "creator"):
        write_private(identities / (role + ".json"), {"clientId": role, "clientSecret": BOOTSTRAP})
    write_private(root / BINDINGS, {"demo": binding})


class Cloud:
    def __init__(self):
        self.calls = []
        self.project = {"id": PROJECT, "orgId": ORG, "type": "secret-manager",
                        "slug": NEW["slug"], "name": NEW["name"],
                        "description": creation_description(NEW),
                        "environments": [{"slug": "dev"}, {"slug": "staging"}, {"slug": "prod"}]}
        self.entries = {}
        self.set_entry("/public", PUBLIC_KEY, "https://example.invalid", public=True)
        self.set_entry("/test", PRIVATE_KEY, PRIVATE)
        self.login_code = 200
        self.project_code = 200
        self.ttl = 300
        self.abort_after_write = False
        self.org = ORG
        self.on_list = None
        self.on_create = None
        self.on_read_value = None
        self.transport = httpx.MockTransport(self.handle)

    def set_entry(self, path, name, value, *, public=False, profile=None):
        metadata = [PUBLIC_MARKER] if public else []
        if profile is not None:
            metadata.append(profile_marker(profile))
        self.entries[path, name] = {
            "id": ENTRY, "secretKey": name, "secretValue": value, "version": 1,
            "secretMetadata": metadata, "secretValueHidden": False,
            "workspace": PROJECT, "environment": "dev", "type": "shared", "secretPath": path,
        }

    def handle(self, req):
        method, path, params = req.method, req.url.path, req.url.params
        payload = json.loads(req.content) if req.content else {}
        assert req.url.scheme == "https" and req.url.host == "eu.infisical.com"
        self.calls.append((method, path, dict(params), payload.get("clientId")))
        if path == "/api/v1/auth/universal-auth/login":
            assert "authorization" not in req.headers
            assert payload["clientSecret"] == BOOTSTRAP and payload["organizationSlug"] == "synthetic"
            return httpx.Response(self.login_code, headers={"Retry-After": "17"}, json={
                "accessToken": BEARER, "tokenType": "Bearer", "expiresIn": self.ttl, "upstream": PRIVATE})
        assert req.headers["Authorization"] == "Bearer " + BEARER
        if path == "/api/v1/identities/details":
            return httpx.Response(200, json={"identityDetails": {
                "organization": {"id": self.org, "slug": "synthetic"}}})
        if path == "/api/v1/projects" and method == "POST":
            assert payload == {"projectName": NEW["name"], "slug": NEW["slug"],
                               "projectDescription": creation_description(NEW), "type": "secret-manager"}
            self.project = Cloud().project
            if self.abort_after_write:
                raise httpx.ReadTimeout(PRIVATE)
            return httpx.Response(200, json={"project": self.project})
        if path in ("/api/v1/projects/" + PROJECT, "/api/v1/projects/slug/" + NEW["slug"]):
            if self.project is None:
                return httpx.Response(404)
            return httpx.Response(self.project_code,
                                  json=self.project if "/slug/" in path else {"project": self.project})
        assert path.startswith("/api/v4/secrets")
        target = params if method == "GET" else payload
        assert target["projectId"] == PROJECT and target["environment"] == "dev"
        folder = target["secretPath"]
        if method == "GET":
            assert params["includeImports"] == "false" and params["expandSecretReferences"] == "false"
            values = params["viewSecretValue"] == "true"

            def response(entry):
                return {**entry, "secretValue": entry["secretValue"] if values else "",
                        "secretValueHidden": not values or entry["secretValueHidden"]}

            if path == "/api/v4/secrets":
                assert params["recursive"] == params["includePersonalOverrides"] == "false"
                if self.on_list is not None:
                    self.on_list()
                entries = [response(entry) for key, entry in self.entries.items() if key[0] == folder]
                return httpx.Response(200, json={"secrets": entries, "upstream": PRIVATE})
            entry = self.entries.get((folder, path.rsplit("/", 1)[1]))
            if entry and values and self.on_read_value is not None:
                self.on_read_value(entry)
            return httpx.Response(200, json={"secret": response(entry)}) if entry else httpx.Response(404)
        name = path.rsplit("/", 1)[1]
        if method == "POST":
            if self.on_create is not None:
                self.on_create()
            if (folder, name) in self.entries:
                return httpx.Response(400)
            assert payload["secretMetadata"][0] == PUBLIC_MARKER
            self.set_entry(folder, name, payload["secretValue"], public=True)
            self.entries[folder, name]["secretMetadata"] = payload["secretMetadata"]
        elif method == "PATCH":
            assert "secretMetadata" not in payload and self.entries[folder, name]["secretMetadata"] == [PUBLIC_MARKER]
            self.entries[folder, name]["secretValue"] = payload["secretValue"]
        else:
            raise AssertionError("Unexpected REST method")
        if self.abort_after_write:
            raise httpx.ReadTimeout(PRIVATE)
        return httpx.Response(200, json={"secret": self.entries[folder, name]})

    def methods(self, method, path):
        return sum(call[:2] == (method, path) for call in self.calls)


def enrollment_policy():
    return {"region": "eu", "organization_id": ORG, "organization_slug": "synthetic",
            "environment": "dev", "creator": "creator", "reader": "reader", "writer": "writer",
            "public_path": "/build/public", "private_path": "/test"}



class EnrollmentCloud(Cloud):
    def __init__(self):
        super().__init__()
        self.projects = {}
        self.folders = {}
        self.denied_folder = None
        self.reader_denied = False
        self.lost_folder_reply = None
        self.folder_requests = []
        self.on_verify = None

    def reserved_project(self, new):
        def id_for(name):
            return str(uuid.uuid5(uuid.NAMESPACE_OID, new["slug"] + name))

        project = {"id": id_for("project"), "orgId": ORG, "type": "secret-manager",
                   "slug": new["slug"], "name": new["name"], "description": creation_description(new),
                   "environments": [{"slug": env, "id": id_for(env)} for env in ("dev", "staging", "prod")],
                   "root": id_for("root")}
        self.projects[new["slug"]] = project
        return project

    def handle(self, req):
        method, path, params = req.method, req.url.path, dict(req.url.params)
        payload = json.loads(req.content) if req.content else {}
        if method == "POST" and path == PROJECTS:
            self.calls.append((method, path, params, None))
            slug = payload["slug"]
            assert slug not in self.projects and payload["type"] == "secret-manager"
            new = {"slug": slug, "name": payload["projectName"],
                   "registration": payload["projectDescription"].split()[-1]}
            project = self.reserved_project(new)
            if self.abort_after_write:
                self.abort_after_write = False
                raise httpx.ReadTimeout(PRIVATE)
            return httpx.Response(200, json={"project": project})
        if method == "GET" and path.startswith(PROJECTS + "/slug/"):
            slug = path.rsplit("/", 1)[1]
            if slug != NEW["slug"]:
                self.calls.append((method, path, params, None))
                project = self.projects.get(slug)
                return httpx.Response(200, json=project) if project else httpx.Response(404)
        projects_by_id = {project["id"]: project for project in self.projects.values()}
        if method == "GET" and path.rsplit("/", 1)[1] in projects_by_id:
            self.calls.append((method, path, params, None))
            return httpx.Response(200, json={"project": projects_by_id[path.rsplit("/", 1)[1]]})
        if method == "GET" and path == "/api/v4/secrets" and params["projectId"] in projects_by_id:
            self.calls.append((method, path, params, None))
            if self.on_verify is not None:
                self.on_verify()
            if self.reader_denied:
                return httpx.Response(403, json={"message": PRIVATE})
            return httpx.Response(200, json={"secrets": [], "upstream": PRIVATE})
        if path == FOLDERS:
            assert req.url.host == "eu.infisical.com" and req.headers["Authorization"] == "Bearer " + BEARER
            self.calls.append((method, path, params, None))
            scope = params if method == "GET" else payload
            project = projects_by_id[scope["projectId"]]
            environment = scope["environment"]
            env_id = next(env["id"] for env in project["environments"] if env["slug"] == environment)
            def folder_key(path):
                return (project["id"], path) if environment == "dev" else (project["id"], environment, path)
            parent = scope["path"]
            assert method in ("GET", "POST")
            self.folder_requests.append((method, project["id"], parent, scope.get("name")))
            if method == "GET":
                assert set(params) == {"projectId", "environment", "path", "recursive"}
                assert params["recursive"] == "false"
                return httpx.Response(200, json={"folders": [entry for key, entry in self.folders.items()
                    if key[0] == project["id"] and (len(key) == 2 and environment == "dev" or
                        len(key) == 3 and key[1] == environment)
                    and key[-1].rsplit("/", 1)[0] == parent.rstrip("/")]})
            assert set(payload) == {"projectId", "environment", "path", "name"}
            target = parent.rstrip("/") + "/" + payload["name"]
            if target == self.denied_folder:
                return httpx.Response(403, json={"message": PRIVATE})
            key = folder_key(target)
            assert key not in self.folders
            parent_id = project["root"] if parent == "/" else self.folders[folder_key(parent)]["id"]
            folder = {"id": str(uuid.uuid5(uuid.UUID(project["id"]), environment + target)), "name": payload["name"],
                      "envId": env_id, "parentId": parent_id, "isReserved": False}
            self.folders[key] = folder
            if target == self.lost_folder_reply:
                self.lost_folder_reply = None
                raise httpx.ReadTimeout(PRIVATE)
            return httpx.Response(200, json={"folder": {**folder, "path": target}})
        return super().handle(req)


class InfisicalTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.cloud = Cloud()

    def bindings(self, binding=None, *, root=None):
        root = root or self.root
        enroll(root, binding if binding is not None else config())
        return InfisicalBindings(root, {"demo": OPS}, transport=self.cloud.transport)

    def assert_safe(self, payload):
        raw = json.dumps(payload)
        for value in (PRIVATE, BOOTSTRAP, BEARER, str(self.root)):
            self.assertNotIn(value, raw)

    def enrollment_bindings(self):
        self.cloud = EnrollmentCloud()
        pilot = {**config(), "profiles": {"flutter-test": [PUBLIC_KEY]}}
        enroll(self.root, pilot)
        original = {ENROLLMENT: enrollment_policy(), "demo": pilot}
        write_private(self.root / BINDINGS, original)
        grants = dict.fromkeys(("demo", "alpha", "beta"), OPS)
        entries = {"alpha": {"repository_id": 17, "repository": "example/Alpha-App"},
                   "beta": {"repository_id": 29, "repository": "example/Beta"}}

        def load():
            return InfisicalBindings(self.root, grants, entries=entries, transport=self.cloud.transport)

        return original, load

    @staticmethod
    def scope(repository_id, *profiles):
        return lambda eligible, *, verify: (repository_id, eligible.intersection(profiles))

    def test_two_reservations_resume_independently_and_activate_only_verified_routes(self):
        original, load = self.enrollment_bindings()
        bindings = load()
        toolchains = {route: {"PATH": "/usr/bin:/bin"} for route in
                      ("demo:flutter-test", "alpha:flutter-test", "alpha:expo-test", "beta:expo-test")}
        backend = WorkspaceWSL(toolchains, infisical=bindings)
        before = backend.identities()
        alpha = self.scope(17, "flutter-test")
        beta = self.scope(29, "expo-test")
        check = lambda: None
        first, second = reservation(ORG, 17), reservation(ORG, 29)
        self.assertNotEqual(first, second)
        self.assertNotEqual(first, reservation(PROJECT, 17))
        self.cloud.abort_after_write = True
        self.cloud.lost_folder_reply = "/build/public"
        self.assertEqual(bindings.create("alpha", check, scope=alpha), {"project": "alpha", "status": "reconciled"})
        self.assertEqual(bindings.create("beta", check, scope=beta)["status"], "created")
        ids = {slug: project["id"] for slug, project in self.cloud.projects.items()}
        self.assertEqual(set(ids), {first["slug"], second["slug"]})
        self.assertEqual(self.cloud.projects[first["slug"]]["name"], "Alpha-App QA")
        self.assertEqual(self.cloud.projects[second["slug"]]["name"], "Beta QA")
        self.assertEqual(set(self.cloud.folders), {(ids[first["slug"]], "/build"),
                         (ids[first["slug"]], "/build/public"), (ids[second["slug"]], "/test")})
        self.assertEqual(backend.identities(), before)
        self.assertEqual(bindings.read(), original)
        self.assertEqual(load().create("alpha", check, scope=alpha)["status"], "present")
        self.assertEqual(self.cloud.methods("POST", PROJECTS), 2)
        self.assertEqual(self.cloud.methods("POST", FOLDERS), 3)
        for pid, parent, name in ((ids[first["slug"]], "/", "build"),
                                  (ids[first["slug"]], "/build", "public"),
                                  (ids[second["slug"]], "/", "test")):
            requests = self.cloud.folder_requests
            i = requests.index(("POST", pid, parent, name))
            self.assertEqual(requests[i - 1], ("GET", pid, parent, None))
            self.assertEqual(requests[i + 1], ("GET", pid, parent, None))

        for alias, scope in (("alpha", alpha), ("beta", beta), ("alpha", alpha)):
            result = bindings.enroll(alias, check, scope=scope)
            self.assertEqual(result, {"project": alias, "environment": "dev", "status": "verified"})
            self.assert_safe(result)
        after = backend.identities()
        self.assertEqual({key for key in before if before[key] != after[key]}, {"alpha:flutter-test", "beta:expo-test"})
        self.assertEqual(WorkspaceWSL(toolchains, infisical=load()).identities(), after)
        saved = bindings.read()
        for alias, new, profile in (("alpha", first, "flutter-test"), ("beta", second, "expo-test")):
            self.assertEqual(saved[alias]["project_id"], ids[new["slug"]])
            self.assertEqual(saved[alias]["profiles"], {profile: []})
            self.assertNotIn("public_keys", saved[alias])
            self.assertNotIn("creator", saved[alias])
        self.assertEqual({key: saved[key] for key in original}, original)
        self.assert_safe(saved)
        self.assertTrue(all(params["viewSecretValue"] == "false" for method, path, params, _ in self.cloud.calls
                            if method == "GET" and path == "/api/v4/secrets"))
        self.assertEqual(bindings.job_values("beta", "expo-test", lambda: True), {})

    def test_explicit_multi_environment_and_same_scope_expansion(self):
        from project_os_bridge.infisical import PROJECT_ENROLLMENT, environment_scopes
        original, load = self.enrollment_bindings()
        scope = self.scope(17, "flutter-test")
        legacy = load()
        legacy.create("alpha", lambda: None, scope=scope)
        legacy.enroll("alpha", lambda: None, scope=scope)
        old = legacy.read()["alpha"]
        self.assertEqual(old["environment"], "dev")
        # Explicit owner-local policy extension; never migrate another binding.
        policy = {**enrollment_policy(), "repository_id": 17}
        policy.pop("environment")
        write_private(self.root / BINDINGS, {**legacy.read(), PROJECT_ENROLLMENT: {"alpha": policy}})
        bindings = load()
        both = self.scope(17, "flutter-test", "expo-test")
        bindings.create("alpha", lambda: None, scope=both, environment="dev")
        bindings.enroll("alpha", lambda: None, scope=both, environment="dev")
        dev = bindings.read()["alpha"]
        self.assertEqual(dev["profiles"], {"flutter-test": [], "expo-test": []})
        self.assertEqual(dev["public_path"], old["public_path"])
        bindings.create("alpha", lambda: None, scope=scope, environment="staging")
        bindings.enroll("alpha", lambda: None, scope=scope, environment="staging")
        saved = bindings.read()["alpha"]
        self.assertEqual(set(saved["environments"]), {"dev", "staging"})
        self.assertEqual(environment_scopes(saved)["dev"], dev)
        self.assertEqual(saved["project_id"], old["project_id"])
        self.assertEqual(bindings.read()["demo"], original["demo"])
        self.assertEqual(bindings.job_values("alpha", "flutter-test", lambda: True, environment="staging"), {})
        with self.assertRaisesRegex(InfisicalError, "ENVIRONMENT_REQUIRED"):
            bindings.inspect("alpha", lambda: None)
        with self.assertRaisesRegex(InfisicalError, "PROFILE_UNAVAILABLE"):
            bindings.job_values("alpha", "expo-test", lambda: True, environment="staging")
        with self.assertRaisesRegex(InfisicalError, "PRODUCTION_CREATE_DENIED"):
            bindings.create("alpha", lambda: None, scope=scope, environment="prod")
        self.assertEqual(self.cloud.methods("POST", PROJECTS), 1)
        backend = WorkspaceWSL({"alpha:flutter-test": {"PATH": "/usr/bin:/bin"},
                                "alpha:expo-test": {"PATH": "/usr/bin:/bin"}}, infisical=bindings)
        contexts = backend.dispatch_contexts()
        self.assertEqual(set(contexts), {"alpha:flutter-test:dev", "alpha:flutter-test:staging", "alpha:expo-test:dev"})
        self.assertNotEqual(contexts["alpha:flutter-test:dev"], contexts["alpha:flutter-test:staging"])
        prior = backend.binding("flutter-test", "alpha", "dev")
        write_private(self.root / "infisical-identities/reader.json", {"clientId": "reader", "clientSecret": "fixture-rotated"})
        self.assertNotEqual(prior, backend.binding("flutter-test", "alpha", "dev"))

    def test_declined_folder_and_reader_resume_without_activating_or_duplicating(self):
        original, load = self.enrollment_bindings()
        bindings = load()
        scope = self.scope(17, "flutter-test")
        check = lambda: None
        self.cloud.denied_folder = "/build/public"
        with self.assertRaisesRegex(InfisicalError, "^INFISICAL_DENIED$"):
            bindings.create("alpha", check, scope=scope)
        with self.assertRaisesRegex(InfisicalError, "^INFISICAL_FOLDER_UNAVAILABLE$"):
            bindings.enroll("alpha", check, scope=scope)
        self.assertEqual(bindings.read(), original)
        self.cloud.denied_folder = None
        self.assertEqual(load().create("alpha", check, scope=scope)["status"], "present")
        self.cloud.reader_denied = True
        with self.assertRaisesRegex(InfisicalError, "^INFISICAL_DENIED$"):
            bindings.enroll("alpha", check, scope=scope)
        self.assertEqual(bindings.read(), original)
        self.cloud.reader_denied = False
        with patch("project_os_bridge.infisical.os.replace", side_effect=OSError(PRIVATE)):
            with self.assertRaisesRegex(InfisicalError, "^INFISICAL_ENROLLMENT_UNCONFIRMED$"):
                bindings.enroll("alpha", check, scope=scope)
        self.assertEqual(bindings.read(), original)
        self.assertEqual(list(self.root.glob(".infisical-*")), [])
        self.assertEqual(bindings.enroll("alpha", check, scope=scope)["status"], "verified")
        self.assertEqual(self.cloud.methods("POST", PROJECTS), 1)
        self.assertEqual(len(self.cloud.folders), 2)

    def test_conflicting_slug_and_wrong_folder_scope_cannot_be_adopted(self):
        original, load = self.enrollment_bindings()
        bindings = load()
        scope = self.scope(17, "flutter-test")
        check = lambda: None
        new = {**reservation(ORG, 17), "name": "Project OS dev/QA 17"}
        project = self.cloud.reserved_project(new)
        for field, bad in (("description", PRIVATE), ("slug", "different-slug")):
            old = project[field]
            project[field] = bad
            for operation in (bindings.create, bindings.enroll):
                with self.subTest(field=field), self.assertRaisesRegex(InfisicalError, "^INFISICAL_PROJECT_MISMATCH$"):
                    operation("alpha", check, scope=scope)
            project[field] = old
        self.assertEqual(self.cloud.methods("POST", PROJECTS), 0)
        self.assertEqual(self.cloud.folder_requests, [])
        bindings.create("alpha", check, scope=scope)
        folder = self.cloud.folders[project["id"], "/build/public"]
        for field, bad in (("envId", PROJECT), ("parentId", PROJECT), ("name", "PUBLIC")):
            old = folder[field]
            folder[field] = bad
            with self.subTest(field=field), self.assertRaisesRegex(InfisicalError, "^INFISICAL_FOLDER_SCOPE_MISMATCH$"):
                bindings.enroll("alpha", check, scope=scope)
            folder[field] = old
        self.assertEqual(bindings.read(), original)
        self.assertEqual(self.cloud.methods("POST", FOLDERS), 2)

    def test_dynamic_legacy_name_and_editable_metadata_preserve_identity(self):
        original, load = self.enrollment_bindings()
        bindings = load()
        scope = self.scope(17, "flutter-test")
        check = lambda: None
        new = {**reservation(ORG, 17), "name": "Project OS dev/QA 17"}
        project = self.cloud.reserved_project(new)
        self.assertEqual(bindings.create("alpha", check, scope=scope)["status"], "present")
        project["name"] = "Alpha-App QA"
        self.assertEqual(bindings.enroll("alpha", check, scope=scope)["status"], "verified")
        persisted = bindings.read()
        project.update(name="Renamed QA", slug="renamed-qa", description="Operator description")
        # Provider now indexes the project by its new slug; the enrolled binding
        # must use the stored ID, never the old creation reservation.
        self.cloud.projects[project["slug"]] = self.cloud.projects.pop(new["slug"])
        self.assertEqual(load().inspect("alpha", check)["status"], "verified")
        self.assertEqual(load().enroll("alpha", check)["status"], "verified")
        self.assertEqual(load().create("alpha", check)["status"], "present")
        self.assertEqual(load().job_values("alpha", "flutter-test", lambda: True), {})
        self.assertEqual(bindings.read(), persisted)
        self.assertEqual({key: persisted[key] for key in original}, original)
        self.assertEqual(self.cloud.methods("POST", PROJECTS), 0)
        for field, bad in (("orgId", PROJECT), ("type", "other")):
            old = project[field]
            project[field] = bad
            with self.subTest(field=field), self.assertRaisesRegex(InfisicalError, "^INFISICAL_PROJECT_MISMATCH$"):
                bindings.inspect("alpha", check)
            project[field] = old
        # A provider response for the wrong ID must still be rejected even
        # when the request endpoint was addressed to the correct stored ID.
        with patch.object(InfisicalClient, "request", return_value={"project": {**project, "id": PROJECT}}):
            with self.assertRaisesRegex(InfisicalError, "^INFISICAL_PROJECT_MISMATCH$"):
                bindings.inspect("alpha", check)

    def test_dynamic_display_name_is_bounded_and_scope_mismatch_is_denied(self):
        _, load = self.enrollment_bindings()
        bindings = load()
        scope = self.scope(17, "flutter-test")
        check = lambda: None
        bindings.entries["alpha"]["repository"] = "example/" + "A" * 100
        data, _, _ = bindings.approved_reservation("alpha", check, scope)
        self.assertEqual(data["new_project"]["name"], "A" * 61 + " QA")
        self.assertEqual(data["new_project"]["slug"], reservation(ORG, 17)["slug"])
        with self.assertRaisesRegex(InfisicalError, "^INFISICAL_PROJECT_MISMATCH$"):
            bindings.approved_reservation("alpha", check, self.scope(29, "flutter-test"))

    def test_metadata_and_enrollment_are_scoped_and_read_only(self):
        bindings = self.bindings()
        with self.assertRaisesRegex(InfisicalError, "^INFISICAL_NOT_ENROLLED$"):
            bindings.inspect("elsewhere", lambda: None)
        self.assertEqual(self.cloud.calls, [])
        first = bindings.inspect("demo", lambda: None)
        self.assertEqual(first, {"project": "demo", "environment": "dev", "status": "verified",
                                 "public_names": [PUBLIC_KEY], "private_names": [PRIVATE_KEY]})
        self.assert_safe(first)
        for _ in range(2):
            self.assertEqual(bindings.inspect("demo", lambda: None, names=False),
                             {"project": "demo", "environment": "dev", "status": "verified"})
        secret_calls = [params for _, path, params, _ in self.cloud.calls if path == "/api/v4/secrets"]
        self.assertEqual(len(secret_calls), 6)
        self.assertTrue(all(p["viewSecretValue"] == "false" for p in secret_calls))
        self.assertEqual({call[0] for call in self.cloud.calls}, {"GET", "POST"})

    def test_binding_denies_control_and_agent_session_and_requires_grant(self):
        for profile, key in (("expo-test", "PATH"), ("expo-apk-qa", PRIVATE_KEY),
                             ("codex-implement", PUBLIC_KEY), ("expo-typecheck", PUBLIC_KEY)):
            with self.subTest(profile=profile), self.assertRaisesRegex(ValueError, "INFISICAL_BINDING_INVALID"):
                validate_binding({**config(), "profiles": {profile: [key]}})
        for change in ({"region": "https://other.invalid"}, {"environment": "invalid"},
                       {"public_path": "/test"}, {"private_path": "/../other"},
                       {"reader": "../other"}, {"public_keys": [PUBLIC_KEY, PRIVATE_KEY]}):
            with self.subTest(change=change), self.assertRaisesRegex(ValueError, "INFISICAL_BINDING_INVALID"):
                validate_binding({**config(), **change})
        enroll(self.root, config())
        dormant = InfisicalBindings(self.root, {"demo": [READ]}, transport=self.cloud.transport)
        self.assertEqual(dormant.bindings["demo"], config())
        with self.assertRaisesRegex(InfisicalError, "INFISICAL_DENIED"):
            dormant.job_values("demo", "expo-test", lambda: True)
        self.assertEqual(self.cloud.calls, [])
        backend = WorkspaceWSL({"demo:expo-test": {"PATH": "/usr/bin:/bin"}}, infisical=self.bindings())
        self.assertTrue(backend.configuration("demo:expo-test")[1])
        with self.assertRaises(PermissionError):
            backend.route("expo-apk-qa", "demo")

    def test_dynamic_only_profiles_need_no_legacy_names(self):
        binding = {**config(), "public_keys": [],
                   "profiles": {"flutter-test": [], "expo-apk-qa": [], "expo-test": []}}
        bindings = self.bindings(binding)
        load = lambda profile: bindings.job_values("demo", profile, lambda: True)
        for profile in binding["profiles"]:
            self.assertEqual(load(profile), {})
        for profile, name in (("flutter-test", "FLUTTER_PUBLIC_EXTRA"),
                              ("expo-apk-qa", "EXPO_PUBLIC_EXTRA")):
            self.assertEqual(bindings.write_public("demo", name, "synthetic-public",
                                                   lambda: None, profile=profile)["status"], "created")
            self.assertEqual(bindings.write_public("demo", name, "synthetic-public",
                                                   lambda: None, profile=profile)["status"], "present")
            self.assertEqual(load(profile), {name: "synthetic-public"})
        self.cloud.set_entry("/test", "APP_EXTRA", PRIVATE, profile="expo-test")
        self.assertEqual(load("expo-test"), {"APP_EXTRA": PRIVATE})
        self.cloud.entries["/test", "APP_EXTRA"]["secretMetadata"].clear()
        self.assertEqual(load("expo-test"), {})
        with self.assertRaisesRegex(InfisicalError, "INFISICAL_PUBLIC_INPUT_DENIED"):
            bindings.write_public("demo", PUBLIC_KEY, "synthetic-public", lambda: None)
        with self.assertRaisesRegex(InfisicalError, "INFISICAL_PUBLIC_INPUT_DENIED"):
            bindings.write_public("demo", "EXPO_PUBLIC_EXTRA", "synthetic-public",
                                  lambda: None, profile="expo-apk-debug")

    def test_empty_profile_does_not_bypass_binding_authority(self):
        binding = {**config(), "public_keys": [],
                   "profiles": {"expo-apk-qa": [], "expo-test": []}}
        for missing in ("public_path", "private_path"):
            invalid = dict(binding)
            del invalid[missing]
            with self.subTest(missing=missing), self.assertRaisesRegex(ValueError, "INFISICAL_BINDING_INVALID"):
                validate_binding(invalid)
        for profiles in ({}, {"expo-test": []}, {"codex-implement": []},
                         {"expo-typecheck": []}, {"expo-apk-qa": None},
                         {"expo-apk-qa": ["EXPO_PUBLIC_UNBOUND"]}):
            with self.subTest(profiles=profiles), self.assertRaisesRegex(ValueError, "INFISICAL_BINDING_INVALID"):
                validate_binding({**binding, "profiles": profiles})
        reader_only = dict(binding)
        del reader_only["writer"]
        self.assertEqual(validate_binding({**reader_only, "profiles": {"expo-test": []}})["profiles"],
                         {"expo-test": []})
        enroll(self.root, binding)
        dormant = InfisicalBindings(self.root, {"demo": [READ, WRITE]}, transport=self.cloud.transport)
        with self.assertRaisesRegex(InfisicalError, "INFISICAL_DENIED"):
            dormant.job_values("demo", "expo-test", lambda: True)
        self.assertEqual(self.cloud.calls, [])

    def test_provider_faults_and_revocation_fail_without_old_values(self):
        bindings = self.bindings()
        values = lambda: bindings.job_values("demo", "expo-test", lambda: True)
        self.assertEqual(values(), {PRIVATE_KEY: PRIVATE})
        for code, reason in ((401, "AUTH_REQUIRED"), (403, "DENIED"), (429, "RATE_LIMIT"), (502, "UNAVAILABLE"),
                             (307, "INVALID_RESPONSE")):
            self.cloud.login_code = code
            with self.subTest(code=code), self.assertRaisesRegex(InfisicalError, "^INFISICAL_" + reason + "$") as error:
                values()
            self.assert_safe(error.exception.evidence())
            if code == 429:
                self.assertEqual(error.exception.evidence()["retry_after_seconds"], 17)
        self.cloud.login_code = 200
        self.cloud.project_code = 403
        with self.assertRaisesRegex(InfisicalError, "^INFISICAL_DENIED$"):
            values()
        self.cloud.project_code = 200
        self.cloud.ttl = 0.00001
        with self.assertRaisesRegex(InfisicalError, "^INFISICAL_TOKEN_EXPIRED$"):
            values()
        self.cloud.ttl = 300
        def network_failure():
            raise httpx.ReadTimeout(PRIVATE)
        self.cloud.on_list = network_failure
        with self.assertRaisesRegex(InfisicalError, "^INFISICAL_NETWORK$") as error:
            values()
        self.assert_safe(error.exception.evidence())
        self.cloud.on_list = None
        self.cloud.entries["/test", PRIVATE_KEY]["secretValueHidden"] = True
        with self.assertRaisesRegex(InfisicalError, "^INFISICAL_REQUIRED_CONFIG_UNAVAILABLE$"):
            values()
        self.cloud.entries["/test", PRIVATE_KEY]["secretValueHidden"] = False
        self.cloud.entries["/test", PRIVATE_KEY]["workspace"] = ORG
        with self.assertRaisesRegex(InfisicalError, "^INFISICAL_INVALID_RESPONSE$"):
            values()
        credential = self.root / "infisical-identities/reader.json"
        credential.chmod(0o644)
        with self.assertRaisesRegex(InfisicalError, "^INFISICAL_CREDENTIAL_UNAVAILABLE$"):
            values()
        credential.chmod(0o600)
        write_private(self.root / BINDINGS, {"demo": {**config(), "environment": "staging"}})
        with self.assertRaisesRegex(InfisicalError, "^INFISICAL_BINDING_CHANGED$"):
            values()

    def test_revocation_during_fetch_drops_values(self):
        bindings = self.bindings()
        active = True

        def revoke():
            nonlocal active
            active = False

        self.cloud.on_list = revoke
        with self.assertRaisesRegex(InfisicalError, "^INFISICAL_AUTHORIZATION_REVOKED$"):
            bindings.job_values("demo", "expo-test", lambda: active)

    def test_profile_metadata_changes_and_provider_revocation_drop_the_snapshot(self):
        bindings = self.bindings()
        name = "APP_TEST_EXTRA"
        path = "/test"
        for change, reason in (("metadata", "CONFIG_CHANGED"), ("version", "CONFIG_CHANGED"),
                               ("provider", "DENIED")):
            with self.subTest(change=change):
                self.cloud.set_entry(path, name, PRIVATE, profile="expo-test")
                entry = self.cloud.entries[path, name]
                transport = self.cloud.handle

                def confirm(req):
                    if req.url.path == "/api/v4/secrets" and req.url.params["viewSecretValue"] == "false":
                        if change == "metadata":
                            entry["secretMetadata"].clear()
                        elif change == "version":
                            entry["version"] += 1
                        else:
                            return httpx.Response(403)
                    return transport(req)

                bindings.transport = httpx.MockTransport(confirm)
                with self.assertRaisesRegex(InfisicalError, "^INFISICAL_" + reason + "$") as error:
                    bindings.job_values("demo", "expo-test", lambda: True)
                self.assert_safe(error.exception.evidence())
        bindings.transport = self.cloud.transport
        self.cloud.entries[path, name]["secretMetadata"].clear()
        self.assertEqual(bindings.job_values("demo", "expo-test", lambda: True), {PRIVATE_KEY: PRIVATE})

    def test_dynamic_selection_denies_wrong_scope_missing_classification_and_collisions(self):
        bindings = self.bindings()
        path = "/public"
        name = "FLUTTER_PUBLIC_EXTRA"
        load = lambda **kwargs: bindings.job_values("demo", "flutter-test", lambda: True, **kwargs)
        self.cloud.set_entry(path, name, PRIVATE, public=True, profile="flutter-apk-qa")
        self.assertNotIn(name, load())
        with self.assertRaisesRegex(InfisicalError, "INFISICAL_PROFILE_UNAVAILABLE"):
            bindings.job_values("demo", "flutter-apk-qa", lambda: True)
        self.cloud.set_entry(path, name, PRIVATE, profile="flutter-test")
        with self.assertRaisesRegex(InfisicalError, "INFISICAL_PUBLIC_CLASSIFICATION_REQUIRED"):
            load()
        self.cloud.set_entry(path, name, "synthetic-public", public=True, profile="flutter-test")
        with self.assertRaisesRegex(InfisicalError, "INFISICAL_CONFIG_COLLISION"):
            load(static_names={name})
        self.cloud.entries[path, name]["secretMetadata"].append(profile_marker("flutter-test"))
        with self.assertRaisesRegex(InfisicalError, "INFISICAL_PROFILE_CLASSIFICATION_INVALID"):
            load()
        self.cloud.set_entry(path, PUBLIC_KEY, "synthetic-public", public=True, profile="flutter-test")
        with self.assertRaisesRegex(InfisicalError, "INFISICAL_CONFIG_COLLISION"):
            load()
        self.cloud.set_entry(path, PUBLIC_KEY, "synthetic-public", public=True)
        del self.cloud.entries[path, name]
        self.cloud.set_entry(path, "PATH", "synthetic-control", public=True, profile="flutter-test")
        with self.assertRaisesRegex(InfisicalError, "INFISICAL_PROFILE_CLASSIFICATION_INVALID"):
            load()
        self.cloud.set_entry("/test", "APP_EXTRA", PRIVATE, public=True, profile="expo-test")
        with self.assertRaisesRegex(InfisicalError, "INFISICAL_PROFILE_CLASSIFICATION_INVALID"):
            bindings.job_values("demo", "expo-test", lambda: True)

    def test_public_write_requires_allowed_key_and_classification(self):
        bindings = self.bindings()
        endpoint = "/api/v4/secrets/" + PUBLIC_KEY
        set_public = lambda value: bindings.write_public("demo", PUBLIC_KEY, value, lambda: None)
        with self.assertRaisesRegex(InfisicalError, "INFISICAL_PUBLIC_INPUT_DENIED"):
            bindings.write_public("demo", PRIVATE_KEY, "some-public-value", lambda: None)
        with self.assertRaisesRegex(InfisicalError, "INFISICAL_PUBLIC_INPUT_DENIED"):
            set_public("${dev.test.APP_TEST_TOKEN}")
        self.assertEqual(self.cloud.calls, [])
        self.cloud.set_entry("/public", PUBLIC_KEY, PRIVATE)
        with self.assertRaisesRegex(InfisicalError, "INFISICAL_PUBLIC_CLASSIFICATION_REQUIRED"):
            set_public("one")
        with self.assertRaisesRegex(InfisicalError, "INFISICAL_PUBLIC_CLASSIFICATION_REQUIRED"):
            bindings.job_values("demo", "flutter-test", lambda: True)
        self.assertEqual(self.cloud.methods("PATCH", endpoint), 0)
        del self.cloud.entries["/public", PUBLIC_KEY]
        self.assertEqual(set_public("one"), {"project": "demo", "status": "created"})
        self.assertEqual(set_public("one"), {"project": "demo", "status": "present"})
        self.cloud.on_read_value = lambda entry: entry.update(version=2)
        with self.assertRaisesRegex(InfisicalError, "INFISICAL_PUBLIC_CHANGED"):
            set_public("two")
        self.cloud.on_read_value = None
        self.assertEqual(self.cloud.methods("PATCH", endpoint), 0)
        self.assertEqual(set_public("two"), {"project": "demo", "status": "updated"})
        self.cloud.abort_after_write = True
        answer = set_public("three")
        self.assertEqual(answer, {"project": "demo", "status": "reconciled"})
        self.assert_safe(answer)
        self.assertNotIn("three", json.dumps(answer))
        self.assertEqual(set_public("three")["status"], "present")
        self.assertEqual(self.cloud.methods("POST", endpoint), 1)
        self.assertEqual(self.cloud.methods("PATCH", endpoint), 2)
        self.assertTrue(any(call[3] == "writer" for call in self.cloud.calls))

    def test_dynamic_public_create_is_profile_scoped_and_never_overwrites(self):
        bindings = self.bindings()
        name = "EXPO_PUBLIC_EXTRA"
        folder = "/public"
        value = "synthetic-public-value"
        endpoint = "/api/v4/secrets/" + name

        def create(key=name, profile="expo-apk-qa", desired=value):
            return bindings.write_public("demo", key, desired, lambda: None, profile=profile)

        for key, profile in ((name, None), (name, "expo-apk-debug"), (PUBLIC_KEY, "expo-apk-qa"),
                             (name, "flutter-test"), ("PATH", "flutter-test"),
                             ("APP_EXTRA", "flutter-test"), ("APP_EXTRA", "expo-test")):
            with self.subTest(key=key, profile=profile), self.assertRaisesRegex(
                    InfisicalError, "INFISICAL_PUBLIC_INPUT_DENIED"):
                create(key, profile)
        self.assertEqual(self.cloud.calls, [])
        self.cloud.set_entry(folder, name, PRIVATE, public=True)
        with self.assertRaisesRegex(InfisicalError, "INFISICAL_PUBLIC_CLASSIFICATION_REQUIRED"):
            create()
        del self.cloud.entries[folder, name]
        self.cloud.on_create = lambda: self.cloud.set_entry(folder, name, PRIVATE)
        with self.assertRaisesRegex(InfisicalError, "INFISICAL_PUBLIC_CLASSIFICATION_REQUIRED"):
            create()
        self.assertTrue(all(params["viewSecretValue"] == "false"
                            for method, path, params, _ in self.cloud.calls if method == "GET" and path == endpoint))
        self.assertEqual(self.cloud.entries[folder, name]["secretValue"], PRIVATE)
        del self.cloud.entries[folder, name]
        self.cloud.on_create = None
        self.cloud.abort_after_write = True
        self.assertEqual(create()["status"], "reconciled")
        self.assertEqual(create(), {"project": "demo", "status": "present"})
        with self.assertRaisesRegex(InfisicalError, "INFISICAL_PUBLIC_UPDATE_REQUIRES_DASHBOARD"):
            create(desired="different-public-value")
        self.assertEqual(self.cloud.methods("POST", endpoint), 2)
        self.assertEqual(self.cloud.methods("PATCH", endpoint), 0)
        self.assertEqual(bindings.job_values("demo", "expo-apk-qa", lambda: True)[name], value)

    def test_creation_verifies_org_marker_and_reconciles_without_duplicate(self):
        binding = config()
        del binding["project_id"]
        bindings = self.bindings({**binding, "new_project": NEW, "creator": "creator"})
        self.cloud.org = PROJECT
        with self.assertRaisesRegex(InfisicalError, "INFISICAL_ORGANIZATION_MISMATCH"):
            bindings.create("demo", lambda: None)
        self.cloud.org = ORG
        self.cloud.project["description"] = "different project"
        with self.assertRaisesRegex(InfisicalError, "INFISICAL_PROJECT_MISMATCH"):
            bindings.create("demo", lambda: None)
        self.assertEqual(self.cloud.methods("POST", "/api/v1/projects"), 0)
        self.cloud.project = None
        self.cloud.abort_after_write = True
        self.assertEqual(bindings.create("demo", lambda: None)["status"], "reconciled")
        self.assertEqual(bindings.create("demo", lambda: None)["status"], "present")
        self.assertEqual(bindings.inspect("demo", lambda: None, names=False)["status"], "verified")
        self.assertEqual(self.cloud.methods("POST", "/api/v1/projects"), 1)

    def test_flutter_and_expo_snapshot_and_precedence_without_dependency_injection(self):
        binding = config()
        binding["profiles"] = {"flutter-apk-qa": [PUBLIC_KEY], "expo-apk-qa": [PUBLIC_KEY]}
        bindings = self.bindings(binding)
        workspace = self.root / "snapshot"
        workspace.mkdir(mode=0o700)
        (workspace / "package-lock.json").write_text("{}")
        (workspace / "pubspec.lock").write_text("{}")
        routes = {f"demo:{profile}": {"PATH": "/usr/bin:/bin"} for profile in binding["profiles"]}
        stable = ("demo:flutter-apk-qa", {"dart_defines": {PUBLIC_KEY: "static", "OTHER": "kept"}})
        expo = ("demo:expo-apk-qa", {"native": "managed-expo",
                                     "public_env": {PUBLIC_KEY: "static", "EXPO_PUBLIC_OTHER": "kept"}})
        plans = dict((stable, expo))
        backend = WorkspaceWSL(routes, qa_plans=plans, infisical=bindings)
        self.assertNotEqual(backend.identities(), WorkspaceWSL(routes, qa_plans=plans).identities())
        identities = backend.identities()
        flutter_name = "FLUTTER_PUBLIC_EXTRA"
        expo_name = "EXPO_PUBLIC_EXTRA"
        self.cloud.set_entry("/public", flutter_name, "synthetic-flutter", public=True, profile="flutter-apk-qa")
        self.cloud.set_entry("/public", expo_name, "synthetic-expo", public=True, profile="expo-apk-qa")
        self.cloud.set_entry("/public", "EXPO_PUBLIC_UNDECLARED", "synthetic-unselected", public=True)
        self.cloud.set_entry("/test", "APP_EXTRA", PRIVATE, profile="expo-test")
        self.assertEqual(backend.identities(), identities)
        calls = []

        def command(argv, cwd, env, *, enabled):
            self.assertTrue(enabled())
            calls.append((argv, env))
            if "prebuild" in argv:
                (workspace / "android").mkdir()
                self.cloud.set_entry("/public", PUBLIC_KEY, "https://updated.invalid", public=True)
                self.cloud.entries["/public", expo_name]["secretMetadata"].remove(profile_marker("expo-apk-qa"))
            return 0, True

        for profile in binding["profiles"]:
            route = f"demo:{profile}"
            execution, context = backend.binding(profile, "demo")
            sha = "a" * 40
            snapshot = {"head": sha, "workspace_materialized": True, "workspace_sha256": "b" * 64}
            row = {"id": "fixture", "effect_context": context,
                   "workspace": {"project": "demo", "profile": profile, "expected_sha": sha,
                                 "execution_id": execution, "context_id": context,
                                 "qa_plan_sha256": backend.qa_plans[route].digest()}}
            with patch("project_os_bridge.execution._command", side_effect=command), \
                 patch("project_os_bridge.execution._adopt_apk", return_value={"sha256": "c" * 64}):
                report = backend.execute(workspace, row, snapshot)
            self.assert_safe(report)
            self.assertEqual(report["exit_code"], 0)
            self.assertEqual(report["artifact_stage"], "unfinalized")
            for name in (PUBLIC_KEY, flutter_name, expo_name):
                self.assertNotIn(name, calls[0][1])
                self.assertFalse(any(name + "=" in arg for arg in calls[0][0]))
            for argv, env in calls:
                self.assertNotIn(PRIVATE, str((argv, env)))
                self.assertNotIn("EXPO_PUBLIC_UNDECLARED", env)
            if profile.startswith("flutter-"):
                self.assertIn("--dart-define=" + PUBLIC_KEY + "=https://example.invalid", calls[-1][0])
                self.assertIn("--dart-define=" + flutter_name + "=synthetic-flutter", calls[-1][0])
                self.assertNotIn("--dart-define=" + PUBLIC_KEY + "=static", calls[-1][0])
                self.assertIn("--dart-define=OTHER=kept", calls[-1][0])
            else:
                self.assertEqual([env[PUBLIC_KEY] for _, env in calls[1:]], ["https://example.invalid"] * 2)
                self.assertEqual([env[expo_name] for _, env in calls[1:]], ["synthetic-expo"] * 2)
                self.assertEqual(calls[-1][1]["EXPO_PUBLIC_OTHER"], "kept")
            calls.clear()
        self.assertEqual(bindings.job_values("demo", "expo-apk-qa", lambda: True),
                         {PUBLIC_KEY: "https://updated.invalid"})
        self.assertEqual(backend.identities(), identities)
        self.cloud.set_entry("/public", "EXPO_PUBLIC_OTHER", "synthetic-collision", public=True, profile="expo-apk-qa")
        with patch("project_os_bridge.execution._command") as build:
            collision = backend.execute(workspace, row, snapshot)
        build.assert_not_called()
        self.assertEqual(collision["reason"], "INFISICAL_CONFIG_COLLISION")
        del self.cloud.entries["/public", "EXPO_PUBLIC_OTHER"]
        del self.cloud.entries["/public", PUBLIC_KEY]
        with patch("project_os_bridge.execution._command") as build:
            missing = backend.execute(workspace, row, snapshot)
        build.assert_not_called()
        self.assertEqual(missing["reason"], "INFISICAL_REQUIRED_CONFIG_UNAVAILABLE")

    def test_unbound_codex_gets_existing_environment_only(self):
        binding = config()
        binding["profiles"] = {"flutter-test": [PUBLIC_KEY]}
        backend = WorkspaceWSL({"demo:codex-implement": {"PATH": "/usr/bin:/bin"},
                                "demo:flutter-test": {"PATH": "/usr/bin:/bin"}}, infisical=self.bindings(binding))
        execution, context = backend.binding("codex-implement", "demo")
        sha = "a" * 40
        row = {"effect_context": context,
               "workspace": {"project": "demo", "profile": "codex-implement", "expected_sha": sha,
                             "execution_id": execution, "context_id": context}}
        snapshot = {"head": sha, "workspace_materialized": False}
        with patch("project_os_bridge.codex_provider.run_codex") as codex:
            backend.execute(self.root, row, snapshot)
        self.assertNotIn(PUBLIC_KEY, codex.call_args.args[1])
        self.assertNotIn(PRIVATE_KEY, codex.call_args.args[1])
        self.assertEqual(self.cloud.calls, [])

    def test_existing_jobs_and_real_child_scope_and_grant_revocation(self):
        source = self.root / "source"
        source.mkdir()

        def git(*args):
            return subprocess.check_output(("git", "-C", str(source), *args)).decode().strip()

        git("init", "-q")
        git("remote", "add", "origin", "https://github.com/example/demo.git")
        git("config", "user.name", "Fixture")
        git("config", "user.email", "fixture@example.invalid")
        for name, data in ((".gitignore", ".project-os/\n"), ("package.json", "{}"), ("package-lock.json", "{}")):
            (source / name).write_text(data)
        git("add", ".")
        git("commit", "-qm", "fixture")
        sha = git("rev-parse", "HEAD")
        pointer = source / ".project-os/config.json"
        pointer.parent.mkdir(mode=0o700)
        write_private(pointer, {"version": 2, "repositories": ["example/demo"],
            "github_context": {"project": "demo", "repository": "example/demo", "repository_id": 42}})
        state, service, tools = (self.root / name for name in ("state", "service", "tools"))
        for folder in (state, service, tools):
            folder.mkdir(mode=0o700)
        npm = tools / "npm"
        npm.write_text("#!/bin/sh\ncase \"$1\" in\n"
                       "ci) test -z \"${APP_TEST_TOKEN+x}${APP_TEST_EXTRA+x}${APP_UNDECLARED+x}\";;\n"
                       "--ignore-scripts) printf '%s' \"$APP_TEST_TOKEN\"; printf '%s' \"$APP_TEST_TOKEN\" >&2;"
                       " test \"$#\" -eq 3 && test \"$2\" = run && test \"$3\" = test && test -n \"$APP_TEST_TOKEN\""
                       " && test -z \"${APP_UNDECLARED+x}\""
                       " && case \"$APP_TEST_TOKEN\" in"
                       " *fresh*) printf '%s' \"$APP_TEST_EXTRA\"; test -n \"$APP_TEST_EXTRA\";;"
                       " *) test -z \"${APP_TEST_EXTRA+x}\" && exit 19;; esac;;\n"
                       "*) exit 99;;\nesac\n")
        npm.chmod(0o700)
        write_private(service / "runtime.json", {"tunnel": "fixture", "tunnel_id": "fixture", "image": None,
            "github_projects": {"demo": {"config": str(pointer), "repository": "example/demo", "repository_id": 42}}})
        grants = state / SUPERVISED_GRANTS
        ops = ["workspace_prepare", "workspace_materialize", "workspace_execute", "workspace_change", "expo-test", USE]
        write_private(grants, {"demo": ops})
        write_private(state / SUPERVISED_EXECUTION, {"demo": {"expo-test": {"toolchain": {
            "PATH": str(tools) + ":/usr/bin:/bin"}}}})
        binding = {**config(), "repository_id": 42, "profiles": {"expo-test": [PRIVATE_KEY]}}
        enroll(state, binding)
        verifier = SimpleNamespace(state_dir=state, enabled=lambda: True, subject="operator")
        policy = SupervisedWorkspacePolicy(verifier, [])
        transport = patch("project_os_bridge.infisical.InfisicalClient", side_effect=lambda *args, **kw:
                          InfisicalClient(*args, **{**kw, "transport": self.cloud.transport}))
        transport.start()
        self.addCleanup(transport.stop)
        backend = load_supervised_workspace_backend(policy)
        jobs = Jobs(state, policy, workflows=("workspace_prepare", "workspace_execute"))
        self.cloud.set_entry("/test", "APP_TEST_EXTRA", PRIVATE + "-extra")
        self.cloud.set_entry("/test", "APP_UNDECLARED", PRIVATE + "-unselected")

        def submit(key, **kwargs):
            args = (jobs, "operator", "demo", sha, "expo-test", key)
            preview = submit_workspace(*args, backend=backend, preview=True, **kwargs)
            self.assertTrue(preview["infisical_at_execution"])
            self.assertEqual(preview["commands"][-1]["argv"], ["npm", "--ignore-scripts", "run", "test"])
            self.assert_safe(preview)
            return submit_workspace(*args, backend=backend, operation_sha256=preview["operation_sha256"], **kwargs)

        with self.assertRaisesRegex(PermissionError, "INFISICAL_PRIVATE_REQUIRES_COMMITTED_INPUT"):
            submit("overlay", changes=[{"path": "extra.txt", "before": None, "text": "synthetic"}])
        self.assertEqual(self.cloud.calls, [])
        for key, code, value in (("first", 19, PRIVATE), ("second", 0, PRIVATE + "-fresh")):
            self.cloud.set_entry("/test", PRIVATE_KEY, value)
            job = submit(key)
            self.assertEqual(submit(key), job)
            if key == "second":
                self.cloud.entries["/test", "APP_TEST_EXTRA"]["secretMetadata"].append(profile_marker("expo-test"))
            run_pending(jobs, workspace_backend=backend)
            result = jobs.evidence("operator", job)
            self.assertEqual(result["result"]["execution"]["exit_code"], code)
            self.assert_safe(result)
            self.assertEqual(jobs.pending_effects(), [])
            snapshot = state / ("workspace-" + job)
            self.assertFalse(list(snapshot.glob(".env*")))
            self.assertTrue(all(PRIVATE.encode() not in path.read_bytes() for path in snapshot.rglob("*") if path.is_file()))
        self.assertNotIn(PRIVATE.encode(), jobs.db.read_bytes())

        retargeted = submit("retargeted")
        before = list(self.cloud.calls)
        write_private(state / BINDINGS, {"demo": {**binding, "private_path": "/different"}})
        run_pending(jobs, workspace_backend=backend)
        result = jobs.evidence("operator", retargeted)
        self.assertEqual(result["state"], "BLOCKED")
        self.assert_safe(result)
        self.assertEqual(self.cloud.calls, before)
        self.assertEqual(jobs.pending_effects(), [])
        with self.assertRaisesRegex(PermissionError, "^EXECUTION_BINDING_CHANGED$"):
            submit("after-retarget")
        write_private(state / BINDINGS, {"demo": binding})

        revoked = submit("revoked")
        write_private(grants, {"demo": ops[:-1]})
        before = list(self.cloud.calls)
        run_pending(jobs, workspace_backend=backend)
        self.assertEqual(jobs.evidence("operator", revoked)["state"], "BLOCKED")
        self.assertEqual(require_workspace_job(jobs, "operator", revoked, allow_execute=True)["profile"], "expo-test")
        self.assertEqual(self.cloud.calls, before)
        self.assertEqual(jobs.pending_effects(), [])
        with self.assertRaises(PermissionError):
            submit("after-revoke")


class ConnectionOnlyTests(unittest.TestCase):
    def test_connection_is_independent_of_resource_paths(self):
        from project_os_bridge.infisical import CONNECTION_FIELDS, validate_connection, connection_only
        data = {key: value for key, value in enrollment_policy().items() if key in CONNECTION_FIELDS}
        self.assertTrue(connection_only(data))
        self.assertEqual(validate_connection(data), data)
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            write_private(root / BINDINGS, {ENROLLMENT: data})
            bindings = InfisicalBindings(root, {})
            self.assertIsNone(bindings.enrollment_policy("demo"))
            self.assertEqual(bindings.enrollment, data)

    def test_different_connection_does_not_reuse_binding(self):
        from project_os_bridge.infisical import CONNECTION_FIELDS, PROJECT_ENROLLMENT
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            scope = enrollment_policy()
            connection = {key: value for key, value in scope.items() if key in CONNECTION_FIELDS}
            connection["reader"] = "different-identity"
            scope["repository_id"] = 123
            write_private(root / BINDINGS, {ENROLLMENT: connection, PROJECT_ENROLLMENT: {"demo": scope}})
            bindings = InfisicalBindings(root, {})
            with self.assertRaisesRegex(InfisicalError, "INFISICAL_IDENTITY_CHANGED"):
                bindings.enrollment_policy("demo")


class ProductionEnvironmentTests(unittest.TestCase):
    def test_production_requires_the_same_resource_and_use_grants(self):
        binding = {**config(), "environment": "prod"}
        self.assertEqual(validate_binding(binding), binding)
        self.assertEqual(validate_enrollment({**enrollment_policy(), "environment": "prod"})["environment"], "prod")
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            enroll(root, binding)
            dormant = InfisicalBindings(root, {"demo": [READ]})
            with self.assertRaisesRegex(InfisicalError, "INFISICAL_DENIED"):
                dormant.job_values("demo", "expo-test", lambda: True)
            from project_os_bridge.infisical import resource_reader
            target = {"project_id": binding["project_id"], "environment": "prod", "path": binding["private_path"]}
            self.assertIsNone(resource_reader(root, target, approved_scopes=[]))
            self.assertIsNone(resource_reader(root, target, approved_scopes=[{**binding, "environment": "dev"}]))
            self.assertEqual(resource_reader(root, target, approved_scopes=[binding])["environment"], "prod")
