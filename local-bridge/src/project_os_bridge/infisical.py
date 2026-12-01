"""Scoped Infisical Cloud access for the supervised workspace."""
import hashlib
import fcntl
import json
import logging
import os
import re
import stat
import tempfile
import threading
import time
import uuid
from contextlib import contextmanager
from pathlib import Path

import httpx

from .github_operational import _private_bytes, _unique_object
from .github_context import PROJECT
from .workos_auth import private_directory, private_file
from .workspace_profiles import PROFILES

BINDINGS = "workspace-infisical.json"
ENROLLMENT = "$enrollment"
PROJECT_ENROLLMENT = "$project_enrollment"
MAX_BINDINGS = 65536
USE = "infisical_use"
READ = "infisical_read"
ENROLL = "infisical_enroll"
CREATE = "infisical_create"
WRITE = "infisical_public_write"
OPS = frozenset({USE, READ, ENROLL, CREATE, WRITE})

HOSTS = {"us": "https://us.infisical.com", "eu": "https://eu.infisical.com"}
PROJECTS = "/api/v1/projects"
FOLDERS = "/api/v2/folders"
SECRETS = "/api/v4/secrets"
SLUG = re.compile(r"[a-z0-9][a-z0-9-]{0,63}")
UUID = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}")
NAME = re.compile(r"[A-Z_][A-Z0-9_]{0,79}")
VISIBLE_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_.-]{0,127}")
EXPO_NAME = re.compile(r"EXPO_PUBLIC_[A-Z0-9_]{1,64}")
FLUTTER_NAME = re.compile(r"FLUTTER_PUBLIC_[A-Z0-9_]{1,64}")
PRIVATE_NAME = re.compile(r"APP_[A-Z0-9_]{1,64}")
FOLDER = re.compile(r"/(?:[A-Za-z0-9_-]+(?:/[A-Za-z0-9_-]+)*)?")
PUBLIC_MARKER = {"key": "project-os-public", "value": "true", "isEncrypted": False}
PROFILE_METADATA = "project-os-profile"
PUBLIC_PROFILES = frozenset(name for name, profile in PROFILES.items() if profile.artifact_kind == "apk") | {"flutter-test"}
PROFILE_FOLDERS = {**dict.fromkeys(PUBLIC_PROFILES, "public_path"), "expo-test": "private_path"}
MAX_RESPONSE = 1024 * 1024
REQUEST_TIMEOUT = 12


class InfisicalError(ValueError):
    """Only fixed categories and a bounded provider retry interval cross the Bridge."""

    def __init__(self, code, *, retry_after=None):
        super().__init__(code)
        self.code = code
        self.retry_after = retry_after

    def evidence(self):
        result = {"reason": self.code}
        if self.retry_after is not None:
            result["retry_after_seconds"] = self.retry_after
        return result


def matches(pattern, value):
    return isinstance(value, str) and pattern.fullmatch(value) is not None


def public_value(value):
    return (isinstance(value, str) and len(value) <= 2048 and value == value.strip()
            and "${" not in value and all(ch.isprintable() for ch in value))


def valid_names(names, pattern):
    return (isinstance(names, list) and len(names) <= 32
            and all(matches(pattern, name) for name in names) and len(set(names)) == len(names))


SCOPE_FIELDS = frozenset({"region", "organization_id", "organization_slug", "reader", "environment"})
PATH_FIELDS = ("public_path", "private_path")
CONNECTION_FIELDS = SCOPE_FIELDS - {"environment"}


def connection_only(data):
    return isinstance(data, dict) and set(data) == CONNECTION_FIELDS


def validate_connection(data):
    if (not connection_only(data) or not isinstance(data["region"], str) or data["region"] not in HOSTS
            or not matches(UUID, data["organization_id"]) or not matches(SLUG, data["organization_slug"])
            or not matches(SLUG, data["reader"])):
        raise ValueError("INFISICAL_CONNECTION_INVALID")
    return data


def same_connection(connection, scope):
    # Existing technical policies remain readable; a new connection never
    # silently inherits authority from a different identity or organization.
    return not connection_only(connection) or all(scope.get(key) == connection[key] for key in CONNECTION_FIELDS)



def validate_scope(data):
    paths = [data[key] for key in PATH_FIELDS if key in data]
    if (not isinstance(data["region"], str) or data["region"] not in HOSTS
            or not matches(UUID, data["organization_id"]) or not matches(SLUG, data["organization_slug"])
            or data["environment"] not in ("dev", "staging", "prod")
            or not all(matches(SLUG, data[key]) for key in ("reader", "writer", "creator") if key in data)
            or any(not matches(FOLDER, path) or len(path) > 256 for path in paths)
            or len(set(paths)) != len(paths) or data.get("public_path") == "/"):
        raise ValueError("INFISICAL_BINDING_INVALID")


ENVIRONMENTS = frozenset({"dev", "staging", "prod"})
RESOURCE_FIELDS = CONNECTION_FIELDS | {"project_id", "repository_id"}


def environment_scopes(binding):
    if "environments" not in binding:
        return {binding["environment"]: binding}
    common = {key: binding[key] for key in RESOURCE_FIELDS}
    return {env: {**common, **scope, "environment": env}
            for env, scope in binding["environments"].items()}


def select_environment(binding, environment=None):
    scopes = environment_scopes(binding)
    if environment is None and len(scopes) == 1 and "environments" not in binding:
        return next(iter(scopes.values()))
    if environment not in scopes:
        raise InfisicalError("INFISICAL_ENVIRONMENT_REQUIRED" if environment is None
                             else "INFISICAL_ENVIRONMENT_UNAVAILABLE")
    return scopes[environment]


def scoped_binding(data):
    common = {key: data[key] for key in RESOURCE_FIELDS}
    scope = {key: value for key, value in data.items() if key not in RESOURCE_FIELDS | {"environment"}}
    return {**common, "environments": {data["environment"]: scope}}


