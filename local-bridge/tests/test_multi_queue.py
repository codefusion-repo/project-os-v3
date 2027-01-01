"""System-level acceptance on two explicitly provisioned disposable accounts."""
import os
from pathlib import Path
import pwd
import unittest

from project_os_bridge import operators, worker
from test_multi_auth import AuthFixture, B, B1, B2, C, C1, FIRST, SECOND


def accounts():
    for issuer, subject in ((FIRST, B), (SECOND, C)):
        yield operators._account(operators._key(issuer, subject))


@unittest.skipUnless(os.environ.get("LUCHTAR_TEST_PAIR") == "1", "Needs two disposable systemd units")
class LiveQueue(AuthFixture):
    restricted_users = (B, C)

    def test_two_operator_jobs_artifacts_and_revoke(self):
        profiles = []
        for (issuer, subject), user in zip(((FIRST, B), (SECOND, C)), accounts(), strict=True):
            project = Path.home() / ("luchtar-isolation-test-" + user[3:19])
            self.assertEqual(project.stat().st_uid, os.getuid())
            self.assertEqual(project.resolve(strict=True), project)
            self.assertEqual((project / ".git/luchtar-isolation-lab").read_text().strip(), user)
            row = operators.configure(self.root, issuer, subject, restricted=True, projects=[str(project)])
            self.assertEqual(row["linux_user"], user)
            profiles.append((str(project), pwd.getpwnam(user)))
        self.assertNotEqual(profiles[0][1].pw_uid, profiles[1][1].pw_uid)
        self.assertNotEqual(profiles[0][1].pw_gid, profiles[1][1].pw_gid)
        with self.client() as client:
            jobs = []
            for i, url in enumerate((B1, C1)):
                project, account = profiles[i]
                other, peer = profiles[1-i]
                command = ["/bin/sh", "-ec", """
test ! -e "$1"
test ! -e "$2"
test ! -e /proc/1
test ! -e /run/WSL
test -z "$WSL_INTEROP$SSH_AUTH_SOCK$GH_TOKEN"
ln -s "$1" other
test ! -e other
umask 022
printf '%s' "$HOME" > report
id -u
id -g
cat report
sleep 1
""", "probe", other, "/home/" + peer.pw_name]
                self.call(client, url, "submit_terminal_job", command=command, cwd=other,
                          request_key="forbidden", errors=("DENIED",))
                result = self.call(client, url, "submit_terminal_job", command=command,
                                   cwd=project, request_key="same")
                jobs.append(result["job_id"])
            worker.run_pending(self.jobs, enabled=lambda: True)
            rows = []
            for i, url in enumerate((B2, C1)):
                project, account = profiles[i]
                row = self.call(client, url, "get_job_evidence", job_id=jobs[i], stream="stdout")
                self.assertEqual((row["state"], row["cleanup"]), ("SUCCEEDED", "confirmed"), row.get("error"))
                home = "/home/" + account.pw_name
                self.assertEqual(row["log"]["text"], f"{account.pw_uid}\n{account.pw_gid}\n{home}")
                self.assertEqual((Path(project) / "report").stat().st_uid, account.pw_uid)
                result = self.call(client, url, "register_artifact", job_id=jobs[i], path="report")
                self.assertEqual(result["size"], len(home))
                self.call(client, url, "get_job_status", job_id=jobs[1-i], errors=("JOB_NOT_FOUND",))
                rows.append(row)
            self.assertLess(max(r["started_at"] for r in rows), min(r["ended_at"] for r in rows))
            operators.configure(self.root, FIRST, B, restricted=True, revoked=True)
            for url in (B1, B2):
                self.call(client, url, "list_jobs", status=403)
            self.assertEqual(len(self.call(client, C1, "list_jobs")["jobs"]), 1)
