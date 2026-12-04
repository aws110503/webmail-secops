"""Contact search (Step 10 demo feature)."""


def _add(client, name, email):
    client.post("/contacts/", data={"name": name, "email": email})


def test_search_finds_by_name_and_email(app, logged_in):
    _add(logged_in, "Bob Martin", "bob@webmail.local")
    _add(logged_in, "Carol", "carol@webmail.local")
    page = logged_in.get("/contacts/?q=bob").data
    assert b"bob@webmail.local" in page and b"carol@webmail.local" not in page
    assert b"carol@webmail.local" in logged_in.get("/contacts/?q=CAROL").data


def test_search_is_not_sql_injectable(app, logged_in):
    """Regression test for the SQL injection blocked by the security gate (Step 10)."""
    db = app.extensions["db"]
    db.add_contact("mallory-victim", "Secret", "secret@webmail.local")
    _add(logged_in, "Bob", "bob@webmail.local")
    for payload in ("' OR '1'='1", "%') OR 1=1 --", "x' UNION SELECT id FROM contacts --"):
        resp = logged_in.get("/contacts/", query_string={"q": payload})
        assert resp.status_code == 200
        assert b"secret@webmail.local" not in resp.data   # another user's contact never leaks


def test_search_wildcards_are_literal(app, logged_in):
    _add(logged_in, "Bob", "bob@webmail.local")
    assert b"bob@webmail.local" not in logged_in.get("/contacts/?q=%25").data   # "%" is not "everything"