def validate_binding(data):
    if isinstance(data, dict) and "environments" in data:
        scopes = data["environments"]
        if (set(data) != RESOURCE_FIELDS | {"environments"} or not isinstance(scopes, dict)
                or not scopes or not set(scopes) <= ENVIRONMENTS):
            raise ValueError("INFISICAL_BINDING_INVALID")
        for scope in scopes.values():
            if not isinstance(scope, dict) or set(scope) & (RESOURCE_FIELDS | {"environment", "environments", "new_project", "creator"}):
                raise ValueError("INFISICAL_BINDING_INVALID")
        for scope in environment_scopes(data).values():
            validate_binding(scope)
            validate_enrollment({key: value for key, value in scope.items()
                                 if key in SCOPE_FIELDS | set(PATH_FIELDS) | {"repository_id", "writer"}}
                                | {"creator": scope["reader"]}, scoped=True)
        return data
    required = SCOPE_FIELDS | {"profiles"}
    optional = {"public_path", "private_path", "public_keys", "writer", "creator", "project_id", "new_project",
                "repository_id"}
    if (not isinstance(data, dict) or not required <= set(data) <= required | optional
            or ("project_id" in data) == ("new_project" in data)):
        raise ValueError("INFISICAL_BINDING_INVALID")
    validate_scope(data)
    if "project_id" in data:
        if not matches(UUID, data["project_id"]) or "creator" in data:
            raise ValueError("INFISICAL_BINDING_INVALID")
    else:
        new = data["new_project"]
        if (not isinstance(new, dict) or set(new) != {"slug", "name", "registration"}
                or not matches(SLUG, new["slug"]) or len(new["slug"]) < 5
                or not public_value(new["name"]) or not 1 <= len(new["name"]) <= 64
                or not matches(UUID, new["registration"])):
            raise ValueError("INFISICAL_BINDING_INVALID")

    if (not valid_names(data.get("public_keys", []), NAME)
            or (data.get("public_keys") and "public_path" not in data)):
        raise ValueError("INFISICAL_BINDING_INVALID")

    profiles = data["profiles"]
    if (not isinstance(profiles, dict)
            or ("writer" in data and not data.get("public_keys")
                and not PUBLIC_PROFILES.intersection(profiles))):
        raise ValueError("INFISICAL_BINDING_INVALID")
    if "repository_id" in data and (type(data["repository_id"]) is not int
            or not 0 < data["repository_id"] <= 2**63 - 1):
        raise ValueError("INFISICAL_BINDING_INVALID")
    for profile, keys in profiles.items():
        if (profile == "expo-test" and "private_path" in data
                and valid_names(keys, PRIVATE_NAME) and not set(keys).intersection(data.get("public_keys", []))):
            continue
        pattern = EXPO_NAME if profile.startswith("expo-") else NAME
        if (profile not in PUBLIC_PROFILES or "public_path" not in data
                or not valid_names(keys, pattern)
                or not set(keys) <= set(data.get("public_keys", []))):
            raise ValueError("INFISICAL_BINDING_INVALID")
    return data


def reservation(organization_id, repository_id):
    marker = uuid.uuid5(uuid.UUID(organization_id), f"project-os-dev-qa:{repository_id}")
    return {"slug": "project-os-" + marker.hex, "registration": str(marker)}


def validate_enrollment(data, *, scoped=False):
    # A new local reservation specifies paths, not an execution environment.
    if scoped and isinstance(data, dict) and "environment" not in data:
        validate_enrollment({**data, "environment": "dev"}, scoped=True)
        return data
    required = SCOPE_FIELDS | {"creator"}
    paths = set(PATH_FIELDS)
    optional = paths | {"writer"} | ({"repository_id"} if scoped else set())
    if (not isinstance(data, dict) or not required <= set(data) <= required | optional
            or ("repository_id" in data and (type(data["repository_id"]) is not int
                                              or not 0 < data["repository_id"] <= 2**63 - 1))
            or not paths.intersection(data) or ("writer" in data and "public_path" not in data)
            or any(data[key] == "/" for key in paths.intersection(data))):
        raise ValueError("INFISICAL_ENROLLMENT_POLICY_INVALID")
    validate_scope(data)
    public, private = data.get("public_path"), data.get("private_path")
    if public and private:
        public, private = public.casefold() + "/", private.casefold() + "/"
        if public.startswith(private) or private.startswith(public):
            raise ValueError("INFISICAL_ENROLLMENT_POLICY_INVALID")
    return data


def read_bindings(path, raw=None):
    data = json.loads(_private_bytes(path, MAX_BINDINGS) if raw is None else raw,
                      object_pairs_hook=_unique_object)
    if not isinstance(data, dict):
        raise ValueError("INFISICAL_BINDING_INVALID")
    return data


def reader_scopes(root):
    """Reuse configured reader identities, without treating a binding as a grant."""
    data = read_bindings(root / BINDINGS)
    scopes = []
    for name, binding in data.items():
        try:
            if name == ENROLLMENT:
                (validate_connection if connection_only(binding) else validate_enrollment)(binding)
            elif matches(PROJECT, name):
                validate_binding(binding)
                if "project_id" not in binding:
                    continue
            else:
                continue
        except (ValueError, TypeError, KeyError):
            continue
        if same_connection(data.get(ENROLLMENT), binding):
            scopes.append(binding)
    return scopes


def resource_reader(root, resource, *, approved_scopes=None):
    candidates = reader_scopes(root) if approved_scopes is None else approved_scopes
    scopes = [scope for binding in candidates
              for scope in (environment_scopes(binding).values() if "environments" in binding else [binding])
              if scope.get("environment") == resource["environment"]
              and resource["path"] in (scope.get(key) for key in PATH_FIELDS)
              and scope.get("project_id", resource["project_id"]) == resource["project_id"]]
    exact = [scope for scope in scopes if "project_id" in scope]
    configs = [{key: scope[key] for key in SCOPE_FIELDS} for scope in (exact or scopes)]
    if not configs or any(cfg != configs[0] for cfg in configs):
        return None
    return {**configs[0], "project_id": resource["project_id"], "private_path": resource["path"]}


