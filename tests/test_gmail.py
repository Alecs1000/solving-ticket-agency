from email.message import EmailMessage

from collectors.gmail import GmailSource, to_ticket


def mail(subject, frm, plain=None, html=None, attach=False):
    m = EmailMessage()
    m["Subject"], m["From"], m["Date"] = subject, frm, "Fri, 30 Oct 2026 09:00:00 +0100"
    if plain is not None:
        m.set_content(plain)
    if html is not None:
        (m.add_alternative if plain is not None else m.set_content)(html, subtype="html")
    if attach:
        m.add_attachment(b"PASSWORD=secret", maintype="text", subtype="plain", filename="log.txt")
    return m.as_bytes()


class FakeImap:
    def __init__(self, mails, all_mail=b'(\\HasNoChildren \\All) "/" "[Gmail]/Tutti i messaggi"', threads=None):
        self.mails, self.all_mail, self.calls, self.threads = mails, all_mail, [], threads

    def login(self, user, pw):
        self.calls.append(("login", user, pw))

    def list(self):
        return "OK", [b'(\\HasNoChildren) "/" "INBOX"', self.all_mail]

    def select(self, box, readonly=False):
        self.calls.append(("select", box, readonly))
        return "OK", [b"3"]

    def uid(self, cmd, *args):
        self.calls.append((cmd, *args))
        if cmd == "SEARCH":
            start = int(args[1].split(":")[0]) if args[0] == "UID" else 1
            # like Gmail, "n:*" still returns the newest UID when nothing is newer
            uids = [i + 1 for i in range(len(self.mails)) if i + 1 >= start] or [len(self.mails)]
            return "OK", [b" ".join(str(u).encode() for u in uids)]
        i = int(args[0]) - 1
        thread = self.threads[i] if self.threads else 7000 + i
        return "OK", [(f"{i + 1} (X-GM-MSGID {9000 + i} X-GM-THRID {thread} UID {i + 1} BODY[] {{1}}".encode(),
                       self.mails[i]), b")"]

    def logout(self):
        self.calls.append(("logout",))


def test_fetch_reads_all_mail_readonly_with_gmail_query():
    imap = FakeImap([mail("Stampa bloccata", "Mario Rossi <mario@cliente.it>", "La stampa si blocca.")])
    src = GmailSource("me@gmail.com", "abcd efgh ijkl mnop", 'label:ticket "urgente"', connect=lambda: imap)

    [t] = src.fetch()

    assert ("login", "me@gmail.com", "abcdefghijklmnop") in imap.calls
    assert ("select", '"[Gmail]/Tutti i messaggi"', True) in imap.calls  # localized, quoted, read-only
    assert ("SEARCH", "X-GM-RAW", '"label:ticket \\"urgente\\""') in imap.calls
    assert ("FETCH", b"1", "(X-GM-MSGID X-GM-THRID BODY.PEEK[])") in imap.calls  # PEEK: stays unread
    assert imap.calls[-1] == ("logout",)
    assert (t.source, t.ext_id, t.msg_id, t.title) == ("gmail", "7000", "9000", "Stampa bloccata")
    assert t.body.startswith("Da: Mario Rossi <mario@cliente.it>\n")
    assert "La stampa si blocca." in t.body


def test_fetch_keeps_only_the_newest_and_logs_out_on_error():
    imap = FakeImap([mail(f"T{i}", "a@b.it", "x") for i in range(5)])
    assert [t.title for t in GmailSource("u", "p", "q", limit=2, connect=lambda: imap).fetch()] == ["T3", "T4"]

    def boom(*_):
        raise OSError("auth failed")
    imap.login = boom
    try:
        GmailSource("u", "p", "q", connect=lambda: imap).fetch()
    except OSError:
        pass
    assert imap.calls[-1] == ("logout",)


def test_falls_back_to_inbox_without_all_mail():
    imap = FakeImap([mail("T", "a@b.it", "x")], all_mail=b'(\\HasNoChildren) "/" "Altro"')
    GmailSource("u", "p", "q", connect=lambda: imap).fetch()
    assert ("select", "INBOX", True) in imap.calls


def test_html_only_body_is_stripped_and_attachments_ignored():
    raw = mail("=?utf-8?q?Fattura_=C3=A8_sbagliata?=", "x@y.it",
               html="<p>Totale <b>10,004</b> &euro;</p><script>evil()</script>", attach=True)
    t = to_ticket("gmail", "1", raw)
    assert t.title == "Fattura è sbagliata"
    assert "Totale 10,004 €" in " ".join(t.body.split())
    assert "evil" not in t.body and "PASSWORD" not in t.body


def test_plain_preferred_and_body_capped():
    t = to_ticket("gmail", "1", mail("", "x@y.it", "A" * 20000, html="<p>html</p>"))
    assert t.title == "(senza oggetto)"
    assert "html" not in t.body and len(t.body) == 8000


def test_thread_replies_attach_and_later_polls_fetch_only_new_mail():
    from orchestrator.state import Store
    mails = [mail("Stampa bloccata", "a@b.it", "Non stampa."),
             mail("Re: Stampa bloccata", "a@b.it",
                  "Novità?\n\nIl giorno ven 30 ott 2026 alle 09:00 Tech <t@x.it> ha scritto:\n> Ci guardo")]
    imap = FakeImap(mails[:1], threads=[555, 555])
    src, store = GmailSource("u", "p", "q", connect=lambda: imap), Store(":memory:")
    for t in src.fetch():
        assert store.ingest(t.source, t.ext_id, t.title, t.body, msg_id=t.msg_id) == ("new", 1)
    assert src.last_uid == 1
    imap.mails = mails
    [reply] = src.fetch()
    assert ("SEARCH", "UID", "2:*", "X-GM-RAW", '"q"') in imap.calls
    assert reply.title == "Stampa bloccata" and "Ci guardo" not in reply.body
    assert store.ingest(reply.source, reply.ext_id, reply.title, reply.body, msg_id=reply.msg_id) == ("reply", 1)
    assert "Novità?" in store.get(1)["body"]
    assert src.fetch() == []  # nothing newer than UID 2


def test_auto_replies_and_signatures_dropped():
    m = EmailMessage()
    m["Subject"], m["From"], m["Auto-Submitted"] = "Fuori ufficio", "x@y.it", "auto-replied"
    m.set_content("Sono in ferie")
    assert to_ticket("gmail", "1", m.as_bytes()) is None
    t = to_ticket("gmail", "1", mail("Errore", "x@y.it", "Il login fallisce.\n-- \nMario Rossi\nTel 333"))
    assert "Il login fallisce." in t.body and "333" not in t.body
