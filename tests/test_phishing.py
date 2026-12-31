import pytest

from app.documents import PDF
from app.phishing import check_email, lookalike_of, must_hold

BROKERS = [{"name": "Harbor & Pine Insurance Brokers", "domain": "harborpine.example"}]
PASS = {"spf": "pass", "dkim": "pass", "dmarc": "pass"}


def mail(**kw):
    return {"source": "email", "from_name": "Jo", "from_addr": "jo@harborpine.example", "reply_to": "", "subject": "New submission", "body": "Please see attached.", "html": "", "auth": PASS, "files": [], **kw}


def ids(m, **kw):
    return {s["id"] for s in check_email(m, BROKERS, **kw) if s["level"] in ("critical", "high")}


def test_ordinary_mail_passes_even_from_gmail():
    assert not must_hold(check_email(mail(), BROKERS))
    assert not must_hold(check_email(mail(from_addr="someone@gmail.com", html='<div dir="ltr">Please see <a href="https://acme.com/about">https://acme.com/about</a></div>'), BROKERS))


@pytest.mark.parametrize("change,found", [
    ({"auth": {"spf": "pass", "dkim": "pass", "dmarc": "fail"}}, "auth"),
    ({"auth": {}}, "auth"),
    ({"from_addr": "jo@harborplne.example"}, "lookalike"),
    ({"from_addr": "jo@harborpíne.example"}, "punycode"),
    ({"from_name": "Dana Whitfield", "from_addr": "d@mail.example"}, "impersonation"),
    ({"from_name": "Harbor & Pine", "from_addr": "x@gmail.com"}, "broker-name"),
    ({"reply_to": "x@other.example"}, "reply-to"),
    ({"html": '<a href="https://evil.example/x">https://harborpine.example/doc</a>'}, "link-mismatch"),
    ({"html": '<a href="https://evil.example/x">harborpine.example</a>'}, "link-mismatch"),
    ({"body": "See https://bit.ly/abc"}, "link-short"),
    ({"body": "See http://10.2.3.4/a"}, "link-ip"),
    ({"body": "Please confirm your password to continue"}, "credentials"),
    ({"body": "Our bank details have changed"}, "payment"),
    ({"files": [{"filename": "a.pdf.html", "mime": "text/html", "content": b""}]}, "file-type"),
    ({"files": [{"filename": "a.pdf", "mime": "application/x-msdownload", "content": b"MZ"}]}, "file-type"),
    ({"files": [{"filename": "a.xlsx", "mime": PDF, "content": b"%PDF-"}]}, "file-disguised"),
    ({"files": [{"filename": "a.pdf", "mime": PDF, "content": b"%PDF- /JavaScript (x)"}]}, "file-active"),
])
def test_bad_mail_is_held(change, found):
    assert found in ids(mail(**change))


def test_cannot_join_another_brokers_thread():
    assert "thread" in ids(mail(from_addr="x@gmail.com"), thread_from="a@harborpine.example")
    assert "thread" not in ids(mail(from_addr="b@harborpine.example"), thread_from="a@harborpine.example")
    assert "thread" in ids(mail(from_addr="stranger@gmail.com"), thread_from="broker@gmail.com")  # anyone can have a Gmail address
    assert "thread" not in ids(mail(from_addr="Broker@gmail.com"), thread_from="broker@gmail.com")


def test_lookalikes():
    assert lookalike_of("harb0rpine.example", ["harborpine.example"])
    assert not lookalike_of("harborpine.example", ["harborpine.example"])
    assert not lookalike_of("gmail.com", ["harborpine.example"])


def test_shared_files_are_noted_but_not_held():
    m = mail(from_addr="someone@gmail.com", body="Loss runs: https://drive.google.com/file/d/1/view", html='<a href="https://drive.google.com/file/d/2/view">application.pdf</a>')
    found = check_email(m, BROKERS)
    assert not must_hold(found) and any(s["id"] == "shared-files" and "Google Drive" in s["detail"] for s in found)
    assert "link-lookalike" in ids(mail(body="https://drive.google.com.harborplne.example/x"))
    assert not any(s["id"] == "shared-files" for s in check_email(mail(body="https://notdropbox.com/x"), BROKERS))
