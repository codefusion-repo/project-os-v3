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

    def terminal(self, state):
        ident = self.jobs.submit("fixture", ["true"], str(self.root), state.lower())["job_id"]
        if state == "CANCELLED":
            self.jobs.cancel("fixture", ident)
        else:
            self.assertEqual(self.jobs.claim()["id"], ident)
            self.jobs.finish(ident, state, cleanup="confirmed", exit_code=0 if state=="SUCCEEDED" else 1)
        return ident

    def poll(self):
        resend.poll_notifications(self.jobs, path=self.path)

    def test_opt_in_no_history_and_session_preserved(self):
        ident = self.terminal("SUCCEEDED")
        self.poll()
        self.enable()
        self.poll()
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
        for _ in range(8):
            self.poll()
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

    def test_lost_response_is_not_replayed_even_after_restart(self):
        self.enable()
        ident = self.terminal("SUCCEEDED")
        self.request.side_effect = TimeoutError("private")
        self.poll()
        self.jobs = Jobs(self.state)
        self.poll()
        self.request.assert_called_once()
        self.assertEqual(self.jobs.get("fixture", ident)["state"], "SUCCEEDED")
        self.assertEqual(resend.notification_status(self.state,"jobs",ident,"SUCCEEDED")["outcome"],"UNCONFIRMED")

    def test_rejection_and_malformed_provider_id(self):
        self.enable()
        ident = self.terminal("FAILED")
        self.request.return_value = {"status":403,"accepted":False,"error":"private"}
        self.poll()
        self.assertEqual(resend.notification_status(self.state,"jobs",ident,"FAILED")["outcome"],"REJECTED")
        ident = self.terminal("CANCELLED")
        self.request.return_value = {"status":200,"accepted":True,"message_id":"invalid private value"}
        self.poll()
        self.assertEqual(resend.notification_status(self.state,"jobs",ident,"CANCELLED")["outcome"],"UNCONFIRMED")
        self.poll()
        self.assertEqual(self.request.call_count,2)

    def test_preference_change_does_not_redirect_old_events(self):
        self.enable()
        ident = self.terminal("SUCCEEDED")
        resend.set_preferences(self.path,"new@example.test",True,True)
        self.poll()
        self.request.assert_not_called()
        ident2 = self.terminal("FAILED")
        self.poll()
        self.request.assert_called_once()
        self.assertEqual(self.request.call_args.kwargs["payload"]["to"],["new@example.test"])
        self.assertNotEqual(ident,ident2)

    def test_unsafe_receipt_prevents_post(self):
        self.enable()
        ident = self.terminal("SUCCEEDED")
        outside = self.root / "outside"
        outside.write_text("unchanged")
        (self.state/"notifications").symlink_to(self.root)
        self.poll()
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
        service.store.mkdir(mode=0o700)
        record=self.maintenance_record()
        m.save(service.active,record)
        # Host runner loads the old reviewed stdlib sender before replacing venv.
        sender=runpy.run_path(str(Path(resend.__file__)),init_globals={
            "read_json":m.read_json,"save":m.save,"private_dir":m.private_dir,
            "maintenance_records":m.maintenance_records})["notify_maintenance"]
        sender.__globals__["request"]=self.request
        self.assertTrue(sender(self.state,record,path=self.path))
        self.poll()
        self.request.assert_called_once()
        self.assertEqual(service.public_status(record)["notification"]["outcome"],"ACCEPTED")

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
        run_pending(self.jobs,enabled=lambda:True,notify=self.poll)
        self.assertEqual(self.jobs.get("fixture",ident)["state"],"SUCCEEDED")
        self.request.assert_called_once()

    def test_invalid_preferences_do_not_break_status_or_session(self):
        m.save(self.path.with_name("notifications.json"),{"invalid":True})
        self.poll()
        self.request.assert_not_called()
        self.enable()
        self.assertTrue(resend.preferences(self.path)["jobs"])
        self.assertEqual(resend.config(self.path)["api_key"],"re_fixture_only")


if __name__ == "__main__":
    unittest.main()
