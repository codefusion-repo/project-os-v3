"""Private registry, local prompts, rotation and rollback with disposable accounts."""
from contextlib import redirect_stdout
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from project_os_bridge import maintenance, operators, tunnels
from project_os_bridge.service_setup import write_new
from project_os_bridge.workos_auth import load_config


class MultiTunnelTests(unittest.TestCase):
    primary = "https://api.openai.com/v1/mcp/primary"
    second = primary + "_two"
    third = primary + "_three"
    issuer = "https://fixture.authkit.app"
    subject = "user_alfa"
    other = issuer, "user_beta"
    key = "synthetic-secondary"

    def setUp(self):
        home = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(patch.object(Path, "home", return_value=home))
        self.project = home / "example"
        (self.project / ".git").mkdir(parents=True)
        self.root = home / ".instance"
        self.service, self.state = self.root / "service", self.root / "state"
        self.root.mkdir(mode=0o700)
        self.state.mkdir(mode=0o700)
        self.service.mkdir(mode=0o700)
        self.registry = self.service / "tunnels.json"
        self.config = self.root / "oauth.json"
        maintenance.save(self.config, dict(resource=self.primary, issuer=self.issuer, subject=self.subject))
        write_new(self.service / "runtime-key", b"synthetic-primary")
        write_new(self.state / "allow-browser", b"")
        self.admin = Mock(root=self.root, state=self.state)
        self.enterContext(patch.object(tunnels, "quiescent"))
        self.enterContext(patch.object(tunnels, "_local_terminal"))

    def owner(self):
        return load_config(self.config, self.state)

    def add(self, url, account, access):
        tunnels.change(self.admin, self.primary, url, self.key, account=account, access=access)

    def prompt(self, answers, *, resource=None, key=None):
        console = io.StringIO()
        with (patch("builtins.input", side_effect=answers),
              patch.object(tunnels, "prompt_runtime_key", return_value=key or self.key),
              redirect_stdout(console)):
            if resource:
                tunnels.operator_interactive(self.admin, resource)
            else:
                tunnels.add_interactive(self.admin, self.primary)
        self.assertNotIn(key or self.key, console.getvalue())
        return console.getvalue()

    def test_inherited_and_configured_primary_reopen_without_acl_or_secret_disclosure(self):
        self.prompt(["1", self.second, "Equipo", "s"])
        self.prompt(["2", self.issuer, self.subject, self.third, "Otro", "s"], key="synthetic-tertiary")
        self.assertFalse((self.root / operators.PROFILE).exists())
        raw = maintenance.read_json(self.registry)
        self.assertEqual(raw[self.second], self.key)
        owner = self.owner()
        for url in (self.primary, self.second, self.third):
            self.assertEqual(tunnels.identity(owner, url), (self.issuer, self.subject))
        rows = tunnels.inventory(self.root, owner, False, details=True)
        self.assertFalse(rows[self.second]["configured"])
        self.assertTrue(rows[self.third]["configured"])
        self.assertEqual(rows[self.second]["name"], "Equipo")
        self.assertFalse(rows[self.second]["browser"])
        self.assertFalse(rows[self.third]["enabled"])
        self.assertNotIn("synthetic", json.dumps(rows))
        self.assertEqual(self.registry.stat().st_mode & 0o777, 0o600)

    def test_independent_operator_rotation_is_resource_local_and_preserves_subject(self):
        self.prompt(["2", *self.other, self.second, "", "1", "s"])
        different = "https://another.authkit.app", self.subject
        self.prompt(["2", *different, self.third, "", "1", "s"], key="synthetic-tertiary")
        tunnels.change(self.admin, self.primary, self.second, "synthetic-renewal", renew=True)
        self.assertEqual(tunnels.additional(self.root, self.primary),
                         {self.second: "synthetic-renewal", self.third: "synthetic-tertiary"})
        self.assertEqual(tunnels.identity(self.owner(), self.second), self.other)
        self.assertEqual(tunnels.identity(self.owner(), self.third), different)
        self.assertFalse(operators.lookup(self.root, *different)["restricted"])
        self.assertEqual((self.service / "runtime-key").read_bytes(), b"synthetic-primary")
        with self.assertRaises(ValueError):
            tunnels.change(self.admin, self.primary, self.primary, self.key, renew=True,
                           account=self.other, access={})

    def test_reuse_restricts_all_client_aliases_and_removal_preserves_account(self):
        self.prompt(["2", *self.other, self.second, "Equipo", "2", "1", "1", "s"])
        saved = operators.lookup(self.root, *self.other)
        self.assertEqual(saved["projects"], [str(self.project)])
        self.assertEqual(saved["integrations"], ["github"])
        self.assertTrue(saved["restricted"])
        self.assertIn("existente", self.prompt(["2", *self.other, self.third, "Otro", "s"], key="synthetic-tertiary"))
        rows = tunnels.inventory(self.root, self.owner(), False, details=True)
        self.assertEqual(rows[self.second]["operator"], rows[self.third]["operator"])
        self.assertEqual(rows[self.third]["operator"]["prepared"], [])
        self.assertNotIn("bindings", str(rows))
        self.prompt(["2", "", "", "s"], resource=self.third)
        changed = operators.lookup(self.root, *self.other)
        self.assertEqual(changed["linux_user"], saved["linux_user"])
        self.assertEqual(changed["projects"], [])
        self.assertEqual(changed["integrations"], [])
        for url in (self.second, self.third):
            tunnels.select(self.root, self.primary, url, browser=True)
            tunnels.select(self.root, self.primary, url, enable=True)
        self.prompt(["1", "s"], resource=self.second)
        self.assertTrue(operators.lookup(self.root, *self.other)["revoked"])
        for url in (self.second, self.third):
            with self.assertRaises(PermissionError):
                tunnels.select(self.root, self.primary, url, browser=True)
            with self.assertRaises(PermissionError):
                tunnels.select(self.root, self.primary, url, enable=True)
        self.prompt(["1", "s"], resource=self.third)
        self.assertFalse(operators.lookup(self.root, *self.other)["revoked"])
        for url in (self.second, self.third):
            row = tunnels.controls(self.state)[url]
            self.assertFalse(row["browser"] or row["enabled"])
            self.assertEqual(row["browser_revision"], 2)
            tunnels.change(self.admin, self.primary, url)
        self.assertEqual(operators.lookup(self.root, *self.other), changed)
        with self.assertRaises(PermissionError):
            self.add(self.third, self.other, dict(restricted=False, projects=[], integrations=[]))
        self.assertNotIn(self.third, tunnels.resources(self.root, self.primary))

    def test_bad_registry_never_inherits_and_missing_resource_is_rejected(self):
        with self.assertRaises(ValueError):
            tunnels.identity(self.owner(), self.second)
        record = {"key": self.key, "issuer": self.issuer, "subject": self.subject}
        for bad in (None, {}, {**record, "subject": ""}, {**record, "issuer": "http://bad.invalid"},
                    {**record, "key": None}, {**record, "linux_user": "untrusted"}):
            with self.subTest(record=type(bad)):
                maintenance.save(self.registry, {self.second: bad})
                with self.assertRaises(ValueError):
                    tunnels.additional(self.root, self.primary)
                with self.assertRaises(ValueError):
                    tunnels.identity(self.owner(), self.second)

    def test_cancellation_conflict_and_busy_queue_preserve_configuration(self):
        with self.assertRaises(KeyboardInterrupt):
            self.prompt(["2", *self.other, self.second, "", "1", "n"])
        with self.assertRaises(PermissionError):
            self.add(self.second, self.other, None)
        with self.assertRaises(ValueError):
            tunnels.change(self.admin, self.primary, self.second, self.key,
                           expected_owner=(self.issuer, "user_changed"))
        self.admin.idle_jobs.side_effect = RuntimeError("Busy")
        with self.assertRaises(RuntimeError):
            self.prompt(["2", *self.other, self.second, "", "1", "s"])
        self.assertFalse(self.registry.exists())
        self.assertFalse((self.root / operators.PROFILE).exists())

    def test_incompatible_rollback_is_denied_until_explicit_clients_are_removed(self):
        self.prompt(["1", self.second, "", "s"])
        maintenance.require_rollback_tunnels(self.root, "")
        self.prompt(["2", *self.other, self.third, "", "1", "s"], key="synthetic-tertiary")
        with self.assertRaises(PermissionError):
            maintenance.require_rollback_tunnels(self.root, "")
        maintenance.require_rollback_tunnels(self.root, "TUNNEL_IDENTITIES = 1")
        tunnels.change(self.admin, self.primary, self.third)
        maintenance.require_rollback_tunnels(self.root, "")
        self.assertIsNotNone(operators.lookup(self.root, *self.other))
