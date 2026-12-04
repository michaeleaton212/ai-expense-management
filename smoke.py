"""Deploy and exercise both decisions on an isolated local Camunda 7 Run engine."""

import argparse
import os
from email import message_from_bytes
from pathlib import Path
from queue import Queue
from unittest.mock import patch
from urllib.parse import urlsplit

import requests
from aiosmtpd.controller import Controller

from worker import LOCAL, run_once


class Inbox:
    def __init__(self):
        self.mail: Queue[bytes] = Queue()

    async def handle_DATA(self, server, session, envelope):
        self.mail.put(envelope.content)
        return "250 OK"


def smoke(base: str, port: int) -> None:
    if urlsplit(base).hostname not in LOCAL:
        raise ValueError("Use an isolated local engine")
    client = requests.Session()

    def api(method, path, **kwargs):
        response = client.request(method, base + path, timeout=10, **kwargs)
        response.raise_for_status()
        return response

    files = {p.name: (p.name, p.read_bytes()) for p in Path("workflow").iterdir()}
    deployment = api(
        "POST",
        "/deployment/create",
        files=files,
        data={"deployment-name": "synthetic-expense-smoke"},
    ).json()
    definition = next(iter(deployment["deployedProcessDefinitions"]))
    inbox = Inbox()
    sink = Controller(
        inbox,
        hostname="127.0.0.1",
        port=port,
        ready_timeout=15,
        server_hostname="localhost",
    )
    try:
        sink.start()
        for amount, decision, expected, note in [
            (1000, "approve", "genehmigt", "konfiguriert"),
            (1001, "reject", "abgelehnt", "1000 CHF"),
        ]:
            recipient = decision + "@example.invalid"
            inputs = {
                "mitarbeiterName": "Synthetic Tester",
                "mitarbeiterEmail": recipient,
                "spesenZweck": "Synthetic rail fare",
                "spesenBetrag": amount,
            }
            variables = {
                k: {"value": v, "type": "Long" if isinstance(v, int) else "String"}
                for k, v in inputs.items()
            }
            instance = api(
                "POST",
                f"/process-definition/{definition}/start",
                json={"variables": variables},
            ).json()["id"]
            run_once(client, base, "expense-smoke")
            (task,) = api("GET", "/task", params={"processInstanceId": instance}).json()
            assessment = api(
                "GET", f"/process-instance/{instance}/variables/assessmentNote"
            ).json()
            assert note in assessment["value"]
            api(
                "POST",
                f"/task/{task['id']}/complete",
                json={
                    "variables": {
                        "reviewDecision": {"type": "String", "value": decision},
                        "filialleiterKommentar": {
                            "type": "String",
                            "value": "Synthetic review",
                        },
                    }
                },
            )
            run_once(client, base, "expense-smoke")
            mail = message_from_bytes(inbox.mail.get(timeout=3))
            assert mail["To"] == recipient
            body = mail.get_payload(decode=True)
            assert isinstance(body, bytes) and expected in body.decode()
            assert (
                api("GET", f"/history/process-instance/{instance}").json()["state"]
                == "COMPLETED"
            )
            print(
                f"PASS  CHF {amount}, {decision}, local SMTP delivery, process completed"
            )
    finally:
        sink.stop(no_assert=True)
        api("DELETE", f"/deployment/{deployment['id']}", params={"cascade": "true"})
        client.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--engine", default="http://127.0.0.1:8080/engine-rest")
    parser.add_argument("--smtp-port", default=18025, type=int)
    args = parser.parse_args()
    with patch.dict(
        os.environ,
        {
            "MISTRAL_API_KEY": "",
            "AI_PROVIDER": "mistral",
            "SMTP_HOST": "127.0.0.1",
            "SMTP_PORT": str(args.smtp_port),
            "SMTP_USER": "",
            "SMTP_PASSWORD": "",
            "MAIL_DOMAIN": "example.invalid",
            "MAIL_ALLOWED_RECIPIENTS": "approve@example.invalid,reject@example.invalid",
            "MAIL_FROM": "expenses@example.invalid",
        },
    ):
        smoke(args.engine, args.smtp_port)