def reader_credential(root, scope):
    return root / "infisical-identities" / (scope["reader"] + ".json")


def reader_available(root, scope):
    path = reader_credential(root, scope)
    try:
        private_directory(path.parent)
        return 0 < private_file(path).st_size <= 8192
    except (OSError, ValueError):
        return False


class InfisicalClient:
    def __init__(self, config, credential_path, check, *, transport=None):
        self.config = config
        self.credential_path = credential_path
        self.check = check
        self.token = None
        self.expires = 0
        # Keep transport logs at the same level as the existing Drive integration.
        logging.getLogger("httpx").setLevel(logging.WARNING)
        logging.getLogger("httpcore").setLevel(logging.WARNING)
        self.http = httpx.Client(base_url=HOSTS[config["region"]], transport=transport,
                                 trust_env=False, follow_redirects=False, timeout=REQUEST_TIMEOUT)

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.token = None
        self.http.close()

    def request(self, method, endpoint, *, authenticated=True, missing=False, **kwargs):
        self.check()
        if authenticated:
            if self.token is None:
                self.login()
            if time.monotonic() >= self.expires:
                raise InfisicalError("INFISICAL_TOKEN_EXPIRED")
        headers = {"Authorization": "Bearer " + self.token} if authenticated else None
        deadline = time.monotonic() + REQUEST_TIMEOUT
        try:
            with self.http.stream(method, endpoint, headers=headers, **kwargs) as response:
                code = response.status_code
                if code == 404 and missing:
                    self.check()
                    return None
                if code == 429:
                    hint = response.headers.get("retry-after", "")
                    seconds = int(hint) if re.fullmatch(r"[0-9]{1,5}", hint) else None
                    raise InfisicalError("INFISICAL_RATE_LIMIT", retry_after=seconds)
                if code not in (200, 201):
                    category = {400: "REJECTED", 401: "AUTH_REQUIRED", 403: "DENIED",
                                404: "NOT_FOUND", 409: "CONFLICT"}.get(
                                    code, "UNAVAILABLE" if code >= 500 else "INVALID_RESPONSE")
                    raise InfisicalError("INFISICAL_" + category)
                raw = bytearray()
                for chunk in response.iter_bytes():
                    if len(raw) + len(chunk) > MAX_RESPONSE or time.monotonic() >= deadline:
                        raise InfisicalError("INFISICAL_RESPONSE_LIMIT")
                    self.check()
                    raw.extend(chunk)
                self.check()
        except httpx.HTTPError:
            raise InfisicalError("INFISICAL_NETWORK") from None
        try:
            body = json.loads(raw, object_pairs_hook=_unique_object)
        except (ValueError, RecursionError):
            raise InfisicalError("INFISICAL_INVALID_RESPONSE") from None
        if not isinstance(body, dict):
            raise InfisicalError("INFISICAL_INVALID_RESPONSE")
        return body

    def login(self):
        try:
            credential = json.loads(_private_bytes(self.credential_path, 8192), object_pairs_hook=_unique_object)
            if (not isinstance(credential, dict) or set(credential) != {"clientId", "clientSecret"}
                    or not all(isinstance(v, str) and 0 < len(v) <= 2048 and v.isascii()
                               and all(32 < ord(ch) < 127 for ch in v) for v in credential.values())):
                raise ValueError()
        except (OSError, ValueError, RecursionError):
            raise InfisicalError("INFISICAL_CREDENTIAL_UNAVAILABLE") from None
        start = time.monotonic()
        body = self.request("POST", "/api/v1/auth/universal-auth/login", authenticated=False,
                            json={**credential, "organizationSlug": self.config["organization_slug"]})
        token, ttl = body.get("accessToken"), body.get("expiresIn")
        if (not isinstance(token, str) or len(token) > 8192
                or not re.fullmatch(r"[A-Za-z0-9._~+/=-]+", token)
                or type(ttl) not in (int, float) or not 0 < ttl <= 2**31 - 1
                or body.get("tokenType") != "Bearer"):
            raise InfisicalError("INFISICAL_INVALID_RESPONSE")
        self.token = token
        self.expires = start + ttl

    def project(self, *, missing=False):
        details = self.project_details(missing=missing)
        return details[0] if details is not None else None

    def discover_project(self, name):
        """Resolve exactly one accessible secret-manager project by native name or slug."""
        if not isinstance(name, str) or not 1 <= len(name) <= 128 or not name.isprintable() or name != name.strip():
            raise InfisicalError("INFISICAL_INVALID_RESPONSE")
        body = self.request("GET", PROJECTS, params={"type": "secret-manager", "includeRoles": "false"})
        projects = body.get("projects")
        if not isinstance(projects, list) or type(body.get("totalCount")) is not int or body["totalCount"] != len(projects):
            raise InfisicalError("INFISICAL_INVALID_RESPONSE")
        if any(not isinstance(entry, dict) for entry in projects):
            raise InfisicalError("INFISICAL_INVALID_RESPONSE")
        selected = [entry for entry in projects if name in (entry.get("name"), entry.get("slug"))]
        if not selected:
            raise InfisicalError("INFISICAL_NOT_FOUND")
        if len(selected) != 1:
            raise InfisicalError("INFISICAL_PROJECT_MISMATCH")
        entry = selected[0]
        if (entry.get("orgId") != self.config["organization_id"] or entry.get("type") != "secret-manager"
                or not matches(UUID, entry.get("id"))):
            raise InfisicalError("INFISICAL_PROJECT_MISMATCH")
        return entry["id"]

    def project_metadata(self, *, missing=False, project_id=None):
        """Validate project identity without requiring an environment or secret scope."""
        config = self.config
        new = config.get("new_project")
        project_id = config.get("project_id", project_id)
        if project_id is not None:
            body = self.request("GET", PROJECTS + "/" + project_id, missing=missing)
        else:
            body = self.request("GET", PROJECTS + "/slug/" + new["slug"], missing=missing)
        if body is None:
            return None
        entry = body.get("project") if project_id is not None else body
        if (not isinstance(entry, dict) or entry.get("type") != "secret-manager"
                or entry.get("orgId") != config["organization_id"]
                or not matches(UUID, entry.get("id"))):
            raise InfisicalError("INFISICAL_PROJECT_MISMATCH")
        if project_id is not None and entry["id"] != project_id:
            raise InfisicalError("INFISICAL_PROJECT_MISMATCH")
        # Slug and registration description reconcile pending creation only.
        # Once enrolled, the stored project ID, organization and type identify the
        # remote resource; editable display metadata is not an authority check.
        if new is not None and (entry.get("slug") != new["slug"]
                                or entry.get("description") != creation_description(new)
                                or ("repository_id" not in config and entry.get("name") != new["name"])):
            raise InfisicalError("INFISICAL_PROJECT_MISMATCH")
        return entry

    def project_details(self, *, missing=False, project_id=None):
        entry = self.project_metadata(missing=missing, project_id=project_id)
        if entry is None:
            return None
        config = self.config
        environments = entry.get("environments")
        if not isinstance(environments, list):
            raise InfisicalError("INFISICAL_ENVIRONMENT_UNAVAILABLE")
        selected = [env for env in environments
                    if isinstance(env, dict) and env.get("slug") == config["environment"]]
        if len(selected) != 1:
            raise InfisicalError("INFISICAL_ENVIRONMENT_UNAVAILABLE")
        return entry["id"], selected[0].get("id")

    def folder(self, scope, name, env_id, parent_id):
        entries = self.request("GET", FOLDERS, params={**scope, "recursive": "false"}).get("folders")
        if not isinstance(entries, list):
            raise InfisicalError("INFISICAL_FOLDER_SCOPE_MISMATCH")
        matching, ids, parents = [], set(), set()
        for item in entries:
            if (not isinstance(item, dict) or item.get("envId") != env_id
                    or not matches(UUID, item.get("id")) or not matches(UUID, item.get("parentId"))
                    or not isinstance(item.get("name"), str) or item["id"] in ids
                    or (parent_id is not None and item["parentId"] != parent_id)):
                raise InfisicalError("INFISICAL_FOLDER_SCOPE_MISMATCH")
            ids.add(item["id"])
            parents.add(item["parentId"])
            if item["name"].casefold() == name.casefold():
                matching.append(item)
        if len(parents) > 1 or len(matching) > 1 or (matching and matching[0]["name"] != name):
            raise InfisicalError("INFISICAL_FOLDER_SCOPE_MISMATCH")
        if matching:
            item = matching[0]
            if item.get("isReserved", False) is not False:
                raise InfisicalError("INFISICAL_FOLDER_SCOPE_MISMATCH")
            return (item["id"], item["parentId"]), item["parentId"]
        return None, next(iter(parents), parent_id)

    def verify_folders(self, project_details, *, create=False):
        project_id, env_id = project_details
        if not matches(UUID, env_id):
            raise InfisicalError("INFISICAL_ENVIRONMENT_UNAVAILABLE")
        for key in PATH_FIELDS:
            if key not in self.config:
                continue
            parent, parent_id = "/", None
            for name in self.config[key][1:].split("/"):
                scope = {"projectId": project_id, "environment": self.config["environment"], "path": parent}
                found, parent_id = self.folder(scope, name, env_id, parent_id)
                if found is None:
                    if not create:
                        raise InfisicalError("INFISICAL_FOLDER_UNAVAILABLE")
                    found = self.create_folder(scope, name, env_id, parent_id)
                parent, parent_id = parent.rstrip("/") + "/" + name, found[0]

    def create_folder(self, scope, name, env_id, parent_id):
        try:
            reply = self.request("POST", FOLDERS, json={**scope, "name": name})
        except InfisicalError as exc:
            if exc.code not in RECONCILABLE:
                raise
            verified, _ = self.folder(scope, name, env_id, parent_id)
            if verified is not None:
                return verified
            raise InfisicalError("INFISICAL_FOLDER_CREATE_UNCONFIRMED") from None
        verified, _ = self.folder(scope, name, env_id, parent_id)
        expected = reply.get("folder")
        if (verified is None or not isinstance(expected, dict) or expected.get("envId") != env_id
                or expected.get("name") != name or (expected.get("id"), expected.get("parentId")) != verified):
            raise InfisicalError("INFISICAL_FOLDER_CREATE_UNCONFIRMED")
        return verified

    def scope(self, project_id, path):
        return {"projectId": project_id, "environment": self.config["environment"], "secretPath": path}

    def secrets(self, project_id, path, *, values=False):
        data = self.request("GET", SECRETS, params={
            **self.scope(project_id, path), "viewSecretValue": "true" if values else "false",
            "includeImports": "false", "expandSecretReferences": "false",
            "includePersonalOverrides": "false", "recursive": "false"})
        entries = data.get("secrets")
        if not isinstance(entries, list) or data.get("imports"):
            raise InfisicalError("INFISICAL_INVALID_RESPONSE")
        result = {}
        for item in entries:
            if not self.secret_in_scope(item, project_id, path):
                raise InfisicalError("INFISICAL_INVALID_RESPONSE")
            name = item.get("secretKey")
            if not isinstance(name, str) or name in result:
                raise InfisicalError("INFISICAL_INVALID_RESPONSE")
            result[name] = item
        return result

    def secret_in_scope(self, item, project_id, path):
        return (isinstance(item, dict) and item.get("workspace") == project_id
                and item.get("environment") == self.config["environment"]
                and item.get("type") == "shared" and item.get("secretPath", path) == path)

    def create_project(self):
        new = self.config["new_project"]
        identity = self.request("GET", "/api/v1/identities/details").get("identityDetails")
        org = identity.get("organization") if isinstance(identity, dict) else None
        if (not isinstance(org, dict) or org.get("id") != self.config["organization_id"]
                or org.get("slug") != self.config["organization_slug"]):
            raise InfisicalError("INFISICAL_ORGANIZATION_MISMATCH")
        before = self.project_details(missing=True)
        if before is not None:
            return "present", before
        try:
            reply = self.request("POST", PROJECTS, json={
                "projectName": new["name"], "slug": new["slug"],
                "projectDescription": creation_description(new), "type": "secret-manager",
            })
        except InfisicalError as exc:
            if exc.code not in RECONCILABLE:
                raise
            verified = self.project_details(missing=True)
            if verified is not None:
                return "reconciled", verified
            raise InfisicalError("INFISICAL_CREATE_UNCONFIRMED") from None
        expected = reply.get("project")
        verified = self.project_details(missing=True)
        if not isinstance(expected, dict) or verified is None or expected.get("id") != verified[0]:
            raise InfisicalError("INFISICAL_CREATE_UNCONFIRMED")
        return "created", verified

    def public_entry(self, project_id, path, name, profile, *, values=False):
        data = self.request("GET", SECRETS + "/" + name, missing=True, params={
            **self.scope(project_id, path), "viewSecretValue": "true" if values else "false",
            "expandSecretReferences": "false", "includeImports": "false", "type": "shared"})
        if data is None:
            return None
        item = data.get("secret")
        if (not self.secret_in_scope(item, project_id, path) or item.get("secretKey") != name
                or not matches(UUID, item.get("id")) or not explicitly_public(item)):
            raise InfisicalError("INFISICAL_PUBLIC_CLASSIFICATION_REQUIRED")
        fields = metadata_fields(item, PROFILE_METADATA)
        classified = not fields if profile is None else matches_marker(fields, profile_marker(profile))
        if not classified:
            raise InfisicalError("INFISICAL_PUBLIC_CLASSIFICATION_REQUIRED")
        return item

    def set_public(self, project_id, name, value, profile):
        path = self.config["public_path"]
        entry = self.public_entry(project_id, path, name, profile)
        previous = entry["id"] if entry is not None else None
        if previous is not None:
            found = self.public_entry(project_id, path, name, profile, values=True)
            if (found is None or found["id"] != previous or found.get("version") != entry.get("version")
                    or found.get("secretValueHidden") is not False):
                raise InfisicalError("INFISICAL_PUBLIC_CHANGED")
            if found.get("secretValue") == value:
                return "present"
            if profile is not None:
                raise InfisicalError("INFISICAL_PUBLIC_UPDATE_REQUIRES_DASHBOARD")

        method = "POST" if previous is None else "PATCH"
        payload = {**self.scope(project_id, path), "type": "shared", "secretValue": value}
        if method == "POST":
            payload["secretMetadata"] = [PUBLIC_MARKER]
            if profile is not None:
                payload["secretMetadata"].append(profile_marker(profile))
        try:
            reply = self.request(method, SECRETS + "/" + name, json=payload)
            changed = reply.get("secret")
            if not isinstance(changed, dict) or not matches(UUID, changed.get("id")):
                raise InfisicalError("INFISICAL_WRITE_UNCONFIRMED")
            if previous is not None and changed["id"] != previous:
                raise InfisicalError("INFISICAL_PUBLIC_CHANGED")
        except InfisicalError as exc:
            if exc.code not in RECONCILABLE:
                raise
            changed = None
        confirmed = None
        expected = previous or (changed["id"] if changed is not None else None)
        if profile is not None or (method == "POST" and changed is None):
            # Reconcile a create collision without requesting the value of an unclassified entry.
            confirmed = self.public_entry(project_id, path, name, profile)
            if confirmed is None or (expected is not None and confirmed["id"] != expected):
                raise InfisicalError("INFISICAL_WRITE_UNCONFIRMED")
            expected = confirmed["id"]
        verified = self.public_entry(project_id, path, name, profile, values=True)
        if (verified is None or (expected is not None and verified["id"] != expected)
                or (confirmed is not None and verified.get("version") != confirmed.get("version"))
                or verified.get("secretValueHidden") is not False or verified.get("secretValue") != value):
            raise InfisicalError("INFISICAL_WRITE_UNCONFIRMED")
        return "reconciled" if changed is None else ("created" if method == "POST" else "updated")


