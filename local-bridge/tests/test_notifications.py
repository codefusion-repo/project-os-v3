"""Notification regression tests; no real credentials or network."""
from datetime import datetime, timezone, timedelta
import json
import os
from pathlib import Path
import runpy
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

from project_os_bridge import resend
from project_os_bridge import maintenance as m
from project_os_bridge.core import Jobs
from project_os_bridge.artifacts import Artifacts
from project_os_bridge.worker import run_pending


class NotificationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = self.enterContext(tempfile.TemporaryDirectory())
        self.root = Path(self.tmp).resolve()
        self.state = self.root / "state"
        self.state.mkdir(mode=0o700)
        self.jobs = Jobs(self.state)
        self.path = self.root / "session.json"
        m.save(self.path, {"api_key": "re_fixture_only", "sender": "sender@example.test"})
        self.now = lambda: datetime.now(timezone.utc).isoformat()
        self.request = self.enterContext(patch.object(resend, "request", return_value={
            "status": 200, "accepted": True, "message_id": "fixture-id"}))

    def enable(self, jobs=True, maintenance=True):
        resend.set_preferences(self.path, "recipient@example.test", jobs, maintenance)

    def configure_notifications(self, answers, *, confirmed=True):
        with patch("sys.argv", ["project-os-resend", "notifications"]), \
                patch("sys.stdin.isatty", return_value=True), \
                patch.object(resend, "session_path", return_value=self.path), \
                patch("builtins.input", side_effect=answers) as prompt, \
                patch("builtins.print"):
            if confirmed:
                resend.main()
            else:
                with self.assertRaises(SystemExit) as exc:
                    resend.main()
                self.assertEqual(exc.exception.code, 1)
        self.assertEqual(prompt.call_count, len(answers))
        return [call.args[0] for call in prompt.call_args_list]

    def test_session_change_cancels_pending_notifications_and_stale_edit(self):
        for sender, key in (("other@example.test", "re_fixture_only"), ("other@example.test", "re_new_fixture")):
            old = resend.config(self.path)
            self.configure_notifications(["recipient@example.test", "", "", "", "s"])
            self.terminal("FAILED" if sender != old["sender"] else "CANCELLED")
            with (patch("sys.argv", ["project-os-resend", "configure"]),
                  patch("sys.stdin.isatty", return_value=True),
                  patch.object(resend, "session_path", return_value=self.path),
                  patch("builtins.input", return_value=sender),
                  patch("getpass.getpass", return_value=key), patch("builtins.print")):
                resend.main()
            self.assertIsNone(resend.preferences(self.path))
            self.assertFalse(self.path.with_name("notification-labels.json").exists())
            with self.assertRaisesRegex(ValueError, "SESSION_CHANGED"):
                resend.set_preferences(self.path, "old@example.test", True, True, expected_session=old)
            self.enable()
            self.reconcile()
            self.request.assert_not_called()

    def test_notification_requires_durable_directory_before_post(self):
        self.enable()
        ident = self.terminal("FAILED")
        with patch.object(resend, "sync_dir", side_effect=OSError) as sync:
            self.reconcile()
            sync.assert_called_once_with(self.state)
        self.request.assert_not_called()
        self.assertIsNone(resend.notification_status(self.state, "jobs", ident, "FAILED"))

    def test_initial_defaults_require_explicit_save(self):
        prompts = self.configure_notifications(
            ["recipient@example.test", "", "", "", ""], confirmed=False)
        self.assertTrue(all(prompt.endswith("[S/n]: ") for prompt in prompts[1:4]))
        self.assertIsNone(resend.preferences(self.path))
        self.assertFalse(self.path.with_name("notification-labels.json").exists())
        self.request.assert_not_called()
        self.configure_notifications(["recipient@example.test", "", "", "", "s"])
        prefs = resend.preferences(self.path)
        self.assertTrue(prefs["jobs"])
        self.assertTrue(prefs["maintenance"])
        self.assertTrue(resend.label_consent(self.path, prefs))
        self.request.assert_not_called()

    def test_explicitly_disabled_defaults_are_preserved(self):
        self.configure_notifications(["recipient@example.test", "n", "n", "n", "s"])
        before = resend.preferences(self.path)
        prompts = self.configure_notifications(["", "", "", "", "s"])
        self.assertTrue(all(prompt.endswith("[s/N]: ") for prompt in prompts[1:4]))
        self.assertEqual(resend.preferences(self.path), before)
        self.assertFalse(resend.label_consent(self.path, before))

    def test_label_only_revocation_retries_directory_sync(self):
        args = self.path, "recipient@example.test", True, True
        resend.set_preferences(*args, include_label=True)
        before = resend.preferences(self.path)
        with patch.object(resend, "sync_dir", side_effect=OSError), self.assertRaises(OSError):
            resend.set_preferences(*args, include_label=False)
        self.assertFalse(resend.label_consent(self.path, before))
        with patch.object(resend, "sync_dir", wraps=m.sync_dir) as sync:
            resend.set_preferences(*args, include_label=False)
            sync.assert_called_once_with(self.path.parent)
        self.assertEqual(resend.preferences(self.path), before)

    def test_edit_preserves_consent_but_not_for_different_recipient(self):
        self.configure_notifications(["recipient@example.test", "", "", "", "s"])
        before = resend.preferences(self.path)
        prompts = self.configure_notifications(["", "", "", "", "s"])
        self.assertTrue(all(prompt.endswith("[S/n]: ") for prompt in prompts[1:4]))
        self.assertEqual(resend.preferences(self.path), before)
        self.assertTrue(resend.label_consent(self.path, before))
        prompts = self.configure_notifications(["other@example.test", "", "", "", "s"])
        self.assertTrue(all(prompt.endswith("[S/n]: ") for prompt in prompts[1:3]))
        self.assertTrue(prompts[3].endswith("[s/N]: "))
        self.assertFalse(resend.label_consent(self.path, resend.preferences(self.path)))

    def test_legacy_preferences_do_not_silently_enable_label(self):
        self.enable(jobs=True, maintenance=False)
        before = resend.preferences(self.path)
        prompts = self.configure_notifications(["", "", "", "", "s"])
        self.assertTrue(prompts[1].endswith("[S/n]: "))
        self.assertTrue(all(prompt.endswith("[s/N]: ") for prompt in prompts[2:4]))
        self.assertEqual(resend.preferences(self.path), before)
        self.assertFalse(resend.label_consent(self.path, before))

    def test_invalid_preferences_do_not_default_to_enabled(self):
        m.save(self.path.with_name("notifications.json"), {"invalid": True})
        prompts = self.configure_notifications(["recipient@example.test", "", "", "", "s"])
        self.assertTrue(all(prompt.endswith("[s/N]: ") for prompt in prompts[1:4]))
        prefs = resend.preferences(self.path)
        self.assertFalse(prefs["jobs"])
        self.assertFalse(prefs["maintenance"])
        self.assertFalse(resend.label_consent(self.path, prefs))

    def terminal(self, state):
        ident = self.jobs.submit("fixture", ["true"], str(self.root), state.lower())["job_id"]
        if state == "CANCELLED":
            self.jobs.cancel("fixture", ident)
        else:
            self.assertEqual(self.jobs.claim()["id"], ident)
            self.jobs.finish(ident, state, cleanup="confirmed", exit_code=0 if state=="SUCCEEDED" else 1)
        return ident

    def reconcile(self):
        resend.reconcile_notifications(self.jobs, path=self.path)

    def test_opt_in_no_history_and_session_preserved(self):
        ident = self.terminal("SUCCEEDED")
        self.reconcile()
        self.enable()
        self.reconcile()
        self.request.assert_not_called()
        self.assertEqual(resend.config(self.path), {"api_key": "re_fixture_only", "sender": "sender@example.test"})
        self.assertIsNone(resend.notification_status(self.state, "jobs", ident, "SUCCEEDED"))
        prefs = resend.preferences(self.path)
        self.enable()
        self.assertEqual(resend.preferences(self.path), prefs)
        for bad in ("a@example.test,b@example.test", "a@example.test;b@example.test", "a\n@example.test", ""):
            with self.assertRaises(ValueError):
                resend.set_preferences(self.path, bad, True, True)

    def test_all_terminal_job_states_and_evidence(self):
        self.enable(maintenance=False)
        ids = [(self.terminal(s),s) for s in ("SUCCEEDED","FAILED","CANCELLED","INTERRUPTED")]
        self.reconcile()
        self.assertEqual(self.request.call_count, 4)
        self.reconcile()
        self.assertEqual(self.request.call_count, 4)
        for ident,state in ids:
            evidence = self.jobs.evidence("fixture", ident, None, 0, 8192)
            self.assertEqual(evidence["state"], state)
            self.assertEqual(evidence["notification"], {"outcome":"ACCEPTED","http_status":200,
                                                       "message_id":"fixture-id","delivery":"unverified"})
            self.assertNotIn("recipient@example.test", json.dumps(evidence))
        keys = [c.kwargs["idempotency"] for c in self.request.call_args_list]
        self.assertEqual(len(set(keys)), 4)
        for c in self.request.call_args_list:
            self.assertEqual(c.kwargs["payload"]["to"], ["recipient@example.test"])
            self.assertNotIn(str(self.root), c.kwargs["payload"]["text"])
            self.assertNotIn("re_fixture_only", json.dumps(c.kwargs["payload"]))

    def test_pending_event_after_full_batch_of_receipts_is_not_skipped(self):
        self.enable(maintenance=False)
        with self.jobs.transaction() as conn:
            conn.executemany("""INSERT INTO jobs
                (id,principal,request_key,input_digest,cwd,mode,stdin_bytes,state,created_at,ended_at)
                VALUES (?, 'fixture', ?, 'digest', '/', 'shell', 0, 'FAILED', ?, ?)""",
                [(f"{n:032x}", str(n), self.now(), self.now()) for n in range(257)])
        folder = self.state / "notifications"
        folder.mkdir(mode=0o700)
        for n in range(256):
            resend.receipt_path(self.state, "jobs", f"{n:032x}", "FAILED").touch(mode=0o600)
        self.reconcile()
        self.reconcile()
        self.request.assert_called_once()
        self.assertEqual(self.request.call_args.kwargs["idempotency"],
                         resend.event_key("jobs", f"{256:032x}", "FAILED"))

    def test_shutdown_defers_remaining_events_until_reconciliation(self):
        self.enable(maintenance=False)
        ids = [(self.terminal(state), state) for state in ("SUCCEEDED", "FAILED")]
        resend.reconcile_notifications(self.jobs, path=self.path, stopping=lambda: self.request.call_count > 0)
        self.request.assert_called_once()
        self.assertIsNone(resend.notification_status(self.state, "jobs", *ids[1]))
        self.reconcile()
        self.assertEqual(self.request.call_count, 2)
        self.assertEqual(resend.notification_status(self.state, "jobs", *ids[1])["outcome"], "ACCEPTED")

    def test_lost_response_is_not_replayed_even_after_restart(self):
        self.enable()
        ident = self.terminal("SUCCEEDED")
        self.request.side_effect = TimeoutError("private")
        self.reconcile()
        self.jobs = Jobs(self.state)
        self.reconcile()
        self.request.assert_called_once()
        self.assertEqual(self.jobs.get("fixture", ident)["state"], "SUCCEEDED")
        self.assertEqual(resend.notification_status(self.state,"jobs",ident,"SUCCEEDED")["outcome"],"UNCONFIRMED")

    def test_sender_rejection_preserves_job_and_does_not_replay(self):
        self.enable()
        ident = self.terminal("SUCCEEDED")
        self.request.return_value = {"status": 403, "accepted": False, "error": "sender_domain_not_verified"}
        self.reconcile()
        self.reconcile()
        self.request.assert_called_once()
        job = self.jobs.evidence("fixture", ident, None, 0, 1024)
        self.assertEqual(job["state"], "SUCCEEDED")
        self.assertEqual(job["notification"], {"http_status": 403, "outcome": "REJECTED",
                         "delivery": "unverified", "error": "sender_domain_not_verified"})
        target = resend.receipt_path(self.state, "jobs", ident, "SUCCEEDED")
        m.save(target, {"http_status": 403, "outcome": "REJECTED", "error": "private@example.org"})
        self.assertEqual(resend.notification_status(self.state, "jobs", ident, "SUCCEEDED"),
                         {"outcome": "UNCONFIRMED", "http_status": None, "delivery": "unverified"})

    def test_rejection_and_malformed_provider_id(self):
        self.enable()
        ident = self.terminal("FAILED")
        self.request.return_value = {"status":403,"accepted":False,"error":"private"}
        self.reconcile()
        self.assertEqual(resend.notification_status(self.state,"jobs",ident,"FAILED")["outcome"],"REJECTED")
        ident = self.terminal("CANCELLED")
        self.request.return_value = {"status":200,"accepted":True,"message_id":"invalid private value"}
        self.reconcile()
        self.assertEqual(resend.notification_status(self.state,"jobs",ident,"CANCELLED")["outcome"],"UNCONFIRMED")
        self.reconcile()
        self.assertEqual(self.request.call_count,2)

    def test_preference_change_does_not_redirect_old_events(self):
        self.enable()
        ident = self.terminal("SUCCEEDED")
        resend.set_preferences(self.path,"new@example.test",True,True)
        self.reconcile()
        self.request.assert_not_called()
        ident2 = self.terminal("FAILED")
        self.reconcile()
        self.request.assert_called_once()
        self.assertEqual(self.request.call_args.kwargs["payload"]["to"],["new@example.test"])
        self.assertNotEqual(ident,ident2)

    def test_unsafe_receipt_prevents_post(self):
        self.enable()
        ident = self.terminal("SUCCEEDED")
        outside = self.root / "outside"
        outside.write_text("unchanged")
        (self.state/"notifications").symlink_to(self.root)
        self.reconcile()
        self.request.assert_not_called()
        self.assertEqual(outside.read_text(),"unchanged")
        self.assertEqual(self.jobs.get("fixture",ident)["state"],"SUCCEEDED")

    def test_durable_marker_precedes_post_and_concurrent_sender_dedupes(self):
        self.enable()
        ident = self.terminal("SUCCEEDED")
        ended = self.jobs.get("fixture",ident)["ended_at"]
        def send(*args,**kwargs):
            self.assertEqual(resend.notification_status(self.state,"jobs",ident,"SUCCEEDED")["outcome"],"UNCONFIRMED")
            return {"status":200,"accepted":True,"message_id":"fixture-id"}
        self.request.side_effect=send
        threads = [threading.Thread(target=resend.notify_event,args=(self.state,"jobs",ident,"SUCCEEDED",ended),
                                    kwargs={"path":self.path}) for _ in range(2)]
        for t in threads:t.start()
        for t in threads:t.join(5)
        self.assertFalse(any(t.is_alive() for t in threads))
        self.request.assert_called_once()

    def maintenance_record(self, state="SUCCEEDED", action="update"):
        return {"request":m.request(action,"1"*40,"2"*40,"3"*64,123 if action=="update" else None,"4"*64),
                "previous":{"sha":"1"*40,"wheel_sha256":"5"*64},"flags":[],"state":state,
                "stage":"complete" if state=="SUCCEEDED" else "preflight","updated_at":self.now()}

    def test_maintenance_recovered_from_existing_history_and_host_sender(self):
        self.enable(jobs=False)
        service=m.Maintenance(self.root,self.root/"kit")
        service.store.parent.mkdir(mode=0o700)
        record=self.maintenance_record()
        ident=record["request"]["id"]
        with service.locked():
            m.save(service.active,record)
            m.save(service.history_path(ident),record)
        # Host runner loads the old reviewed stdlib sender before replacing venv.
        sender=runpy.run_path(str(Path(resend.__file__)),init_globals={
            "read_json":m.read_json,"save":m.save,"private_dir":m.private_dir,"sync_dir":m.sync_dir,
            "maintenance_records":m.maintenance_records,
            "transition_evidence":m.transition_evidence})["notify_maintenance"]
        sender.__globals__["request"]=self.request
        self.assertTrue(sender(self.state,record,path=self.path))
        with patch.object(resend, "notify_maintenance") as notify:
            self.reconcile()
            with patch.object(service, "require_dispatch_slot") as slot:
                self.assertTrue(service.reconcile_local(ident)["archived"])
            slot.assert_called_once()
            self.reconcile()
            notify.assert_not_called()
        self.request.assert_called_once()
        self.assertEqual(service.public_status(record)["notification"]["outcome"],"ACCEPTED")

    def test_poll_recovers_maintenance_without_receipt(self):
        self.enable(jobs=False)
        service = m.Maintenance(self.root, self.root / "kit")
        service.store.parent.mkdir(mode=0o700)
        record = self.maintenance_record()
        ident = record["request"]["id"]
        with service.locked():
            m.save(service.history_path(ident), record)
        self.reconcile()
        with patch.object(resend, "notify_maintenance") as notify:
            self.reconcile()
            notify.assert_not_called()
        self.request.assert_called_once()
        self.assertEqual(resend.notification_status(self.state, "maintenance", ident, "SUCCEEDED")["outcome"], "ACCEPTED")

    def test_maintenance_states_and_rollback_when_worker_unavailable(self):
        self.enable(jobs=False)
        for i,state in enumerate(("BLOCKED","LOCAL_RECOVERY_REQUIRED","SUCCEEDED")):
            r=self.maintenance_record(state,"rollback")
            r["request"]["id"]=str(i+1)*64
            resend.notify_maintenance(self.state,r,path=self.path)
            resend.notify_maintenance(self.state,r,path=self.path)
            self.assertEqual(resend.notification_status(self.state,"maintenance",r["request"]["id"],state)["outcome"],"ACCEPTED")
        self.assertEqual(self.request.call_count,3)

    def test_worker_dispatches_notification_without_changing_job(self):
        self.enable()
        ident=self.jobs.submit("fixture",["/usr/bin/true"],str(self.root),"worker")["job_id"]
        self.request.side_effect=OSError("private")
        self.jobs.notify = Mock(side_effect=self.reconcile)
        run_pending(self.jobs,enabled=lambda:True)
        self.jobs.notify.assert_called_once_with()
        self.assertEqual(self.jobs.get("fixture",ident)["state"],"SUCCEEDED")
        self.request.assert_called_once()

    def test_queued_cancellation_notifies_and_recovers_pending_job(self):
        self.enable()
        pending = self.terminal("FAILED")
        self.jobs.notify = Mock(side_effect=self.reconcile)
        ident = self.terminal("CANCELLED")
        self.jobs.cancel("fixture", ident)
        self.jobs.notify.assert_called_once_with()
        self.assertEqual(self.request.call_count, 2)
        self.assertEqual(resend.notification_status(self.state, "jobs", ident, "CANCELLED")["outcome"], "ACCEPTED")
        self.assertEqual(resend.notification_status(self.state, "jobs", pending, "FAILED")["outcome"], "ACCEPTED")
        self.reconcile()
        self.assertEqual(self.request.call_count, 2)

    def test_running_cancellation_notifies_after_finish_only(self):
        self.enable()
        ident = self.jobs.submit("fixture", ["true"], str(self.root), "running-cancel")["job_id"]
        self.jobs.claim()
        self.jobs.notify = Mock(side_effect=self.reconcile)
        self.jobs.cancel("fixture", ident)
        self.jobs.notify.assert_not_called()
        self.jobs.finish(ident, "SUCCEEDED", cleanup="confirmed", exit_code=0)
        self.jobs.notify.assert_called_once_with()
        self.assertEqual(resend.notification_status(self.state, "jobs", ident, "CANCELLED")["outcome"], "ACCEPTED")

    def test_invalid_preferences_do_not_break_status_or_session(self):
        m.save(self.path.with_name("notifications.json"),{"invalid":True})
        self.reconcile()
        self.request.assert_not_called()
        self.enable()
        self.assertTrue(resend.preferences(self.path)["jobs"])
        self.assertEqual(resend.config(self.path)["api_key"],"re_fixture_only")

    def labeled_job(self, label, key, *, error=None, exit_code=0, apk=False):
        ident = self.jobs.submit("fixture", ["true"], str(self.root), key, label=label)["job_id"]
        self.assertEqual(self.jobs.claim()["id"], ident)
        if apk:
            source = self.root / "private-client-name.apk"
            source.write_bytes(b"synthetic APK bytes")
            Artifacts(self.jobs).register("fixture", ident, str(source), "private artifact label")
        self.jobs.finish(ident, "SUCCEEDED" if exit_code == 0 else "FAILED",
                         cleanup="confirmed", exit_code=exit_code, error=error)
        return ident

    def test_html_plain_and_legacy_preferences_without_label(self):
        self.enable()
        before = resend.preferences(self.path)
        ident = self.labeled_job("Flutter Android build", "legacy", apk=True)
        self.reconcile()
        payload = self.request.call_args.kwargs["payload"]
        self.assertEqual(resend.preferences(self.path), before)
        self.assertEqual(set(before), {"recipient","jobs","maintenance","since"})
        self.assertIn("<!doctype html>", payload["html"])
        self.assertIn("#047857", payload["html"])
        for field in ("Exit code", "Elapsed (execution)", "Process cleanup", "Started", "Completed", ident):
            for part in ("html","text"):
                self.assertIn(field,payload[part])
        for private in ("Flutter Android build", "private-client-name.apk", "private artifact label", str(self.root)):
            self.assertNotIn(private,payload["html"]+payload["text"]+payload["subject"])
        self.assertNotIn("href=",payload["html"])
        self.assertNotIn("src=",payload["html"])
        self.assertFalse(resend.label_consent(self.path,before))

    def test_label_consent_bound_to_recipient_and_timestamp(self):
        self.enable()
        old = self.labeled_job("Old deployment description","old")
        before = resend.preferences(self.path)
        resend.set_preferences(self.path,"recipient@example.test",True,True,include_label=True)
        self.assertEqual(resend.preferences(self.path),before)
        self.assertTrue(resend.label_consent(self.path,before))
        self.reconcile()
        self.assertNotIn("Old deployment description",self.request.call_args.kwargs["payload"]["text"])
        new = self.labeled_job("Netlify preview deployment","new")
        self.reconcile()
        self.assertIn("Netlify preview deployment",self.request.call_args.kwargs["payload"]["html"])
        self.assertIn("Netlify preview deployment",self.request.call_args.kwargs["payload"]["text"])
        resend.set_preferences(self.path,"other@example.test",True,True)
        self.assertFalse(resend.label_consent(self.path,resend.preferences(self.path)))
        newer=self.labeled_job("Private new deployment","newer")
        self.reconcile()
        self.assertNotIn("Private new deployment",self.request.call_args.kwargs["payload"]["text"])
        self.assertEqual(self.request.call_args.kwargs["payload"]["to"],["other@example.test"])
        self.assertEqual(len({old,new,newer}),3)

    def test_labels_and_diagnostics_do_not_expose_untrusted_content(self):
        resend.set_preferences(self.path,"recipient@example.test",True,True,include_label=True)
        for i,label in enumerate(("<img src=x>", "/home/private/file", "re_fixture_only",
                                  "ghp_abcdefgh1234", "https://private.test", "email@private.test",
                                  "token=private", "a"*32)):
            with self.subTest(label=label):
                self.labeled_job(label,"privacy-"+str(i),error="raw private diagnostic",exit_code=1)
                self.reconcile()
                payload=self.request.call_args.kwargs["payload"]
                for part in ("html","text","subject"):
                    self.assertNotIn(label,payload[part])
                    self.assertNotIn("raw private diagnostic",payload[part])
                self.assertIn("See private Job evidence",payload["text"])
                self.assertIn("#b91c1c",payload["html"])
        self.assertEqual(self.request.call_count,8)

    def test_apk_registration_not_delivery_or_deployment(self):
        resend.set_preferences(self.path,"recipient@example.test",True,True,include_label=True)
        ident=self.labeled_job("Build APK Flutter","apk-build",apk=True)
        with self.jobs.transaction(write=False) as conn:
            artifact=dict(conn.execute("SELECT id,size,sha256 FROM artifacts WHERE job_id=?",(ident,)).fetchone())
        self.reconcile()
        p=self.request.call_args.kwargs["payload"]
        for part in ("html","text"):
            self.assertIn("Build APK Flutter",p[part])
            self.assertIn(artifact["sha256"],p[part])
            self.assertIn(artifact["id"],p[part])
            self.assertIn(str(artifact["size"]),p[part])
            self.assertIn("Private delivery / recipient receipt not established",p[part])
            self.assertNotIn("Descargar APK",p[part])
        self.labeled_job("Vercel production deployment","deployment")
        self.reconcile()
        p=self.request.call_args.kwargs["payload"]
        self.assertIn("Vercel production deployment",p["text"])
        self.assertIn("does not establish a verified deployment",p["text"])
        self.assertNotIn("Registered APK",p["text"])
        self.assertNotIn("href=",p["html"])
        self.labeled_job("Deliver APK to Drive","delivery")
        self.reconcile()
        p=self.request.call_args.kwargs["payload"]
        self.assertIn("Deliver APK to Drive",p["text"])
        self.assertIn("recipient delivery",p["text"])
        self.assertNotIn("href=",p["html"])

    def test_maintenance_exact_diagnostic_and_revisions(self):
        self.enable(jobs=False)
        service=m.Maintenance(self.root,self.root/"kit")
        service.store.parent.mkdir(mode=0o700)
        service.store.mkdir(mode=0o700)
        record=self.maintenance_record("BLOCKED","rollback")
        diagnostic={"step":"preflight","code":"PERMISSION_DENIED","exit_code":None}
        service.write_evidence(record,"diagnostic",diagnostic)
        self.assertTrue(resend.notify_maintenance(self.state,record,path=self.path))
        p=self.request.call_args.kwargs["payload"]
        for part in ("html","text"):
            self.assertIn("Installation rollback",p[part])
            self.assertIn("Previous revision",p[part])
            self.assertIn("Target revision",p[part])
            self.assertIn("preflight / PERMISSION_DENIED",p[part])
            self.assertIn("not proof of installation on failure",p[part])
        self.assertIn("#b45309",p["html"])
        self.assertEqual(service.public_status(record)["diagnostic"],diagnostic)
        # Stale diagnostics cannot follow a different transition.
        record["state"]="SUCCEEDED"
        record["stage"]="complete"
        record["updated_at"]=self.now()
        self.assertTrue(resend.notify_maintenance(self.state,record,path=self.path))
        self.assertNotIn("PERMISSION_DENIED",self.request.call_args.kwargs["payload"]["text"])

    def test_renderer_all_states_and_missing_metadata(self):
        for kind,states,ident in (("jobs",resend.JOB_STATES,"1"*32),
                                  ("maintenance",resend.MAINTENANCE_STATES,"2"*64)):
            for state in states:
                with self.subTest(state=state):
                    p=resend.email_body(kind,ident,state,self.now())
                    self.assertIn(resend.COLORS[state],p["html"])
                    self.assertIn("LUCHTAR by CodeFusion",p["html"])
                    self.assertTrue(p["subject"].startswith("Luchtar | "))
                    self.assertTrue(p["text"].startswith("Luchtar — "))
                    self.assertIn(state,p["text"])
                    self.assertNotIn("None",p["text"])

    def test_private_delivery_notification_uses_existing_receipt_and_renderer(self):
        self.enable()
        ident = self.terminal("SUCCEEDED")
        record = {"file_id": "private-file", "name": "example.apk",
                  "size": 123, "sha256": "a" * 64, "owner": "owner", "folder": "folder"}
        with patch("project_os_bridge.drive_delivery.notification_deliveries", return_value=[record, {**record, "file_id": "second-file", "name": "second.apk"}]) as verify:
            self.reconcile()
            self.reconcile()
        verify.assert_called_once_with(self.state, ident, resend.preferences(self.path))
        self.request.assert_called_once()
        payload = self.request.call_args.kwargs["payload"]
        for part in ("html", "text"):
            self.assertIn("https://drive.google.com/drive/folders/folder", payload[part])
            self.assertIn("example.apk", payload[part])
            self.assertIn("second.apk", payload[part])
            self.assertEqual(payload[part].count("https://drive.google.com/drive/folders/folder"), 1)
            self.assertNotIn("drive.google.com/file/d/", payload[part])
            self.assertIn("SHA-256 (verified at delivery)", payload[part])
            self.assertIn("Unverified", payload[part])
        self.assertIn('href="https://drive.google.com/drive/folders/folder"', payload["html"])
        self.assertEqual(payload["to"], ["recipient@example.test"])

    def test_delivery_renderer_rejects_arbitrary_links_and_failed_jobs(self):
        record = {"file_id": "file", "folder": "folder", "name": "<script>private</script>",
                  "size": 123, "sha256": "a" * 64}
        for state, item in (("SUCCEEDED", {**record, "file_id": "https://evil.test"}),
                            ("SUCCEEDED", {**record, "folder": "https://evil.test"}),
                            ("SUCCEEDED", {**record, "folder": None}),
                            ("FAILED", record)):
            payload = resend.email_body("jobs", "a"*32, state, self.now(),
                                        metadata={"deliveries": [item]})
            self.assertNotIn("href=", payload["html"])
        payload = resend.email_body("jobs", "a"*32, "SUCCEEDED", self.now(),
                                    metadata={"deliveries": [record]})
        self.assertNotIn("<script>", payload["html"])
        self.assertNotIn("private</script>", payload["text"])
        self.assertIn("Private artifact", payload["text"])

    def test_folder_only_notice_has_no_integrity_claim(self):
        from project_os_bridge.drive_delivery import record_folder
        self.enable()
        ident = self.terminal("SUCCEEDED")
        path = self.state / "logs" / ident
        path.mkdir(parents=True, exist_ok=True, mode=0o700)
        with patch.dict(os.environ, {"PROJECT_OS_JOB_EVIDENCE": str(path)}):
            self.assertTrue(record_folder("folder", resend.preferences(self.path)))
        with patch("project_os_bridge.drive_delivery.DrivePublisher", side_effect=AssertionError("No Drive client")):
            self.reconcile()
            self.reconcile()
        self.request.assert_called_once()
        payload = self.request.call_args.kwargs["payload"]
        for part in ("html", "text"):
            self.assertEqual(payload[part].count("https://drive.google.com/drive/folders/folder"), 1)
            self.assertNotIn("Verified Drive copy", payload[part])
            self.assertNotIn("SHA-256", payload[part])
        self.assertEqual(payload["to"], ["recipient@example.test"])

    def test_delivery_renderer_distinct_private_folders(self):
        record = {"file_id": "file", "folder": "folder-one", "name": "one.apk",
                  "size": 123, "sha256": "a" * 64}
        p = resend.email_body("jobs", "a"*32, "SUCCEEDED", self.now(),
                              metadata={"deliveries": [record, {**record, "file_id": "second",
                                        "folder": "folder-two", "name": "two.apk"}]})
        for part in ("html", "text"):
            for folder in ("folder-one", "folder-two"):
                self.assertEqual(p[part].count("https://drive.google.com/drive/folders/"+folder),1)
            self.assertNotIn("drive.google.com/file/d/", p[part])

    def test_legacy_receipt_never_replayed_after_format_change(self):
        self.enable()
        ident=self.terminal("SUCCEEDED")
        self.reconcile()
        prior=self.jobs.evidence("fixture",ident,None,0,8192)["notification"]
        self.jobs=Jobs(self.state)
        resend.set_preferences(self.path,"recipient@example.test",True,True,include_label=True)
        self.reconcile()
        self.request.assert_called_once()
        self.assertEqual(self.jobs.evidence("fixture",ident,None,0,8192)["notification"],prior)


if __name__ == "__main__":
    unittest.main()
