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

    def test_provider_error_category_only(self):
        connection = Mock()
        response = connection.getresponse.return_value
        response.status = 401
        response.read.return_value = json.dumps({"name": "restricted_api_key", "message": "private fixture"}).encode()
        with patch.object(resend.http.client, "HTTPSConnection", return_value=connection):
            result = resend.request("re_fixture_only", "GET", "/domains")
        self.assertEqual(result, {"status": 401, "accepted": False, "error": "restricted_api_key"})
        connection.close.assert_called_once()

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
