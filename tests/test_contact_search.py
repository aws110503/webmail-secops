"""Contact search (Step 10 demo feature)."""


def _add(client, name, email):
    client.post("/contacts/", data={"name": name, "email": email})


def test_search_finds_by_name_and_email(app, logged_in):
    _add(logged_in, "Bob Martin", "bob@webmail.local")
    _add(logged_in, "Carol", "carol@webmail.local")
    page = logged_in.get("/contacts/?q=bob").data
    assert b"bob@webmail.local" in page and b"carol@webmail.local" not in page
    assert b"carol@webmail.local" in logged_in.get("/contacts/?q=CAROL").data
