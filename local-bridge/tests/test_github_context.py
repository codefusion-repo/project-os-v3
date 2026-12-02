import unittest
from unittest.mock import Mock

from project_os_bridge.github_context import read_context

REPO = "owner/repo"
BASE = "https://api.github.com/repos/" + REPO


def issue(number, comments=0, **extra):
    return {"number": number, "title": "Fixture title", "body": "Public fixture body",
            "state": "open", "comments": comments, "url": f"{BASE}/issues/{number}",
            "repository_url": BASE, **extra}


def comment(number, ident):
    return {"id": ident, "issue_url": f"{BASE}/issues/{number}",
            "url": f"{BASE}/issues/comments/{ident}", "body": "Fixture comment"}


def response(data):
    return {"complete": True, "data": data}


class GithubContextTests(unittest.TestCase):
    def test_grouped_paths_only_and_native_denial(self):
        request = Mock(side_effect=[response(issue(10, comments=1)), response([comment(10, 123)]),
                                    {"complete": False, "error": "GH_FORBIDDEN", "http_status": 403}])
        result = read_context(REPO, [10, 11, 10], request=request)
        self.assertEqual(result["incomplete_numbers"], [11])
        self.assertTrue(result["issues"][10]["complete"])
        self.assertFalse(result["complete"])
        self.assertTrue(result["untrusted_content"])
        self.assertEqual(result["issues"][10]["comments"][0]["source_url"],
                         f"https://github.com/{REPO}/issues/10#issuecomment-123")
        self.assertEqual(result["issues"][11]["issue"]["http_status"], 403)
        self.assertEqual([call.args for call in request.call_args_list], [
            (None, f"repos/{REPO}/issues/10"), (None, f"repos/{REPO}/issues/10/comments?per_page=100&page=1"),
            (None, f"repos/{REPO}/issues/11")])

    def test_pr_and_wrong_repository_are_excluded(self):
        request = Mock(side_effect=[response(issue(10, pull_request={})),
                                    response(issue(11, repository_url=BASE + "-wrong"))])
        result = read_context(REPO, [10, 11], request=request)
        self.assertEqual(result["incomplete_numbers"], [10, 11])
        self.assertEqual(result["issues"][10]["issue"]["error"], "NOT_AN_ISSUE")
        self.assertEqual(result["issues"][11]["issue"]["error"], "RESOURCE_MISMATCH")
        self.assertEqual(request.call_count, 2)
        with self.assertRaisesRegex(ValueError, "INVALID_REPOSITORY"):
            read_context("owner/..", [1], request=request)

    def test_pagination_and_missing_comment_count(self):
        first = [comment(10, n + 1) for n in range(100)]
        request = Mock(side_effect=[response(issue(10, comments=103)), response(first), response([comment(10, 101)])])
        result = read_context(REPO, [10], request=request)
        self.assertEqual(len(result["issues"][10]["comments"]), 101)
        self.assertEqual(result["issues"][10]["comments_error"], "COUNT_MISMATCH")
        self.assertEqual(result["incomplete_numbers"], [10])

    def test_rate_limit_preserves_partial_issue_and_short_circuits_batch(self):
        request = Mock(side_effect=[response(issue(10, comments=1)),
                                    {"complete": False, "error": "GH_RATE_LIMIT", "http_status": 429}])
        result = read_context(REPO, [10, 11], request=request)
        self.assertEqual(result["incomplete_numbers"], [10, 11])
        self.assertTrue(result["issues"][10]["issue"]["complete"])
        self.assertEqual(result["issues"][10]["comments_error"], "GH_RATE_LIMIT")
        self.assertEqual(result["issues"][11]["issue"]["error"], "GH_RATE_LIMIT")
        self.assertEqual(request.call_count, 2)
