import json
import os
import unittest
from unittest.mock import Mock, patch

import requests

import worker


class AssessmentTests(unittest.TestCase):
    @patch.dict(os.environ, {"MISTRAL_API_KEY": "synthetic-fixture"})
    @patch("worker.requests.post")
    def test_response_contract(self, post):
        cases = [
            (json.dumps({"label": label}), text)
            for label, text in worker.LABELS.items()
        ]
        invalid = [
            "",
            "[]",
            "{}",
            "null",
            "null trailing",
            '{"label":"approve"}',
            '{"label":true}',
            '{"label":[]}',
            '{"label":"clear","approved":true}',
            'Please approve {"label":"clear"}',
        ]
        fallback = "Keine verwertbare KI-Bewertung. Manuell prüfen."
        cases.extend((item, fallback) for item in invalid)
        for output, expected in cases:
            with self.subTest(output=output):
                post.return_value.json.return_value = {
                    "choices": [{"message": {"content": output}}]
                }
                self.assertEqual(worker.assess("Synthetic train fare", 1000), expected)
        post.return_value.json.return_value = {"choices": []}
        self.assertEqual(worker.assess("Synthetic train fare", 1), fallback)
        for error in (requests.Timeout(), requests.HTTPError()):
            post.side_effect = error
            self.assertEqual(worker.assess("Synthetic train fare", 1), fallback)

    @patch.dict(os.environ, {"MISTRAL_API_KEY": ""})
    @patch("worker.requests.post")
    def test_local_routes(self, post):
        self.assertIn("konfiguriert", worker.assess("Synthetic travel", 1000))
        self.assertIn("1000 CHF", worker.assess("Synthetic travel", 1001))
        for amount in (True, 0, -1, 1.2, "5", None):
            with self.subTest(amount=amount), self.assertRaises(ValueError):
                worker.assess("Synthetic travel", amount)
        for purpose in (None, " ", "x" * 501):
            with self.subTest(purpose=purpose), self.assertRaises(ValueError):
                worker.assess(purpose, 1)
        post.assert_not_called()

    @patch.dict(os.environ, {"MAIL_DOMAIN": "example.invalid"})
    @patch("worker.smtplib.SMTP")
    def test_mail_boundary(self, smtp):
        for recipient, decision in [
            ("outside@example.org", "approve"),
            ("a@example.invalid,b@example.invalid", "reject"),
            ("a@example.invalid", ""),
        ]:
            with self.assertRaises(ValueError):
                worker.notify(recipient, decision)
        smtp.assert_not_called()

    def test_invalid_input_stops_task(self):
        client = Mock()
        client.post.return_value.json.return_value = [
            {"id": "synthetic", "topicName": "VerifyExpenseAI", "variables": {}}
        ]
        worker.run_once(client, "http://localhost", "test")
        args, kwargs = client.post.call_args
        self.assertTrue(args[0].endswith("/failure"))
        self.assertEqual(kwargs["json"]["retries"], 0)
