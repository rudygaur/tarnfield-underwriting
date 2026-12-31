"""Phishing checks that run as plain code on every email, before any agent sees it and before anyone opens an attachment.

Any 'high' or 'critical' signal holds the email. The Security agent can add a reason to hold, but can never clear one.
"""
import html as htmllib
import re
from urllib.parse import urlparse

from .documents import CSV, DOCX, PDF, TEXT, XLSX, word_risks

OWN_DOMAIN = "tarnfield.example"
STAFF = ["dana whitfield", "victor hale", "maya okafor", "tom reyes", "elena marsh", "sam whitlock"]
PERSONAL = {"gmail.com", "googlemail.com", "outlook.com", "hotmail.com", "live.com", "yahoo.com", "icloud.com", "proton.me", "protonmail.com"}
SHORTENERS = {"bit.ly", "tinyurl.com", "t.co", "goo.gl", "is.gd", "ow.ly", "rebrand.ly", "cutt.ly"}
SHARING = {"drive.google.com": "Google Drive", "docs.google.com": "Google Drive", "dropbox.com": "Dropbox", "onedrive.live.com": "OneDrive", "1drv.ms": "OneDrive", "sharepoint.com": "SharePoint", "box.com": "Box",
           "wetransfer.com": "WeTransfer", "we.tl": "WeTransfer", "sharefile.com": "ShareFile", "icloud.com": "iCloud"}
ALLOWED = {PDF: {"pdf"}, XLSX: {"xlsx"}, DOCX: {"docx"}, CSV: {"csv"}, TEXT: {"txt", "md", "eml"}, "image/png": {"png"}, "image/jpeg": {"jpg", "jpeg"}, "image/gif": {"gif"}}
DANGEROUS = {"html", "htm", "exe", "js", "vbs", "bat", "cmd", "ps1", "scr", "msi", "jar", "lnk", "iso", "img", "zip", "rar", "7z", "svg", "docm", "xlsm", "pptm", "hta", "one"}
POINTS = {"critical": 100, "high": 50, "low": 10, "good": 0}


def domain_of(addr: str) -> str:
    return addr.rsplit("@", 1)[-1].strip(" >").lower()


def base(domain: str) -> str:
    return ".".join(domain.split(".")[-2:])


def same_sender(a: str, b: str) -> bool:
    """The same company, going by the domain. On a shared mail service such as Gmail only the same address counts."""
    da, db = base(domain_of(a)), base(domain_of(b))
    return da == db and (da not in PERSONAL or a.strip(" <>").lower() == b.strip(" <>").lower())


def _distance(a: str, b: str) -> int:
    prev = list(range(len(b) + 1))
    for i, x in enumerate(a, 1):
        cur = [i]
        for j, y in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[-1] + 1, prev[j - 1] + (x != y)))
        prev = cur
    return prev[-1]


def _skeleton(s: str) -> str:
    """Undo letter swaps meant to fool the eye: rn for m, 1 for l, 0 for o."""
    s = s.replace("rn", "m").replace("vv", "w").replace("-", "")
    return s.translate(str.maketrans("1i|05", "lllos"))


def lookalike_of(domain: str, known: list[str]) -> str | None:
    d = base(domain)
    return next((k for k in known if d != k and (_skeleton(d) == _skeleton(k) or (len(k) > 12 and _distance(d, k) <= 2))), None)


def links_in(text: str, html: str) -> list[dict]:
    out = [{"href": htmllib.unescape(m[1]), "shown": re.sub(r"<[^>]+>", "", m[2]).strip()}
           for m in re.finditer(r"<a\b[^>]*href\s*=\s*[\"']?([^\"'\s>]+)[^>]*>(.*?)</a>", html, re.I | re.S)]
    for u in re.findall(r"https?://[^\s<>\")]+", text, re.I):
        if all(l["href"] != u for l in out):
            out.append({"href": u, "shown": u})
    return out[:40]


def _host(u: str) -> str:
    try:
        return (urlparse(u).hostname or "").lower()
    except ValueError:
        return ""


def shared_files(text: str, html: str) -> list[str]:
    """Names of the file-sharing services an email links to. Nothing here opens a link."""
    hosts = [_host(l["href"]) for l in links_in(text, html)]
    return sorted({name for h in hosts for s, name in SHARING.items() if h == s or h.endswith("." + s)})


