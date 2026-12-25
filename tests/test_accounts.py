import io
import time
import zipfile

import pytest

from documind.accounts import Accounts, check_password, describe_device, hash_password
from documind.jobs import clean_up
from tests.conftest import visitor, wait_ready

PASSWORD = "seven quiet lanterns"


def join(app, address, email, name="Ann Lee"):
    browser = visitor(app, address)
    made = browser.post("/api/account/signup", json={"name": name, "email": email, "password": PASSWORD})
    assert made.status_code == 201, made.text
    return browser, made.json()


def add_note(browser, name, text):
    res = browser.post("/api/documents", files=[("files", (name, text.encode()))])
    assert res.status_code == 202, res.text
    wait_ready(browser)
    return res.json()["accepted"][0]


def test_passwords_are_hashed_with_their_own_salt():
    first, second = hash_password(PASSWORD), hash_password(PASSWORD)
    assert first != second and PASSWORD not in first
    assert check_password(PASSWORD, first) and not check_password("something else", first)


def test_a_guest_keeps_everything_after_signing_up(public_app):
    app, service = public_app
    browser = visitor(app, "10.1.0.1")
    note = add_note(browser, "guest.txt", "The guest wrote that the picnic is at the old lighthouse.")
    chat = browser.post("/api/ask", json={"question": "Where is the picnic?", "save": True}).json()["chat_id"]
    guest_cookie = browser.cookies["documind_workspace"]

    me = browser.post("/api/account/signup", json={"name": "  Ann   Lee ", "email": "Ann@Example.com", "password": PASSWORD}).json()
    assert me["user"]["email"] == "ann@example.com" and me["user"]["name"] == "Ann Lee" and len(me["recovery_code"]) == 23
    assert note["id"] in [d["id"] for d in browser.get("/api/documents").json()]
    assert [c["id"] for c in browser.get("/api/chats").json()] == [chat]

    # The old guest cookie is worth nothing afterwards.
    stale = visitor(app, "10.1.0.2")
    stale.cookies.set("documind_workspace", guest_cookie)
    assert stale.get(f"/api/documents/{note['id']}").status_code == 404 and stale.get("/api/chats").json() == []

    # Files in an account don't expire.
    service.store.db.run("UPDATE documents SET created_at = created_at - 900000 WHERE id=?", (note["id"],))
    clean_up(service)
    assert browser.get(f"/api/documents/{note['id']}").status_code == 200


def test_log_in_from_another_device(public_app):
    app, _ = public_app
    laptop, _ = join(app, "10.1.1.1", "dev@example.com")
    note = add_note(laptop, "plan.txt", "The plan is to repaint the greenhouse in April.")
    phone = visitor(app, "10.1.1.2")
    wrong = phone.post("/api/account/login", json={"email": "dev@example.com", "password": "not the password"})
    unknown = phone.post("/api/account/login", json={"email": "nobody@example.com", "password": "not the password"})
    assert wrong.status_code == unknown.status_code == 400 and wrong.json() == unknown.json()  # doesn't reveal who has an account

    assert phone.post("/api/account/login", json={"email": " DEV@example.com ", "password": PASSWORD}).status_code == 200
    assert note["id"] in [d["id"] for d in phone.get("/api/documents").json()]
    devices = phone.get("/api/account/sessions").json()
    assert len(devices) == 2 and sum(d["current"] for d in devices) == 1

    assert laptop.delete("/api/account/sessions").json() == {"ended": 1}
    assert phone.get("/api/account").json()["user"] is None
    assert laptop.post("/api/account/logout").status_code == 200
    assert laptop.get("/api/account").json()["user"] is None and laptop.get(f"/api/documents/{note['id']}").status_code == 404


@pytest.mark.parametrize("change, field", [
    ({"email": "not-an-email"}, "email"), ({"name": "  "}, "name"), ({"password": "short"}, "password"),
    ({"password": "password123"}, "password"), ({"password": "aaaaaaaaaaaa"}, "password"), ({"email": "taken@example.com"}, "email"),
])
def test_sign_up_explains_what_to_fix(public_app, change, field):
    app, service = public_app
    if not service.db.one("SELECT id FROM users WHERE email='taken@example.com'"):
        Accounts(service.db).sign_up("taken@example.com", "First", PASSWORD)
    res = visitor(app, f"10.1.2.{abs(hash(str(change))) % 250}").post(
        "/api/account/signup", json={"name": "Bo", "email": "bo@example.com", "password": PASSWORD, **change})
    assert res.status_code == 400 and res.json()["field"] == field and res.json()["detail"].endswith(".")


def test_forgotten_password(public_app):
    app, _ = public_app
    browser, made = join(app, "10.1.3.1", "forgetful@example.com")
    code, other = made["recovery_code"], visitor(app, "10.1.3.2")
    new = "nine paper sailboats"
    assert other.post("/api/account/reset", json={"email": "forgetful@example.com", "code": "AAAAA-AAAAA-AAAAA-AAAAA", "password": new}).status_code == 400
    done = other.post("/api/account/reset", json={"email": "forgetful@example.com", "code": code.lower().replace("-", " "), "password": new}).json()
    assert done["user"]["email"] == "forgetful@example.com" and done["recovery_code"] != code
    assert browser.get("/api/account").json()["user"] is None  # logged out everywhere else
    again = visitor(app, "10.1.3.3")
    assert again.post("/api/account/reset", json={"email": "forgetful@example.com", "code": code, "password": PASSWORD}).status_code == 400  # works once
    assert again.post("/api/account/login", json={"email": "forgetful@example.com", "password": new}).status_code == 200


