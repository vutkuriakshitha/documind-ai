"""Forgotten passwords by email. Brevo is replaced by a function that keeps the messages."""

import json
import re

import httpx
import pytest
from fastapi.testclient import TestClient

from documind.accounts import Accounts
from documind.api import create_app
from documind.jobs import clean_up
from documind.mail import MailError, Mailer
from documind.pipeline import DocuMind
from tests.conftest import make_settings, visitor

OLD, NEW = "seven quiet lanterns", "nine paper sailboats"


class Brevo:
    """What the service would answer, and what it was asked to send."""

    def __init__(self):
        self.messages, self.keys, self.answer = [], set(), None

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.keys.add(request.headers["api-key"])
        if self.answer:
            return self.answer
        if request.url.path == "/v3/account":
            return httpx.Response(200, json={"relay": {"enabled": True}})
        if request.url.path == "/v3/senders":
            return httpx.Response(200, json={"senders": [{"email": "old@site.example", "active": False}, {"email": "hello@site.example", "active": True}]})
        assert (request.method, request.url.path) == ("POST", "/v3/smtp/email")
        self.messages.append(json.loads(request.content))
        return httpx.Response(201, json={"messageId": "1"})


@pytest.fixture(scope="module")
def mail_app(tmp_path_factory):
    brevo = Brevo()
    settings = make_settings(tmp_path_factory.mktemp("mail"), public_mode=True, brevo_api_key="secret", site_url="https://site.example/")
    app = create_app(DocuMind(settings))
    app.state.site.mailer = Mailer("secret", transport=httpx.MockTransport(brevo))
    with TestClient(app):
        yield app, brevo


@pytest.fixture(autouse=True)
def healthy(request):
    if "mail_app" in request.fixturenames:
        app, brevo = request.getfixturevalue("mail_app")
        brevo.answer, app.state.site.mailer._failed = None, 0.0
        brevo.messages.clear()


def join(app, address, email, name="Ann"):
    browser = visitor(app, address)
    made = browser.post("/api/account/signup", json={"name": name, "email": email, "password": OLD})
    assert made.status_code == 201 and "recovery_code" not in made.json()
    return browser


def ask_for_link(app, brevo, address, email):
    """The secret part of the link in the email, or None if none was sent."""
    before = len(brevo.messages)
    res = visitor(app, address).post("/api/account/forgot", json={"email": email})
    assert res.status_code == 202 and res.json() == {"sent": True, "minutes": 30}, res.text
    app.state.site.mailer.in_background(lambda: None).result(10)
    if len(brevo.messages) == before:
        return None
    return re.search(r"https://site\.example/new-password#([\w-]{43})\n", brevo.messages[-1]["textContent"])[1]


def test_a_forgotten_password_is_reset_by_email(mail_app):
    app, brevo = mail_app
    laptop = join(app, "10.2.0.1", "ann@example.com", name="<b>Buy now</b> evil.example")
    key = laptop.post("/api/account/keys", json={"name": "script"}).json()["key"]
    first, token = (ask_for_link(app, brevo, "10.2.0.2", e) for e in ("ann@example.com", " ANN@example.com "))

    message = brevo.messages[-1]
    assert message["to"] == [{"email": "ann@example.com"}] and message["sender"] == {"name": "DocuMind", "email": "hello@site.example"}
    assert f'href="https://site.example/new-password#{token}"' in message["htmlContent"] and brevo.keys == {"secret"}
    assert "evil.example" not in json.dumps(message)  # names are chosen by whoever signs up

    phone = visitor(app, "10.2.0.3")
    weak = phone.post("/api/account/new-password", json={"token": token, "password": "short"})
    assert weak.status_code == 400 and weak.json()["field"] == "password"  # and the link still works
    done = phone.post("/api/account/new-password", json={"token": token, "password": NEW})
    assert done.status_code == 200 and done.json()["user"]["email"] == "ann@example.com"
    assert phone.get("/api/account").json()["user"]

    # Everything that gave access before has ended, including the earlier link.
    assert laptop.get("/api/account").json()["user"] is None
    assert laptop.get("/api/documents", headers={"authorization": f"Bearer {key}"}).status_code == 401
    for used in (token, first):
        again = visitor(app, "10.2.0.4").post("/api/account/new-password", json={"token": used, "password": "four bright kettles"})
        assert again.status_code == 400 and "already used" in again.json()["detail"]
    log_in = lambda password: visitor(app, "10.2.0.5").post("/api/account/login", json={"email": "ann@example.com", "password": password}).status_code
    assert (log_in(OLD), log_in(NEW)) == (400, 200)


def test_the_answer_does_not_tell_who_has_an_account(mail_app):
    app, brevo = mail_app
    assert ask_for_link(app, brevo, "10.2.1.1", "nobody@example.com") is None
    assert visitor(app, "10.2.1.1").post("/api/account/forgot", json={"email": "not an address"}).json()["field"] == "email"


def test_links_expire(mail_app):
    app, brevo = mail_app
    join(app, "10.2.2.1", "late@example.com")
    token, db = ask_for_link(app, brevo, "10.2.2.1", "late@example.com"), app.state.site.service.db
    assert db.value("SELECT count(*) FROM password_resets WHERE token=?", (token,)) == 0  # only its hash is stored
    db.run("UPDATE password_resets SET expires_at = expires_at - 1801")
    assert visitor(app, "10.2.2.2").post("/api/account/new-password", json={"token": token, "password": NEW}).status_code == 400
    clean_up(app.state.site.service)
    assert db.value("SELECT count(*) FROM password_resets") == 0


