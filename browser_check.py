"""Exercise the real UI and a loopback SMTP receiver using synthetic claims."""

import argparse
import io
import os
import re
import secrets
import socket
from contextlib import contextmanager
from email import policy
from email.parser import BytesParser
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
from unittest.mock import patch

import requests
from aiosmtpd.controller import Controller
from dotenv import dotenv_values
from PIL import Image
from playwright.sync_api import sync_playwright
from waitress import create_server

from analysis_service import analyze
from app import create_app
from evaluate_receipts import fixtures


class Inbox:
    def __init__(self):
        self.messages = []
        self.recipients = []

    async def handle_DATA(self, server, session, envelope):
        self.recipients.append(tuple(envelope.rcpt_tos))
        self.messages.append(
            BytesParser(policy=policy.default).parsebytes(envelope.content)
        )
        return "250 OK"


@contextmanager
def local_server(application):
    server = create_server(application, host="127.0.0.1", port=0)
    thread = Thread(target=server.run, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.effective_port}"
    finally:
        server.close()
        thread.join(3)


def main(live=False, screenshots=False, automatic=False):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    password = secrets.token_urlsafe(18)
    key = dotenv_values(".env").get("OPENROUTER_API_KEY") if live else "synthetic"
    if not key:
        raise SystemExit("Live key missing")
    addresses = ["avery@example.invalid", "rowan@example.invalid"]
    env = {
        "AUTO_APPROVE_MATCHED": "1" if automatic else "0",
        "SMTP_HOST": "127.0.0.1",
        "SMTP_PORT": str(port),
        "SMTP_USER": "",
        "SMTP_PASSWORD": "",
        "MAIL_FROM": "desk@example.invalid",
        "MAIL_DOMAIN": "example.invalid",
        "MAIL_ALLOWED_RECIPIENTS": ",".join(addresses),
        "OPENROUTER_API_KEY": key,
    }
    cases = list(fixtures())
    costs = []
    evidence: dict[str, tuple[dict, str]] = {}

    def provider(claim, image, policy, key):
        if claim["merchant"] == "Offline Test":
            raise requests.Timeout()
        if live:
            result, usage = analyze(claim, image, policy, key)
            costs.append(usage["cost"])
            return result, usage
        truth, label = evidence[claim["merchant"]]
        return dict(
            **truth, recommendation=label, evidence="Synthetic provider fixture."
        ), {}

    inbox = Inbox()
    smtp = Controller(inbox, hostname="127.0.0.1", port=port)
    smtp.start()
    try:
        with (
            patch.dict(os.environ, env),
            TemporaryDirectory(dir=".") as tmp,
            local_server(
                create_app(Path(tmp) / "claims.db", password, provider)
            ) as base,
            sync_playwright() as pw,
        ):
            browser = pw.chromium.launch()
            employee = browser.new_page(viewport={"width": 1320, "height": 960})
            review = browser.new_page(viewport={"width": 1320, "height": 960})
            denied = employee.goto(base + "/review")
            assert denied and denied.status == 403
            review.goto(base + "/login")
            review.locator("[name=password]").fill(password)
            review.get_by_role("button", name="Open review desk").click()

            def submit(i, kind="png", address=0, merchant=None, check_policy=False):
                claim, truth, img, label = cases[i]
                claim = claim.copy()
                if merchant:
                    claim["merchant"] = merchant
                evidence[claim["merchant"]] = truth, label
                employee.goto(base)
                for k, value in dict(
                    name=["Avery Vale", "Rowan Lane"][address],
                    email=addresses[address],
                    **claim,
                ).items():
                    element = employee.locator(f"[name={k}]")
                    if k in ("currency", "category"):
                        element.select_option(value)
                    else:
                        element.fill(value)
                if check_policy:
                    for blocked, explanation in [
                        ("personal@external.invalid", "outside the recipient policy"),
                        ("unlisted@example.invalid", "has not been approved"),
                    ]:
                        employee.locator("[name=email]").fill(blocked)
                        employee.get_by_role("button", name="Submit claim").click()
                        assert explanation in employee.get_by_role("alert").inner_text()
                        assert (
                            employee.locator("[name=merchant]").input_value()
                            == claim["merchant"]
                        )
                    employee.locator("[name=email]").fill(addresses[address])
                if kind:
                    if kind in ("pdf", "jpeg"):
                        out = io.BytesIO()
                        Image.open(io.BytesIO(img)).convert("RGB").save(
                            out, kind.upper()
                        )
                        img = out.getvalue()
                    employee.locator("[name=receipt]").set_input_files(
                        {
                            "name": "receipt." + kind,
                            "mimeType": "application/pdf"
                            if kind == "pdf"
                            else "image/" + kind,
                            "buffer": img,
                        }
                    )
                employee.get_by_role("button", name="Submit claim").click(timeout=45000)
                ref = employee.locator(".panel h2").inner_text()
                assert re.fullmatch(r"EX-[A-F0-9]{12}", ref)
                expected_status = (
                    "Approved" if automatic and check_policy else "Pending"
                )
                assert employee.locator(".tag").inner_text() == expected_status
                if automatic:
                    assert ref in inbox.messages[-1].get_content()
                    assert inbox.recipients[-1] == (addresses[address],)
                    if expected_status == "Pending":
                        assert (
                            "Processing may take longer"
                            in inbox.messages[-1].get_content()
                        )
                        assert (
                            "finance review queue"
                            in employee.locator("main").inner_text()
                        )
                    else:
                        assert "was approved" in inbox.messages[-1].get_content()
                review.goto(base + "/review/" + ref)
                return ref

            if screenshots:
                employee.goto(base)
                employee.screenshot(path="docs/submission.png", full_page=True)
            first = submit(0, "pdf", check_policy=True)
            assert "Receipt assessment available" in review.locator("main").inner_text()
            assert "None identified" in review.locator("main").inner_text()
            denied = employee.goto(base + "/review/" + first + "/receipt")
            assert denied and denied.status == 403
            assert (
                employee.request.post(base + "/review/" + first + "/decision").status
                == 403
            )
            if screenshots:
                review.screenshot(path="docs/evidence.png", full_page=True)

            def decide(decision, reason, addr, ref):
                review.locator("[name=reason]").fill(reason)
                review.get_by_role("button", name=decision, exact=True).click()
                assert "Accepted by SMTP" in review.locator("main").inner_text()
                mail = inbox.messages[-1]
                assert str(mail["To"]) == addresses[addr]
                assert inbox.recipients[-1] == (addresses[addr],)
                body = mail.get_content()
                for expected in (
                    reason,
                    ref,
                    ["Avery Vale", "Rowan Lane"][addr],
                    "approved" if decision == "Approve" else "rejected",
                ):
                    assert expected in body
                assert ("CHF 42.00" if addr == 0 else "CHF 35.00") in body

            if automatic:
                assert (
                    "Automatic policy recorded decision"
                    in review.locator("main").inner_text()
                )
            else:
                decide(
                    "Approve", "Rail fare matches the supplier visit receipt.", 0, first
                )
            second = submit(6, "jpeg", 1)
            assert (
                "amount"
                in review.locator("h3", has_text="mismatched fields")
                .locator("xpath=following-sibling::p[1]")
                .inner_text()
            )
            review.get_by_role("button", name="Reject", exact=True).click()
            assert review.locator("[name=reason]").evaluate("e => !e.checkValidity()")
            decide(
                "Reject",
                "The submitted fare differs from the receipt total.",
                1,
                second,
            )
            submit(19)
            assert (
                "Overall expense limit exceeded" in review.locator("main").inner_text()
            )
            submit(5, None)
            assert "Missing mandatory receipt" in review.locator("main").inner_text()
            submit(14)
            assert "needs review" in review.locator("main").inner_text()
            submit(0)
            assert "Possible duplicate claim" in review.locator("main").inner_text()
            submit(2, merchant="Offline Test")
            assert "Provider failed" in review.locator("main").inner_text()
            submit(20)
            assert "needs review" in review.locator("main").inner_text()
            review.goto(base + "/review")
            assert len(inbox.messages) == (9 if automatic else 2)
            if screenshots:
                review.screenshot(path="docs/review.png", full_page=True)
            review.locator("[name=q]").fill("Pine Taxi")
            review.locator("[name=status]").select_option("Rejected")
            review.get_by_role("button", name="Filter").click()
            assert (
                review.locator("tbody tr").count() == 1
                and second in review.locator("tbody").inner_text()
            )
            employee.set_viewport_size({"width": 375, "height": 812})
            employee.goto(base)
            assert employee.evaluate(
                "document.documentElement.scrollWidth <= innerWidth"
            )
            browser.close()
            print(
                f"12 scenarios passed. SMTP messages {len(inbox.messages)}. Live calls {len(costs)}. Provider USD {sum(costs):.9f}"
            )
    finally:
        smtp.stop()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--live", action="store_true")
    parser.add_argument("--screenshots", action="store_true")
    parser.add_argument("--automatic", action="store_true")
    args = parser.parse_args()
    main(args.live, args.screenshots, args.automatic)