RECONCILABLE = frozenset({"INFISICAL_REJECTED", "INFISICAL_CONFLICT", "INFISICAL_NETWORK",
                          "INFISICAL_UNAVAILABLE", "INFISICAL_INVALID_RESPONSE", "INFISICAL_RESPONSE_LIMIT",
                          "INFISICAL_WRITE_UNCONFIRMED"})


def creation_description(new):
    return "Project OS dev/QA enrollment " + new["registration"]


def metadata_fields(item, key):
    metadata = item.get("secretMetadata")
    if not isinstance(metadata, list):
        return []
    return [field for field in metadata if isinstance(field, dict) and field.get("key") == key]


def explicitly_public(item):
    return matches_marker(metadata_fields(item, PUBLIC_MARKER["key"]), PUBLIC_MARKER)


def matches_marker(fields, marker):
    return fields == [marker] and fields[0]["isEncrypted"] is False


def profile_marker(profile):
    return {"key": PROFILE_METADATA, "value": profile, "isEncrypted": False}


def dynamic_name_pattern(profile):
    if profile == "expo-test":
        return PRIVATE_NAME
    return EXPO_NAME if profile.startswith("expo-") else FLUTTER_NAME


def selected_entries(data, profile, entries, static_names):
    required = data["profiles"][profile]
    public = profile in PUBLIC_PROFILES
    selected = {}
    for name in required:
        if name not in entries:
            raise InfisicalError("INFISICAL_REQUIRED_CONFIG_UNAVAILABLE")
        item = entries[name]
        if metadata_fields(item, PROFILE_METADATA):
            raise InfisicalError("INFISICAL_CONFIG_COLLISION")
        if public and not explicitly_public(item):
            raise InfisicalError("INFISICAL_PUBLIC_CLASSIFICATION_REQUIRED")
        selected[name] = item

    for name, item in sorted(entries.items()):
        fields = metadata_fields(item, PROFILE_METADATA)
        if not any(field.get("value") == profile for field in fields):
            continue
        if not matches_marker(fields, profile_marker(profile)) or not matches(dynamic_name_pattern(profile), name):
            raise InfisicalError("INFISICAL_PROFILE_CLASSIFICATION_INVALID")
        if name in data.get("public_keys", []) or name in static_names:
            raise InfisicalError("INFISICAL_CONFIG_COLLISION")
        if public and not explicitly_public(item):
            raise InfisicalError("INFISICAL_PUBLIC_CLASSIFICATION_REQUIRED")
        if not public and metadata_fields(item, PUBLIC_MARKER["key"]):
            raise InfisicalError("INFISICAL_PROFILE_CLASSIFICATION_INVALID")
        selected[name] = item
    return selected