@pytest.mark.parametrize("change", ["email", "password"])
def test_changing_the_email_or_password_cancels_links(mail_app, change):
    app, brevo = mail_app
    browser = join(app, "10.2.3.1", f"{change}@example.com")
    token = ask_for_link(app, brevo, "10.2.3.1", f"{change}@example.com")
    if change == "email":
        res = browser.patch("/api/account", json={"name": "Ann", "email": "moved@example.com", "password": OLD})
    else:
        res = browser.post("/api/account/password", json={"current": OLD, "password": NEW})
    assert res.status_code == 200
    assert visitor(app, "10.2.3.2").post("/api/account/new-password", json={"token": token, "password": "four bright kettles"}).status_code == 400


def test_nobody_can_flood_a_mailbox(mail_app):
    app, brevo = mail_app
    join(app, "10.2.4.1", "busy@example.com")
    codes = [visitor(app, f"10.2.4.{i}").post("/api/account/forgot", json={"email": "busy@example.com"}).status_code for i in range(2, 7)]
    assert codes == [202, 202, 202, 429, 429]


def test_a_broken_service_is_admitted(mail_app):
    app, brevo = mail_app
    join(app, "10.2.5.1", "wait@example.com")
    brevo.answer = httpx.Response(401, json={"message": "Key not found"})
    assert ask_for_link(app, brevo, "10.2.5.1", "wait@example.com") is None
    for email in ("wait@example.com", "nobody2@example.com"):
        res = visitor(app, "10.2.5.2").post("/api/account/forgot", json={"email": email})
        assert res.status_code == 503 and "try again later" in res.json()["detail"]


def test_recovery_codes_are_gone_where_email_works(mail_app):
    app, _ = mail_app
    browser = join(app, "10.2.6.1", "modern@example.com")
    assert browser.get("/api/account").json()["email"] is True
    assert browser.post("/api/account/recovery", json={"password": OLD}).status_code == 410
    assert browser.post("/api/account/reset", json={"email": "modern@example.com", "code": "A", "password": NEW}).status_code == 410
    page = browser.get("/reset").text
    assert 'data-kind="forgot"' in page and "ecovery code" not in page


def test_recovery_codes_remain_without_email(public_app):
    app, _ = public_app
    browser = visitor(app, "10.2.7.1")
    assert browser.get("/api/account").json()["email"] is False
    assert 'data-kind="reset"' in browser.get("/reset").text
    assert browser.post("/api/account/forgot", json={"email": "a@example.com"}).status_code == 503


def test_links_never_use_an_address_from_the_request(tmp_path, monkeypatch):
    """Without a configured address there is no email, because a forged Host header could end up in the link."""
    monkeypatch.delenv("RENDER_EXTERNAL_URL", raising=False)
    app = create_app(DocuMind(make_settings(tmp_path, public_mode=True, brevo_api_key="secret")))
    with TestClient(app):
        assert app.state.site.mailer is None


@pytest.mark.parametrize("account, message", [
    (httpx.Response(200, json={"relay": {"enabled": True}}), "Email is ready, with a sender at site.example"),
    (httpx.Response(200, json={"relay": {"enabled": False}}), "hasn't switched on"),
    (httpx.Response(401, json={"message": "Key not found"}), "Email doesn't work: Brevo answered 401"),
])
def test_problems_show_up_at_the_start(caplog, account, message):
    senders = httpx.Response(200, json={"senders": [{"email": "a@site.example", "active": True}]})
    mailer = Mailer("k", transport=httpx.MockTransport(lambda r: account if r.url.path == "/v3/account" else senders))
    with caplog.at_level("INFO"):
        mailer.in_background(mailer.check).result(10)
    assert message in caplog.text and "a@site" not in caplog.text
    assert mailer.working == (account.status_code == 200)


def test_sending_twice_uses_one_sender_lookup_and_explains_errors():
    paths = []

    def answer(request):
        paths.append(request.url.path)
        return httpx.Response(200, json={"senders": [{"email": "a@site.example", "active": len(paths) > 1}]})

    mailer = Mailer("k", transport=httpx.MockTransport(answer))
    with pytest.raises(MailError, match="confirmed sender"):
        mailer.send("b@example.com", "s", "t", "h")
    mailer.send("b@example.com", "s", "t", "h")
    mailer.send("b@example.com", "s", "t", "h")
    assert paths == ["/v3/senders", "/v3/senders", "/v3/smtp/email", "/v3/smtp/email"]


def test_two_people_cannot_use_one_link_at_once(tmp_path):
    from concurrent.futures import ThreadPoolExecutor

    accounts = Accounts(DocuMind(make_settings(tmp_path)).db)
    accounts.sign_up("race@example.com", "Ann", OLD)
    _, token = accounts.start_reset("race@example.com")

    def use(password):
        try:
            return accounts.finish_reset(token, password) and password
        except ValueError:
            return None

    with ThreadPoolExecutor(4) as pool:
        winners = [p for p in pool.map(use, [f"{n} paper sailboats" for n in ("one", "two", "three", "four")]) if p]
    assert len(winners) == 1 and accounts.log_in("race@example.com", winners[0])
