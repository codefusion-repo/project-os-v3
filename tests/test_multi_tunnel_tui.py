"""Local operator controls remain explicit and work with a retained Bridge."""
from pathlib import Path
from runpy import run_path
import unittest
from unittest.mock import Mock

Administration = run_path(str(Path(__file__).resolve().parents[1] / "tools/administration_tui.py"))["Administration"]


class TunnelMenuTests(unittest.TestCase):
    url = "https://api.openai.com/v1/mcp/fixture"

    def setUp(self):
        self.admin = Administration.__new__(Administration)
        self.admin.ui = Mock()
        self.admin.ui.confirm.return_value = True
        self.admin.action = Mock()
        self.status = dict(service={"active": "inactive"}, revision="a" * 40, prepared=True,
                           maintenance_state="idle", browser_global=True)
        self.row = dict(name="Prueba", state="stopped", enabled=False, browser=False)
        self.policy = dict(restricted=True, revoked=False, linux_user="fixture", projects=["/example"],
                           prepared=[], integrations=["github"])

    def test_existing_runtime_and_principal_keep_only_tunnel_controls(self):
        self.admin.ui.menu.return_value = "back"
        self.assertEqual(self.admin.tunnel_access(self.row), [])
        for row in (self.row, dict(self.row, issuer="fixture", subject="user_A", configured=False, operator=None)):
            self.admin.tunnel_action("manage-tunnel", self.status, self.url, {self.url: row})
            self.assertNotIn("operator-tunnel", dict(self.admin.ui.menu.call_args.args[1]))
        self.admin.action.assert_not_called()

    def test_operator_menu_shows_effective_access_and_uses_stopped_service(self):
        row = dict(self.row, issuer="fixture", subject="user_B", configured=True, operator=self.policy)
        self.admin.ui.menu.return_value = "operator-tunnel"
        self.admin.tunnel_action("manage-tunnel", self.status, self.url, {self.url: row})
        lines = self.admin.ui.menu.call_args.kwargs["descriptions"]
        for expected in ("user_B", "Sin administración", "pendiente de preparación", "github", "inactivas"):
            self.assertIn(expected, str(lines))
        self.admin.action.assert_called_once_with("operator-tunnel", self.url)
        self.admin.action.reset_mock()
        self.admin.tunnel_action("manage-tunnel", dict(self.status, active_jobs=1), self.url, {self.url: row})
        self.admin.action.assert_not_called()

    def test_revoked_operator_blocks_individual_and_bulk_grant(self):
        operator = dict(self.policy, revoked=True)
        row = dict(self.row, operator=operator)
        self.assertEqual(self.admin.tunnel_controls(self.status, [row]), [])
        self.assertEqual(self.admin.tunnel_controls(self.status, [row, self.row]), [])
        self.assertIn("grant-tunnel", dict(self.admin.tunnel_controls(self.status, [self.row])))
