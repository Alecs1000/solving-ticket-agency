from orchestrator.reply_parser import parse


def test_ok_single_and_list_and_all():
    assert parse("OK 3").ticket_ids == [3]
    assert parse("ok 3, 5").ticket_ids == [3, 5]
    c = parse("OK ALL")
    assert c.action == "OK" and c.all


def test_edit_requires_text():
    c = parse("EDIT 4: use ROUND not ARRONDI")
    assert (c.action, c.ticket_ids, c.text) == ("EDIT", [4], "use ROUND not ARRONDI")
    assert parse("EDIT 4").action == "UNKNOWN"


def test_all_not_allowed_for_destructive_or_text_actions():
    for msg in ("SKIP ALL", "ROLLBACK ALL", "REJECT ALL: x"):
        assert parse(msg).action == "UNKNOWN"


def test_garbage_is_unknown():
    for msg in ("", "yes please", "DEPLOY", "DELETE 3", "OK abc"):
        assert parse(msg).action == "UNKNOWN"


def test_status():
    assert parse("status").action == "STATUS"


def test_telegram_slash_forms():
    assert parse("/status").action == "STATUS"
    assert parse("/status@MyAgencyBot").action == "STATUS"
    assert parse("/ok 3").ticket_ids == [3]
    assert parse("/edit 3: keep width").text == "keep width"
    assert parse("/start").action == "HELP" and parse("/help").action == "HELP"
    assert parse("/delete 3").action == "UNKNOWN"


def test_new_ticket():
    c = parse("NEW Login lento\nDa stamattina il login impiega 30 secondi.")
    assert c.action == "NEW" and c.text == "Login lento\nDa stamattina il login impiega 30 secondi."
    assert parse("/new Solo titolo").text == "Solo titolo"
    assert parse("NEW").action == "UNKNOWN"
    assert parse("newsletter 3").action == "UNKNOWN"
