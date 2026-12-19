"""Supabase CLI 3.7.0 contracts with synthetic sessions and checkouts only."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stderr, redirect_stdout
import io
import json
import os
from pathlib import Path
import subprocess
import tempfile
import threading
import unittest
from unittest.mock import patch

from test_administration import RecordingUI, selector, setup


class Supabase(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, {
            "HOME": str(self.root), "SUPABASE_ACCESS_TOKEN": "private", "SUPABASE_PROJECT_ID": "other",
            "SUPABASE_WORKDIR": "other", "SUPABASE_PROFILE": "other", "SUPABASE_API_URL": "other"}))
        self.cwd = self.enterContext(patch.object(Path, "cwd", return_value=self.root))
        self.run = self.enterContext(patch.object(subprocess, "run", side_effect=self.cli))
        self.launch = self.enterContext(patch.object(setup, "execute"))
        self.out = self.enterContext(redirect_stdout(io.StringIO()))
        self.err = self.enterContext(redirect_stderr(io.StringIO()))
        self.user = {"email": "user@example.invalid", "id": "private-id"}
        self.orgs = [{"id": "org-a", "slug": "alpha"}, {"id": "org-b", "slug": "beta"}]
        self.projects = [dict(name="same", ref=letter * 20, organization_id=org["id"],
                              organization_slug=org["slug"], status="ACTIVE_HEALTHY",
                              database={"host": "private"}) for letter, org in zip("ab", self.orgs)]
        self.args = ["--account", self.user["email"], "--org", "alpha", "--project-ref", "a" * 20, "--verify"]
        self.temp = self.root / "supabase/.temp"
        self.temp.mkdir(parents=True)
        self.link = self.temp / "project-ref"
        self.stack = self.temp.parent / ".link.json"

    def tearDown(self):
        for value in ("private", "@example.invalid", "a" * 20, "b" * 20):
            self.assertNotIn(value, self.out.getvalue() + self.err.getvalue())
        self.launch.assert_not_called()

    def cli(self, args, **kwargs):
        self.assertEqual(kwargs["cwd"], "/")
        self.assertEqual(kwargs["stdin"], subprocess.DEVNULL)
        self.assertFalse(any(key.startswith("SUPABASE_") for key in kwargs["env"]))
        self.assertEqual(args[0], "supabase")
        self.assertEqual(args[-2:], ["--output-format", "json"])
        data = {("whoami",): self.user, ("orgs", "list"): {"message": "", "organizations": self.orgs},
                ("projects", "list"): {"message": "", "projects": self.projects}}[tuple(args[1:-2])]
        return subprocess.CompletedProcess(args, 0, json.dumps(data), "private")

    def test_concurrent_jobs_same_name_different_orgs_and_links(self):
        local = threading.local()
        self.cwd.side_effect = lambda: local.cwd
        barrier = threading.Barrier(2, timeout=5)

        def concurrent(args, **kwargs):
            if args[1] == "projects":
                barrier.wait()
            return self.cli(args, **kwargs)

        def job(project):
            local.cwd = self.root / project["organization_slug"]
            link = local.cwd / "supabase/.temp/project-ref"
            link.parent.mkdir(parents=True)
            link.write_text(project["ref"])
            args = [*self.args[:3], project["organization_slug"], "--project-ref", project["ref"], "--verify"]
            result = selector.main(["supabase", *args])
            self.assertEqual(link.read_text(), project["ref"])
            return result

        self.run.side_effect = concurrent
        with (patch.object(selector.project_local, "managed_revision", return_value="a" * 40),
              patch.object(selector, "load_tool", return_value=setup), patch.object(setup, "activate_native_paths"),
              ThreadPoolExecutor(max_workers=2) as pool):
            self.assertEqual(list(pool.map(job, self.projects)), [0, 0])
        self.assertEqual(self.out.getvalue().split(), ["SUPABASE_PROJECT_VERIFIED"] * 2)
        self.assertEqual(self.run.call_count, 8)

    def test_unlinked_checkout_never_links_or_uses_default(self):
        self.assertEqual(setup.supabase_command(self.args), 0)
        self.assertFalse(self.link.exists() or self.stack.exists())
        self.assertEqual([call.args[0][1] for call in self.run.call_args_list],
                         ["whoami", "orgs", "projects", "whoami"])
        self.assertEqual(os.environ["SUPABASE_ACCESS_TOKEN"], "private")

    def test_invalid_arguments_never_probe(self):
        for args in ([], self.args[:-1], self.args[:-3] + ["--verify"], [*self.args, "--link"],
                     [*self.args[:3], "../bad", *self.args[4:]], ["--account", "bad", *self.args[2:]],
                     *([*self.args[:5], ref, "--verify"] for ref in ("", "same", "1" * 20, "A" * 20))):
            self.assertEqual(setup.supabase_command(args), 2)
        self.run.assert_not_called()

    def test_missing_or_ambiguous_organization(self):
        alpha, beta = self.orgs
        for self.orgs in ([beta], [alpha, alpha], [{}], [dict(alpha, id="")]):
            self.assertEqual(setup.supabase_command(self.args), 1)
        self.assertNotIn("projects", [call.args[0][1] for call in self.run.call_args_list])

    def test_inaccessible_inactive_ambiguous_or_wrong_organization(self):
        first, second = self.projects
        for self.projects in ([second], [first, first], [dict(first, organization_id="org-b")],
                              [dict(first, organization_slug="beta")], [dict(first, status="INACTIVE")],
                              [dict(first, status=None)], [None], {"error": "private"}):
            self.assertEqual(setup.supabase_command(self.args), 1)

    def test_project_response_requires_native_envelope(self):
        self.run.side_effect = [subprocess.CompletedProcess([], 0, json.dumps(value))
                                for value in (self.user, {"organizations": self.orgs}, self.projects)]
        self.assertEqual(setup.supabase_command(self.args), 1)
        self.assertFalse(self.out.getvalue())

    def test_wrong_identity_expired_session_timeout_or_invalid_json(self):
        for result in (subprocess.CompletedProcess([], 1, "private", "private"),
                       subprocess.TimeoutExpired("private", 1),
                       *(subprocess.CompletedProcess([], 0, body) for body in
                         ("private", "null", '{"id":1,"id":2}', '{"email":"user@example.invalid"}',
                          '{"id":"private","email":"other@example.invalid"}'))):
            self.run.side_effect = [result]
            self.assertEqual(setup.supabase_command(self.args), 1)
        self.assertFalse(self.out.getvalue())

    def test_identity_or_link_changed_during_read(self):
        def change(args, **kwargs):
            if args[1] == "projects":
                if change_identity:
                    self.user["id"] = "another"
                else:
                    self.link.write_text("b" * 20)
            return self.cli(args, **kwargs)

        self.run.side_effect = change
        for change_identity in (True, False):
            self.assertEqual(setup.supabase_command(self.args), 1)
        self.assertFalse(self.out.getvalue())

    def test_nested_legacy_conflict_and_unsafe_files(self):
        self.cwd.return_value = self.root / "nested"
        self.cwd.return_value.mkdir()
        for value in ("b" * 20, "", "private", "a" * (1024 * 1024 + 1)):
            self.link.write_text(value)
            self.assertEqual(setup.supabase_command(self.args), 1)
        self.link.unlink()
        self.link.symlink_to("missing")
        self.assertEqual(setup.supabase_command(self.args), 1)
        self.link.unlink()
        os.mkfifo(self.link)
        self.assertEqual(setup.supabase_command(self.args), 1)
        self.temp.rename(self.root / "other")
        self.temp.symlink_to(self.root / "other", target_is_directory=True)
        self.assertEqual(setup.supabase_command(self.args), 1)
        self.run.assert_not_called()

    def test_parent_cache_and_active_branch_must_agree(self):
        cached = self.temp / "linked-project.json"
        self.link.write_text("a" * 20 + "\n")
        for parent in (self.projects[1], dict(self.projects[0], organization_slug="beta")):
            cached.write_text(json.dumps(parent))
            self.assertEqual(setup.supabase_command(self.args), 1)
        cached.write_text(json.dumps(self.projects[0]))
        for parent, branch in ((0, 1), (1, 0)):
            self.stack.write_text(json.dumps(dict(project=self.projects[parent], fetchedAt="now",
                                                  active_branch=self.projects[branch])))
            self.assertEqual(setup.supabase_command(self.args), 1)
        for value in ("{}", '{"project":null,"project":{}}', "private", "[]"):
            self.stack.write_text(value)
            self.assertEqual(setup.supabase_command(self.args), 1)
        self.run.assert_not_called()
        self.stack.write_text(json.dumps(dict(project=self.projects[0], fetchedAt="now",
                                              active_branch=self.projects[0])))
        self.assertEqual(setup.supabase_command(self.args), 0)
        cached.write_text(json.dumps(dict(self.projects[0], organization_id="wrong")))
        self.assertEqual(setup.supabase_command(self.args), 1)

    def test_cancel_shared_session_changes_preserves_both_destinations(self):
        provider = setup.NATIVE["Supabase"]
        ui = RecordingUI(False)
        native = lambda args: (0, "private")
        with patch.object(setup, "prepare_native_tool", return_value=True):
            setup.native_setup("Supabase", provider, ui, root=self.root, run=native, edit=True)
            setup.native_disconnect("Supabase", provider, ui, root=self.root, run=native)
        self.assertEqual(len(ui.confirmations), 2)
        for prompt in ui.confirmations:
            self.assertIn("comparte sesión", str(prompt))
            self.assertNotIn("private", str(prompt))
        self.run.assert_not_called()
        for project in self.projects:
            args = [*self.args[:3], project["organization_slug"], "--project-ref", project["ref"], "--verify"]
            self.assertEqual(setup.supabase_command(args), 0)
