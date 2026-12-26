"""Sending email through Brevo's web API.

Free hosts block the ports that email normally uses (SMTP), so messages go out as HTTPS requests."""

from __future__ import annotations

import logging
import time
from concurrent.futures import Future, ThreadPoolExecutor

import httpx

log = logging.getLogger(__name__)
API = "https://api.brevo.com/v3"
PAUSE = 300  # seconds during which `working` stays false after a failure


class MailError(Exception):
    pass


class Mailer:
    def __init__(self, api_key: str, sender: str = "", transport: httpx.BaseTransport | None = None):
        self._client = httpx.Client(headers={"api-key": api_key.strip(), "accept": "application/json"}, timeout=20, transport=transport)
        self._sender = sender.strip()
        self._queue = ThreadPoolExecutor(1, thread_name_prefix="mail")
        self._failed = 0.0

    @property
    def working(self) -> bool:
        """False for a while after a message couldn't be sent, so that people aren't left waiting for it."""
        return not self._failed or time.monotonic() - self._failed > PAUSE

    def in_background(self, job, *args) -> Future:
        """Run a job that sends mail. A failure is logged, because nobody waits for the result."""
        def run():
            try:
                job(*args)
            except Exception as exc:
                self._failed = time.monotonic()
                log.error("Email doesn't work: %s", exc)
        return self._queue.submit(run)

    def check(self) -> None:
        """Find out at start whether the key and the sender work, instead of when the first person needs it."""
        domain = self._from().partition("@")[2]
        if self._call("GET", "/account").get("relay", {}).get("enabled") is False:
            log.warning("Brevo hasn't switched on transactional email for this account yet")
        log.info("Email is ready, with a sender at %s", domain)

    def send(self, to: str, subject: str, text: str, html: str) -> None:
        self._call("POST", "/smtp/email", {
            "sender": {"name": "DocuMind", "email": self._from()}, "to": [{"email": to}],
            "subject": subject, "textContent": text, "htmlContent": html})
        self._failed = 0.0

    def _from(self) -> str:
        """The sender from the settings, or the first address that is confirmed in the Brevo account."""
        if not self._sender:
            senders = self._call("GET", "/senders").get("senders", [])
            self._sender = next((s["email"] for s in senders if s.get("active")), "")
            if not self._sender:
                raise MailError("the Brevo account has no confirmed sender")
        return self._sender

    def _call(self, method: str, path: str, body: dict | None = None) -> dict:
        for last in (False, True):
            try:
                response = self._client.request(method, API + path, json=body)
            except httpx.ConnectError as exc:  # nothing was sent, so trying again can't send a message twice
                if last:
                    raise MailError(f"Brevo can't be reached ({exc})") from None
                time.sleep(1)
                continue
            except httpx.HTTPError as exc:
                raise MailError(f"Brevo didn't answer ({type(exc).__name__})") from None
            break
        if response.is_error:
            raise MailError(f"Brevo answered {response.status_code}: {response.text[:300]}")
        return response.json() if response.content else {}

    def close(self) -> None:
        self._queue.shutdown(wait=False, cancel_futures=True)