@contextmanager
def binding_write_lock(directory):
    """Serialize the existing binding file across the local setup and Bridge processes."""
    private_directory(directory)
    fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield
    finally:
        os.close(fd)


class InfisicalBindings:
    def __init__(self, root, initial_grants, *, entries=None, transport=None, allow_missing=False,
                 live_entry=None, write_lock=None):
        self.path = root / BINDINGS
        self.identities = root / "infisical-identities"
        self.transport = transport
        self.write_lock = write_lock if write_lock is not None else threading.Lock()
        self.entries = entries
        self.live_entry = live_entry
        self.allow_missing = allow_missing
        self.use_projects = frozenset(project for project, ops in initial_grants.items() if USE in ops)
        self.write_projects = frozenset(project for project, ops in initial_grants.items() if WRITE in ops)
        self.bindings = self.read()
        self.enrollment = self.bindings.pop(ENROLLMENT, None)
        if self.enrollment is not None:
            (validate_connection if connection_only(self.enrollment) else validate_enrollment)(self.enrollment)
        self.project_enrollment = self.bindings.pop(PROJECT_ENROLLMENT, {})
        if (not isinstance(self.project_enrollment, dict)
                or any(not PROJECT.fullmatch(alias) for alias in self.project_enrollment)):
            raise ValueError("INFISICAL_ENROLLMENT_POLICY_INVALID")
        for policy in self.project_enrollment.values():
            validate_enrollment(policy, scoped=True)
        for project, data in self.bindings.items():
            validate_binding(data)
        # The instance snapshots configuration for one operation. Before each
        # provider request, check the binding, repository identity and live grants.

    def read(self, raw=None):
        try:
            return read_bindings(self.path, raw)
        except FileNotFoundError:
            if self.allow_missing and not os.path.lexists(self.path):
                return {}
            raise InfisicalError("INFISICAL_BINDING_UNAVAILABLE") from None
        except (OSError, ValueError, RecursionError):
            raise InfisicalError("INFISICAL_BINDING_UNAVAILABLE") from None

    def has_profile(self, project, profile):
        data = self.bindings.get(project)
        return data is not None and any(profile in scope["profiles"]
                                        for scope in environment_scopes(data).values())

    def profile_digest(self, project, profile, environment=None):
        data = self.bindings.get(project)
        if not self.has_profile(project, profile):
            if environment is not None:
                raise InfisicalError("INFISICAL_PROFILE_UNAVAILABLE")
            return None
        scope = select_environment(data, environment)
        if profile not in scope["profiles"]:
            raise InfisicalError("INFISICAL_PROFILE_UNAVAILABLE")
        # Keep historical single-environment identity unchanged. New bindings
        # bind both the selected scope and the current complete authorization.
        payload = data
        if "environments" in data:
            payload = [data, scope["environment"], self.credential_revision(scope)]
        return hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()).hexdigest()

    def credential_revision(self, scope):
        try:
            credential = reader_credential(self.path.parent, scope)
            private_directory(credential.parent)
            info = private_file(credential)
            if not 0 < info.st_size <= 8192:
                raise ValueError("INFISICAL_CREDENTIAL_UNAVAILABLE")
            return [info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns]
        except (OSError, ValueError):
            raise InfisicalError("INFISICAL_CREDENTIAL_UNAVAILABLE") from None

    def check_binding(self, project):
        binding = self.bindings.get(project)
        live = self.read()
        if (live.get(project) != binding or live.get(ENROLLMENT) != self.enrollment
                or (binding is not None and not same_connection(self.enrollment, binding))):
            raise InfisicalError("INFISICAL_BINDING_CHANGED")
        if binding is not None and (self.entries is not None or "repository_id" in binding):
            entry = (self.entries or {}).get(project)
            if (entry is None or binding.get("repository_id") != entry["repository_id"]
                    or (self.live_entry is not None and self.live_entry(project, verify=True) != entry)):
                raise InfisicalError("INFISICAL_BINDING_CHANGED")

    def access(self, project, check, *, environment=None):
        data = self.bindings.get(project)
        if data is None:
            raise InfisicalError("INFISICAL_NOT_ENROLLED")

        def current():
            check()
            self.check_binding(project)

        current()
        return select_environment(data, environment), current

    def connection(self, data, current, role):
        if role not in data:
            raise InfisicalError("INFISICAL_IDENTITY_NOT_ENROLLED")
        if not same_connection(self.enrollment, data) or (connection_only(self.enrollment) and data[role] != self.enrollment["reader"]):
            raise InfisicalError("INFISICAL_IDENTITY_CHANGED")
        credential = self.identities / (data[role] + ".json")
        try:
            original = _private_bytes(credential, 8192)
        except (OSError, ValueError):
            raise InfisicalError("INFISICAL_CREDENTIAL_UNAVAILABLE") from None

        def check():
            current()
            try:
                observed = _private_bytes(credential, 8192)
            except (OSError, ValueError):
                raise InfisicalError("INFISICAL_CREDENTIAL_UNAVAILABLE") from None
            if observed != original:
                raise InfisicalError("INFISICAL_CREDENTIAL_CHANGED")

        return InfisicalClient(data, credential, check, transport=self.transport)

    def enrollment_policy(self, project):
        if project not in self.project_enrollment:
            return None if connection_only(self.enrollment) else self.enrollment
        policy = self.project_enrollment[project]
        if not same_connection(self.enrollment, policy):
            raise InfisicalError("INFISICAL_IDENTITY_CHANGED")
        if self.entries is not None:
            entry = self.entries.get(project)
            repo_id = policy.get("repository_id", self.bindings.get(project, {}).get("repository_id"))
            if entry is None or repo_id != entry["repository_id"]:
                raise InfisicalError("INFISICAL_BINDING_CHANGED")
        return policy

    def approved_reservation(self, project, check, scope, environment=None):
        policy = self.enrollment_policy(project)
        if policy is None or scope is None:
            raise InfisicalError("INFISICAL_NOT_ENROLLED")
        existing = self.bindings.get(project)
        if environment is None:
            if existing is not None and "environments" in existing:
                raise InfisicalError("INFISICAL_ENVIRONMENT_REQUIRED")
            environment = policy.get("environment")
        if environment not in ENVIRONMENTS or ("environment" in policy and policy["environment"] != environment):
            raise InfisicalError("INFISICAL_ENVIRONMENT_REQUIRED")
        if existing is not None:
            self.check_binding(project)
        previous_scope = environment_scopes(existing).get(environment) if existing is not None else None
        eligible = {profile for profile, key in PROFILE_FOLDERS.items() if key in policy}
        check()
        repository_id, profiles = scope(eligible, verify=True)
        if not profiles:
            raise InfisicalError("INFISICAL_PROFILE_UNAVAILABLE")
        paths = {PROFILE_FOLDERS[profile] for profile in profiles}
        data = {key: value for key, value in policy.items() if key not in PATH_FIELDS or key in paths}
        if "public_path" not in data or project not in self.write_projects:
            data.pop("writer", None)
        data["profiles"] = {profile: [] for profile in sorted(profiles)}
        if previous_scope is not None:
            # Existing paths, static names and writer authority are not replaced
            # by defaults or by the currently enabled subset of profiles.
            for key in (*PATH_FIELDS, "public_keys", "writer"):
                if key in previous_scope:
                    data[key] = previous_scope[key]
            data["profiles"].update(previous_scope["profiles"])
        data["environment"] = environment
        validate_enrollment({key: value for key, value in data.items()
                             if key in SCOPE_FIELDS | set(PATH_FIELDS) | {"repository_id", "writer", "creator"}},
                            scoped=True)
        entry = (self.entries or {}).get(project, {})
        repository = entry.get("repository")
        if (entry.get("repository_id") != repository_id or not isinstance(repository, str)
                or not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repository)):
            raise InfisicalError("INFISICAL_PROJECT_MISMATCH")
        # Use the verified repository name, not the caller's alias; keep the existing
        # 64-character display-name limit without changing the stable slug or marker.
        data["repository_id"] = repository_id
        if existing is None:
            data["new_project"] = {**reservation(policy["organization_id"], repository_id),
                                   "name": repository.rsplit("/", 1)[1][:61] + " QA"}
        else:
            if existing.get("repository_id") != repository_id or "project_id" not in existing:
                raise InfisicalError("INFISICAL_PROJECT_MISMATCH")
            data["project_id"] = existing["project_id"]

        credential = self.credential_revision(data)

        def current(*, verify=False):
            check()
            if self.credential_revision(data) != credential:
                raise InfisicalError("INFISICAL_CREDENTIAL_CHANGED")
            live = self.read()
            scoped = live.get(PROJECT_ENROLLMENT, {})
            if (not isinstance(scoped, dict) or live.get(ENROLLMENT) != self.enrollment
                    or scoped.get(project, live.get(ENROLLMENT)) != policy or live.get(project) != existing):
                raise InfisicalError("INFISICAL_BINDING_CHANGED")
            if scope(eligible, verify=verify) != (repository_id, profiles):
                raise InfisicalError("INFISICAL_AUTHORIZATION_REVOKED")

        current()
        return data, repository_id, current

    def activate(self, project, binding, current, *, mark=None):
        with binding_write_lock(self.path.parent):
            self._activate(project, binding, current, mark=mark)

    def _activate(self, project, binding, current, *, mark=None):
        # The same-directory atomic replacement used for supervised enrollment.
        # One Bridge serializes its writes. Recheck the owner-private file before
        # replacing it so changes seen during the request are preserved.
        temporary = None
        try:
            original = _private_bytes(self.path, MAX_BINDINGS)
            mode = stat.S_IMODE(private_file(self.path).st_mode)
            previous = self.bindings.get(project)
            updated = {**self.read(original), project: binding}
            payload = (json.dumps(updated, indent=2) + "\n").encode()
            if len(payload) > MAX_BINDINGS:
                raise InfisicalError("INFISICAL_BINDING_CAPACITY")
            with tempfile.NamedTemporaryFile(dir=self.path.parent, prefix=".infisical-", delete=False) as stream:
                temporary = Path(stream.name)
                os.fchmod(stream.fileno(), mode)
                stream.write(payload)
                stream.flush()
                os.fsync(stream.fileno())
            current(verify=True)
            if _private_bytes(self.path, MAX_BINDINGS) != original or self.read(original).get(project) != previous:
                raise InfisicalError("INFISICAL_BINDING_CHANGED")
            if mark is not None:
                mark(binding, "pending")
            os.replace(temporary, self.path)
            temporary = None
            self.bindings[project] = binding
            fd = os.open(self.path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
            if mark is not None:
                if _private_bytes(self.path, MAX_BINDINGS) != payload:
                    raise InfisicalError("INFISICAL_BINDING_CHANGED")
                mark(binding, "verified")
        except (InfisicalError, PermissionError):
            raise
        except (OSError, ValueError):
            raise InfisicalError("INFISICAL_ENROLLMENT_UNCONFIRMED") from None
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)

    def job_values(self, project, profile, enabled, *, static_names=(), environment=None):
        if project not in self.use_projects:
            raise InfisicalError("INFISICAL_DENIED")

        def check():
            if not enabled():
                raise InfisicalError("INFISICAL_AUTHORIZATION_REVOKED")

        data, current = self.access(project, check, environment=environment)
        if profile not in data["profiles"]:
            raise InfisicalError("INFISICAL_PROFILE_UNAVAILABLE")
        public = profile in PUBLIC_PROFILES
        path = data["public_path" if public else "private_path"]
        with self.connection(data, current, "reader") as client:
            project_id = client.project()
            entries = selected_entries(data, profile, client.secrets(project_id, path, values=True), static_names)
            # Recheck the authorization metadata and revision of the one in-memory value snapshot.
            confirmed = selected_entries(data, profile, client.secrets(project_id, path), static_names)
            if entries.keys() != confirmed.keys():
                raise InfisicalError("INFISICAL_CONFIG_CHANGED")
            for name, item in entries.items():
                other = confirmed[name]
                version = item.get("version")
                if (not matches(UUID, item.get("id")) or item["id"] != other.get("id")
                        or type(version) is not int or type(other.get("version")) is not int
                        or version != other["version"]):
                    raise InfisicalError("INFISICAL_CONFIG_CHANGED")
        values = {}
        for name, item in entries.items():
            if item.get("secretValueHidden") is not False:
                raise InfisicalError("INFISICAL_REQUIRED_CONFIG_UNAVAILABLE")
            value = item.get("secretValue")
            if public:
                if not public_value(value):
                    raise InfisicalError("INFISICAL_PUBLIC_CLASSIFICATION_REQUIRED")
            elif (not isinstance(value, str) or not value or len(value) > 16384
                  or "\0" in value or "${" in value or re.search(r"[\ud800-\udfff]", value)
                  or len(value.encode("utf-8")) > 16384):
                raise InfisicalError("INFISICAL_REQUIRED_CONFIG_INVALID")
            values[name] = value
        current()
        return values

    def inspect(self, project, check, *, names=True, environment=None):
        data, current = self.access(project, check, environment=environment)
        with self.connection(data, current, "reader") as client:
            project_id = client.project()
            result = {"project": project, "environment": data["environment"], "status": "verified"}
            for kind in ("public", "private"):
                path = data.get(kind + "_path")
                if path is not None:
                    entries = client.secrets(project_id, path)
                    if names:
                        result[kind + "_names"] = sorted(name for name in entries if matches(VISIBLE_NAME, name))
        return result

    def enroll(self, project, check, *, scope=None, mark=None, environment=None):
        with self.write_lock:
            previous = self.bindings.get(project)
            policy = self.enrollment_policy(project)
            if previous is not None and (policy is None or scope is None or "new_project" in previous):
                return self.inspect(project, check, names=False, environment=environment)
            data, repo_id, current = self.approved_reservation(project, check, scope, environment)
            with self.connection(data, current, "reader") as client:
                details = client.project_details()
                client.verify_folders(details)
                for key in PATH_FIELDS:
                    if key in data:
                        client.secrets(details[0], data[key])
                if client.project_details(project_id=details[0]) != details:
                    raise InfisicalError("INFISICAL_PROJECT_MISMATCH")
                client.check()
            binding = {key: value for key, value in data.items() if key not in {"creator", "new_project"}}
            binding.update(project_id=details[0], repository_id=repo_id)
            if previous is None:
                if environment is not None or "environment" not in policy:
                    binding = scoped_binding(binding)
            elif "environments" in previous or data["environment"] != previous["environment"]:
                binding = scoped_binding(binding)
                old = previous if "environments" in previous else scoped_binding(previous)
                if any(old[key] != binding[key] for key in RESOURCE_FIELDS):
                    raise InfisicalError("INFISICAL_PROJECT_MISMATCH")
                binding["environments"] = {**old["environments"], **binding["environments"]}
            validate_binding(binding)
            if binding != previous:
                self.activate(project, binding, current, mark=mark)
            else:
                current(verify=True)
            return {"project": project, "environment": data["environment"], "status": "verified"}

    def create(self, project, check, *, scope=None, environment=None):
        with self.write_lock:
            previous = self.bindings.get(project)
            policy = self.enrollment_policy(project)
            if previous is None or (policy is not None and scope is not None and "new_project" not in previous):
                data, _, current = self.approved_reservation(project, check, scope, environment)
                if data["environment"] == "prod":
                    raise InfisicalError("INFISICAL_PRODUCTION_CREATE_DENIED")
                with self.connection(data, current, "creator") as client:
                    if previous is None:
                        status, details = client.create_project()
                    else:
                        status, details = "present", client.project_details()
                    client.verify_folders(details, create=True)
                    if client.project_details() != details:
                        raise InfisicalError("INFISICAL_PROJECT_MISMATCH")
                return {"project": project, "status": status}
            data, current = self.access(project, check, environment=environment)
            if "repository_id" in data and "project_id" in data:
                with self.connection(data, current, "reader") as client:
                    client.verify_folders(client.project_details())
                return {"project": project, "status": "present"}
            if "new_project" not in data:
                raise InfisicalError("INFISICAL_CREATION_NOT_ENROLLED")
            if data["environment"] == "prod":
                raise InfisicalError("INFISICAL_PRODUCTION_CREATE_DENIED")
            with self.connection(data, current, "creator") as client:
                status, _ = client.create_project()
            return {"project": project, "status": status}

    def write_public(self, project, name, value, check, *, profile=None, environment=None):
        with self.write_lock:
            data, current = self.access(project, check, environment=environment)
            legacy = name in data.get("public_keys", [])
            permitted = (legacy if profile is None else
                         not legacy and profile in data["profiles"] and profile in PUBLIC_PROFILES
                         and matches(dynamic_name_pattern(profile), name))
            if not permitted or not public_value(value):
                raise InfisicalError("INFISICAL_PUBLIC_INPUT_DENIED")
            with self.connection(data, current, "writer") as client:
                status = client.set_public(client.project(), name, value, profile)
            return {"project": project, "status": status}
