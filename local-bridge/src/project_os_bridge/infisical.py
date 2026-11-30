"""Scoped Infisical Cloud access for the supervised workspace."""
import hashlib
import json
import logging
import re
import threading
import time

import httpx

from .github_operational import _private_bytes, _unique_object
from .workspace_profiles import PROFILES

BINDINGS = "workspace-infisical.json"
USE = "infisical_use"
READ = "infisical_read"
ENROLL = "infisical_enroll"
CREATE = "infisical_create"
WRITE = "infisical_public_write"
OPS = frozenset({USE, READ, ENROLL, CREATE, WRITE})

HOSTS = {"us": "https://us.infisical.com", "eu": "https://eu.infisical.com"}
PROJECTS = "/api/v1/projects"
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


def validate_binding(data):
    if not isinstance(data, dict):
        raise ValueError("INFISICAL_BINDING_INVALID")
    required = {"region", "organization_id", "organization_slug", "reader", "environment", "profiles"}
    optional = {"public_path", "private_path", "public_keys", "writer", "creator", "project_id", "new_project"}
    if (not required <= set(data) <= required | optional
            or not isinstance(data["region"], str) or data["region"] not in HOSTS
            or not matches(UUID, data["organization_id"]) or not matches(SLUG, data["organization_slug"])
            or data["environment"] not in ("dev", "staging")
            or not all(matches(SLUG, data[key]) for key in ("reader", "writer", "creator") if key in data)
            or ("project_id" in data) == ("new_project" in data)):
        raise ValueError("INFISICAL_BINDING_INVALID")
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

    paths = [data[key] for key in ("public_path", "private_path") if key in data]
    if (any(not matches(FOLDER, path) or len(path) > 256 for path in paths)
            or len(set(paths)) != len(paths) or data.get("public_path") == "/"
            or not valid_names(data.get("public_keys", []), NAME)
            or (data.get("public_keys") and "public_path" not in data)):
        raise ValueError("INFISICAL_BINDING_INVALID")

    profiles = data["profiles"]
    if (not isinstance(profiles, dict)
            or ("writer" in data and not data.get("public_keys")
                and not PUBLIC_PROFILES.intersection(profiles))):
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
        config = self.config
        new = config.get("new_project")
        if new is None:
            body = self.request("GET", PROJECTS + "/" + config["project_id"], missing=missing)
        else:
            body = self.request("GET", PROJECTS + "/slug/" + new["slug"], missing=missing)
        if body is None:
            return None
        entry = body.get("project") if new is None else body
        if (not isinstance(entry, dict) or entry.get("type") != "secret-manager"
                or entry.get("orgId") != config["organization_id"]
                or not matches(UUID, entry.get("id"))):
            raise InfisicalError("INFISICAL_PROJECT_MISMATCH")
        if new is None:
            if entry["id"] != config["project_id"]:
                raise InfisicalError("INFISICAL_PROJECT_MISMATCH")
        elif (entry.get("slug") != new["slug"] or entry.get("name") != new["name"]
              or entry.get("description") != creation_description(new)):
            raise InfisicalError("INFISICAL_PROJECT_MISMATCH")
        environments = entry.get("environments")
        if (not isinstance(environments, list) or
                sum(isinstance(env, dict) and env.get("slug") == config["environment"]
                    for env in environments) != 1):
            raise InfisicalError("INFISICAL_ENVIRONMENT_UNAVAILABLE")
        return entry["id"]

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
        before = self.project(missing=True)
        if before is not None:
            return "present"
        try:
            reply = self.request("POST", PROJECTS, json={
                "projectName": new["name"], "slug": new["slug"],
                "projectDescription": creation_description(new), "type": "secret-manager",
            })
        except InfisicalError as exc:
            if exc.code not in RECONCILABLE:
                raise
            if self.project(missing=True) is not None:
                return "reconciled"
            raise InfisicalError("INFISICAL_CREATE_UNCONFIRMED") from None
        expected = reply.get("project")
        verified = self.project(missing=True)
        if not isinstance(expected, dict) or verified is None or expected.get("id") != verified:
            raise InfisicalError("INFISICAL_CREATE_UNCONFIRMED")
        return "created"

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


class InfisicalBindings:
    def __init__(self, root, initial_grants, *, transport=None):
        self.path = root / BINDINGS
        self.identities = root / "infisical-identities"
        self.transport = transport
        self.write_lock = threading.Lock()
        self.bindings = self.read()
        for project, data in self.bindings.items():
            validate_binding(data)
            if project not in initial_grants or (data["profiles"] and USE not in initial_grants[project]):
                raise ValueError("INFISICAL_BINDING_INVALID")

    def read(self):
        try:
            data = json.loads(_private_bytes(self.path, 65536), object_pairs_hook=_unique_object)
        except (OSError, ValueError, RecursionError):
            raise InfisicalError("INFISICAL_BINDING_UNAVAILABLE") from None
        if not isinstance(data, dict):
            raise InfisicalError("INFISICAL_BINDING_UNAVAILABLE")
        return data

    def profile_digest(self, project, profile):
        data = self.bindings.get(project)
        if data is None or profile not in data["profiles"]:
            return None
        return hashlib.sha256(json.dumps(data, sort_keys=True, separators=(",", ":")).encode()).hexdigest()

    def check_binding(self, project):
        if self.read().get(project) != self.bindings.get(project):
            raise InfisicalError("INFISICAL_BINDING_CHANGED")

    def access(self, project, check):
        data = self.bindings.get(project)
        if data is None:
            raise InfisicalError("INFISICAL_NOT_ENROLLED")

        def current():
            check()
            self.check_binding(project)

        current()
        return data, current

    def connection(self, data, current, role):
        if role not in data:
            raise InfisicalError("INFISICAL_IDENTITY_NOT_ENROLLED")
        return InfisicalClient(data, self.identities / (data[role] + ".json"), current, transport=self.transport)

    def job_values(self, project, profile, enabled, *, static_names=()):
        def check():
            if not enabled():
                raise InfisicalError("INFISICAL_AUTHORIZATION_REVOKED")

        data, current = self.access(project, check)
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

    def inspect(self, project, check, *, names=True):
        data, current = self.access(project, check)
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

    def create(self, project, check):
        with self.write_lock:
            data, current = self.access(project, check)
            if "new_project" not in data:
                raise InfisicalError("INFISICAL_CREATION_NOT_ENROLLED")
            with self.connection(data, current, "creator") as client:
                status = client.create_project()
            return {"project": project, "status": status}

    def write_public(self, project, name, value, check, *, profile=None):
        with self.write_lock:
            data, current = self.access(project, check)
            legacy = name in data.get("public_keys", [])
            permitted = (legacy if profile is None else
                         not legacy and profile in data["profiles"] and profile in PUBLIC_PROFILES
                         and matches(dynamic_name_pattern(profile), name))
            if not permitted or not public_value(value):
                raise InfisicalError("INFISICAL_PUBLIC_INPUT_DENIED")
            with self.connection(data, current, "writer") as client:
                status = client.set_public(client.project(), name, value, profile)
            return {"project": project, "status": status}