def html_to_text(h: str) -> str:
    h = re.sub(r"<(style|script)\b.*?</\1>", " ", h, flags=re.I | re.S)
    h = re.sub(r"<(br|/p|/div|/tr)\b[^>]*>", "\n", h, flags=re.I)
    return re.sub(r"[ \t]+", " ", htmllib.unescape(re.sub(r"<[^>]+>", " ", h))).strip()


def _result(auth: dict, key: str) -> str:
    v = (auth or {}).get(key)
    if isinstance(v, dict):
        v = v.get("result") or v.get("status") or v.get("verdict")
    return str(v or "").lower()


def check_email(m: dict, brokers: list[dict], thread_from: str | None = None) -> list[dict]:
    """m: from_name, from_addr, reply_to, subject, body, html, auth, source, files[{filename,mime,content}]"""
    out: list[dict] = []

    def add(level, id, title, detail):
        if not any(s["id"] == id and s["detail"] == detail for s in out):
            out.append({"level": level, "id": id, "title": title, "detail": detail})

    known = [b["domain"] for b in brokers] + [OWN_DOMAIN]
    domain = domain_of(m["from_addr"])
    if m["source"] == "upload":
        add("good", "upload", "Added by a colleague", "A signed-in person uploaded this. Its files and text are still checked.")
    else:
        # 1. Did the sender's mail server prove who it is?
        spf, dkim, dmarc = (_result(m["auth"], k) for k in ("spf", "dkim", "dmarc"))
        results = f"SPF {spf or 'not reported'}, DKIM {dkim or 'not reported'}, DMARC {dmarc or 'not reported'}."
        if dmarc == "fail" or (spf == "fail" and dkim != "pass"):
            add("critical", "auth", "Sender could not be proven", f"The sending domain's own checks failed. {results}")
        elif dmarc == "pass" or (spf == "pass" and dkim == "pass"):
            add("good", "auth", "Sender domain proven", results)
        else:
            add("high", "auth", "Sender check is incomplete", f"{results} Held because the sender could not be confirmed.")
        # 2. Is the sender pretending to be someone we know?
        like = lookalike_of(domain, known)
        name = m["from_name"].lower()
        if like:
            add("critical", "lookalike", "Look-alike domain", f"{domain} is almost identical to {like}.")
        if "xn--" in domain or not domain.isascii():
            add("critical", "punycode", "Disguised domain", f"{domain} uses characters that can imitate other letters.")
        if domain != OWN_DOMAIN and (any(p in name for p in STAFF) or "tarnfield" in name or "tarnfield" in m["from_addr"].lower()):
            add("critical", "impersonation", "Pretends to be Tarnfield staff", f'The name shown is "{m["from_name"]}", but the address is {m["from_addr"]}.')
        claimed = next((b for b in brokers if b["domain"] != base(domain) and " ".join(b["name"].lower().split()[:2]) in name), None)
        if claimed and not like:
            add("high", "broker-name", "Uses a known broker's name", f'Says "{m["from_name"]}" but does not write from {claimed["domain"]}.')
        broker = next((b for b in brokers if b["domain"] == base(domain)), None)
        if broker:
            add("good", "broker", "Known broker", f"{broker['name']} ({broker['domain']}).")
        else:
            add("low", "new-sender", "New sender", f"{domain} is not in the broker list{' and is a personal mail service' if domain in PERSONAL else ''}.")
        reply = domain_of(m["reply_to"]) if m.get("reply_to") else ""
        if reply and base(reply) != base(domain):
            add("high", "reply-to", "Replies go somewhere else", f"Replies would go to {m['reply_to']}, not {domain}.")
        if thread_from and not same_sender(thread_from, m["from_addr"]):
            add("critical", "thread", "Joins someone else's conversation", f"Uses the reference of a submission from {domain_of(thread_from)}, but comes from {m['from_addr']}.")

    # 3. Where do its links go?
    word = {id(f): word_risks(f["content"]) for f in m["files"] if f["mime"] == DOCX and f["content"]}
    for link in links_in(m["body"], m["html"]) + [{"href": u, "shown": u} for _, found in word.values() for u in found]:
        host = _host(link["href"])
        if re.match(r"(javascript|data|file|vbscript):", link["href"], re.I):
            add("critical", "link-script", "Dangerous link", "A link runs code instead of opening a page.")
        if not host:
            continue
        shown = re.match(r"(?:https?://)?([a-z0-9-]+(?:\.[a-z0-9-]+)+)", link["shown"], re.I)
        if shown and not re.search(r"\.(pdf|xlsx?|docx?|csv|txt|png|jpe?g)$", shown[1], re.I) and base(shown[1].lower()) != base(host):
            add("critical", "link-mismatch", "Link hides its destination", f"Shows {shown[1]} but opens {host}.")
        if re.fullmatch(r"[\d.]+", host):
            add("high", "link-ip", "Link to a bare number address", host)
        if base(host) in SHORTENERS:
            add("high", "link-short", "Shortened link", f"{host} hides where it leads.")
        imitated = lookalike_of(host, known)
        if imitated:
            add("critical", "link-lookalike", "Link to a look-alike domain", f"{host} imitates {imitated}.")

    shared = shared_files(m["body"], m["html"])
    if shared:
        add("low", "shared-files", "Files shared by link", f"{', '.join(shared)}. No agent opens links, so a person has to fetch these files.")

    # 4. What does it ask for?
    text = f"{m['subject']}\n{m['body']}\n{html_to_text(m['html'])}"
    if re.search(r"\b(your password|passcode|one[- ]time code|(sign|log)[- ]?in (to|with|at|here|using)|verify your (account|identity))\b", text, re.I):
        add("high", "credentials", "Asks for sign-in details", "A submission never needs a Tarnfield password.")
    if re.search(r"\b(bank details|bank account|wire transfer|routing number|gift cards?|payment instructions?)\b", text, re.I):
        add("high", "payment", "Asks about payments or bank details", "This inbox does not handle payments.")
    if re.search(r"enable (macros|content|editing)", text, re.I):
        add("critical", "macros", "Asks to enable macros", "A common way to install malware.")
    if re.search(r"display\s*:\s*none|font-size\s*:\s*0|visibility\s*:\s*hidden", m["html"], re.I) and re.search(r"\b(ignore|instruction|password|assistant)", m["html"], re.I):
        add("high", "hidden-html", "Hidden text in the email", "Contains text a person would not see.")

    # 5. Are the attachments what they claim to be?
    for f in m["files"]:
        name, mime, content = f["filename"], f["mime"], f["content"]
        ext = name.lower().rsplit(".", 1)[-1] if "." in name else ""
        if mime not in ALLOWED:
            level = "critical" if ext in DANGEROUS or mime in ("text/html", "application/zip", "application/x-msdownload") else "high"
            add(level, "file-type", "Attachment type not accepted", f"{name} ({mime}). Only PDF, Word (.docx), Excel (.xlsx), CSV, text and pictures are accepted.")
            continue
        if ext not in ALLOWED[mime]:
            add("critical", "file-disguised", "Disguised attachment", f"{name} is really {mime}.")
        if re.search(r"\.(pdf|xlsx?|docx?)\.[a-z0-9]+$", name, re.I):
            add("high", "file-double", "Two file endings", name)
        if mime == PDF:
            bad = [k for k in ("/JavaScript", "/JS", "/Launch", "/EmbeddedFile", "/RichMedia") if re.search(re.escape(k.encode()) + rb"\b", content)]
            if bad:
                add("critical", "file-active", "PDF contains active content", f"{name} contains {', '.join(bad)}.")
            if re.search(rb"/Encrypt\b", content):
                add("high", "file-locked", "Password-protected file", f"{name} cannot be checked.")
        if mime in (XLSX, DOCX) and b"vbaProject.bin" in content:
            add("critical", "file-macro", "File contains macros", name)
        for risk in word.get(id(f), ([], []))[0]:
            if risk != "macros":
                add("high", "file-word", "Word file needs a look", f"{name} contains {risk}.")
        if mime == XLSX and b"xl/externalLinks/" in content:
            add("high", "file-external", "Spreadsheet links to outside files", name)
    return out


def score(signals: list[dict]) -> int:
    return min(100, sum(POINTS[s["level"]] for s in signals))


def must_hold(signals: list[dict]) -> bool:
    return any(s["level"] in ("critical", "high") for s in signals)