def test_changing_details_needs_the_password(public_app):
    app, _ = public_app
    browser, _ = join(app, "10.1.4.1", "cam@example.com")
    assert browser.patch("/api/account", json={"name": "Cam", "email": "cam2@example.com"}).json()["field"] == "current"
    assert browser.patch("/api/account", json={"name": "Cam", "email": "cam2@example.com", "password": PASSWORD}).status_code == 200
    assert browser.get("/api/account").json()["user"]["email"] == "cam2@example.com"
    assert browser.post("/api/account/password", json={"current": "wrong one here", "password": "nine paper sailboats"}).status_code == 400
    assert browser.post("/api/account/password", json={"current": PASSWORD, "password": "nine paper sailboats"}).status_code == 200
    assert browser.get("/api/account").json()["user"]  # this device stays logged in


def test_guessing_passwords_is_slowed_down(public_app):
    app, _ = public_app
    browser = visitor(app, "10.1.5.1")
    codes = [browser.post("/api/account/login", json={"email": "target@example.com", "password": f"guess number {i}"}).status_code for i in range(12)]
    assert codes[:10] == [400] * 10 and codes[-1] == 429


def test_other_websites_cannot_act_for_you(public_app):
    app, _ = public_app
    browser, _ = join(app, "10.1.6.1", "safe@example.com")
    assert browser.post("/api/account/logout", headers={"origin": "https://evil.example"}).status_code == 403
    assert browser.post("/api/documents/restore-samples", headers={"origin": "http://testserver"}).status_code == 200


def test_api_keys(public_app):
    app, _ = public_app
    browser, _ = join(app, "10.1.7.1", "api@example.com")
    key = browser.post("/api/account/keys", json={"name": "My script"}).json()
    assert key["key"].startswith("dm_") and key["key"] not in str(browser.get("/api/account/keys").json())
    script = visitor(app, "10.1.7.2")
    script.headers["authorization"] = f"Bearer {key['key']}"
    script.post("/api/documents", files=[("files", ("auto.txt", b"The robot arm is serviced every nine weeks."))])
    wait_ready(browser)
    assert "nine weeks" in script.post("/api/ask", json={"question": "How often is the robot arm serviced?"}).json()["answer"]
    assert browser.get("/api/chats").json() == []  # the API doesn't fill up saved chats
    # A leaked key can read documents, but can't take over the account.
    for call in (script.get("/api/account/keys"), script.get("/api/account/export"), script.request("DELETE", "/api/account", json={"password": PASSWORD})):
        assert call.status_code == 403
    assert browser.delete(f"/api/account/keys/{key['id']}").status_code == 200
    assert script.get("/api/documents").status_code == 401


def test_export_and_delete(public_app):
    app, service = public_app
    browser, _ = join(app, "10.1.8.1", "leaving@example.com")
    note = add_note(browser, "diary.txt", "The heron came back to the pond on Sunday.")
    browser.post("/api/ask", json={"question": "When did the heron come back?", "save": True})
    archive = zipfile.ZipFile(io.BytesIO(browser.get("/api/account/export").content))
    assert archive.read("documents/diary.txt").startswith(b"The heron")
    chat = next(n for n in archive.namelist() if n.startswith("chats/"))
    assert "Sunday" in archive.read(chat).decode()

    assert browser.request("DELETE", "/api/account", json={"password": "wrong password"}).status_code == 400
    assert browser.request("DELETE", "/api/account", json={"password": PASSWORD}).status_code == 200
    db = service.db
    assert db.one("SELECT id FROM users WHERE email='leaving@example.com'") is None
    assert db.one("SELECT id FROM documents WHERE id=?", (note["id"],)) is None and db.one("SELECT id FROM chunks WHERE doc_id=?", (note["id"],)) is None
    if db.kind == "postgres":
        assert db.one("SELECT key FROM files WHERE key LIKE ?", (f"%{note['id']}%",)) is None


def test_account_limits(public_app):
    app, _ = public_app
    browser, _ = join(app, "10.1.9.1", "limits@example.com")
    body = browser.post("/api/documents", files=[("files", (f"n{i}.txt", f"Note {i} about subject {i}.".encode())) for i in range(5)]).json()
    assert len(body["accepted"]) == 4 and "up to 4" in body["rejected"][0]["error"]
    me = browser.get("/api/account").json()
    assert me["usage"]["documents"] == 4 and me["limits"]["documents"] == 4 and me["limits"]["hours"] is None


def test_sessions_run_out(public_app):
    _, service = public_app
    accounts = Accounts(service.db)
    user, _ = accounts.sign_up("old@example.com", "Old", PASSWORD)
    token = accounts.start_session(user, "Mozilla/5.0 (Windows NT 10.0) Chrome/130 Safari/537")
    assert accounts.user_for_session(token)["email"] == "old@example.com"
    assert accounts.sessions(user)[0]["device"] == "Chrome on Windows"
    service.db.run("UPDATE sessions SET expires_at=? WHERE user_id=?", (time.time() - 1, user["id"]))
    assert Accounts(service.db).user_for_session(token) is None


def test_devices_have_readable_names():
    assert describe_device("Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X) Version/18.0 Mobile Safari/604.1") == "Safari on iPhone"
    assert describe_device("curl/8") == "Browser"


def test_personal_installs_have_no_accounts(tmp_path):
    from fastapi.testclient import TestClient

    from documind.api import create_app
    from documind.pipeline import DocuMind
    from tests.conftest import make_settings

    with TestClient(create_app(DocuMind(make_settings(tmp_path)))) as client:
        assert client.get("/api/account").json()["accounts"] is False
        assert client.post("/api/account/signup", json={"name": "A", "email": "a@example.com", "password": PASSWORD}).status_code == 403
        assert "set-cookie" not in client.get("/api/documents").headers
