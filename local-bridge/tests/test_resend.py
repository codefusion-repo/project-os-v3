import unittest
from unittest.mock import patch, Mock
import json

from project_os_bridge import resend


class ResendVerificationTests(unittest.TestCase):
    def test_restricted_key_is_not_invalid_or_send_verified(self):
        for status, error, expected in (
            (401, "restricted_api_key", "query_restricted"),
            (403, "restricted_api_key", "query_restricted"),
            (401, "invalid_api_key", "credentials_rejected"),
            (401, None, "unconfirmed"),
            (429, None, "unconfirmed"),
            (200, None, "query_allowed"),
        ):
            with self.subTest(status=status, error=error):
                result = {"status": status, "accepted": status == 200}
                if error:
                    result["error"] = error
                with patch.object(resend, "request", return_value=result) as request:
                    actual = resend.verify("re_fixture_only")
                self.assertEqual(actual["verification"], expected)
                self.assertTrue(actual["configured"])
                self.assertFalse(actual["send_verified"])
                request.assert_called_once_with("re_fixture_only", "GET", "/domains")

    def test_sender_domain_is_bound_to_id_and_session_and_never_sends(self):
        ident = "01234567-aaaa-bbbb-cccc-0123456789ab"
        session = {"sender": "team@example.invalid", "api_key": "fixture"}
        domain = dict(id=ident, name="example.invalid", status="verified")
        for delta in ({"id": "other"}, {"name": "other.invalid"}, {"status": "pending"}, {}):
            connection = Mock()
            response = connection.getresponse.return_value
            response.status = 200
            response.read.return_value = json.dumps({**domain, **delta}).encode()
            with patch.object(resend.http.client, "HTTPSConnection", return_value=connection):
                result = resend.verify_domain(session, ident)
            self.assertEqual(result["accepted"], not delta)
            self.assertFalse(result["send_verified"])
            self.assertNotIn("invalid", json.dumps(result))
            self.assertEqual(connection.request.call_args.args[:2], ("GET", "/domains/" + ident))
        with self.assertRaises(ValueError):
            resend.verify_domain(session, "../untrusted")

    def test_provider_error_category_only(self):
        connection = Mock()
        response = connection.getresponse.return_value
        response.status = 401
        response.read.return_value = json.dumps({"name": "restricted_api_key", "message": "private fixture"}).encode()
        with patch.object(resend.http.client, "HTTPSConnection", return_value=connection):
            result = resend.request("re_fixture_only", "GET", "/domains")
        self.assertEqual(result, {"status": 401, "accepted": False, "error": "restricted_api_key"})
        connection.close.assert_called_once()

    def test_only_recognized_sender_domain_rejection_gets_a_safe_code(self):
        for payload, classified in (
            ({"name": "validation_error", "message": "The private.example domain is not verified."}, True),
            ({"name": "validation_error", "message": "You can only send testing emails to private@example.org"}, False),
            ({"name": "validation_error", "message": ["domain is not verified"]}, False),
            ({"name": "restricted_api_key", "message": "private"}, False),
        ):
            with self.subTest(payload=payload), patch.object(resend.http.client, "HTTPSConnection") as client:
                response = client.return_value.getresponse.return_value
                response.status = 403
                response.read.return_value = json.dumps(payload).encode()
                result = resend.request("re_fixture_only", "POST", "/emails")
                expected = {"status": 403, "accepted": False}
                if classified:
                    expected["error"] = "sender_domain_not_verified"
                self.assertEqual(result, expected)

    def test_send_response_contract_preserved(self):
        connection = Mock()
        response = connection.getresponse.return_value
        response.status = 200
        response.read.return_value = b'{"id":"fixture-message"}'
        with patch.object(resend.http.client, "HTTPSConnection", return_value=connection):
            self.assertEqual(resend.request("re_fixture_only", "POST", "/emails"),
                             {"status": 200, "accepted": True, "message_id": "fixture-message"})
            response.read.return_value = b"invalid json"
            with self.assertRaises(ValueError):
                resend.request("re_fixture_only", "POST", "/emails")
