"""Step 10 demo: put the "contact search" feature in the working tree, in a VULNERABLE
or a FIXED version. Called by demo/inject-vuln.sh; idempotent (safe to run twice).

    python3 demo/demo_patch.py vulnerable   # SQL built with an f-string -> SQL injection
    python3 demo/demo_patch.py fixed        # same feature, bound parameters + regression test
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

VULNERABLE = '''    def search_contacts(self, owner: str, q: str) -> list[Contact]:
        """Contacts whose name or email contains q."""
        with self.Session() as s:
            rows = s.execute(text(f"SELECT id FROM contacts WHERE owner = '{owner}' AND (lower(name) LIKE '%{q.lower()}%' OR lower(email) LIKE '%{q.lower()}%')"))
            ids = [r[0] for r in rows]
            return list(s.scalars(select(Contact).where(Contact.id.in_(ids))
                                  .order_by(Contact.name)))

'''

FIXED = '''    def search_contacts(self, owner: str, q: str) -> list[Contact]:
        """Contacts whose name or email contains q.

        The search text only ever travels as a BOUND PARAMETER: the database
        receives it as data, never as SQL (the f-string version was a SQL injection).
        """
        pattern = "%" + q.lower().replace("\\\\", "\\\\\\\\").replace("%", "\\\\%").replace("_", "\\\\_") + "%"
        with self.Session() as s:
            return list(s.scalars(
                select(Contact)
                .where(Contact.owner == owner,
                       or_(func.lower(Contact.name).like(pattern, escape="\\\\"),
                           func.lower(Contact.email).like(pattern, escape="\\\\")))
                .order_by(Contact.name)))

'''

ROUTE_OLD = '''    return render_template("contacts.html", contacts=db.list_contacts(g.username))'''
ROUTE_NEW = '''    q = request.args.get("q", "").strip()[:100]
    found = db.search_contacts(g.username, q) if q else db.list_contacts(g.username)
    return render_template("contacts.html", contacts=found, q=q)'''

FORM = '''<form class="card inline" method="get" role="search">
  <input name="q" value="{{ q or '' }}" placeholder="Search contacts" aria-label="Search contacts">
  <button class="btn">Search</button>
</form>
'''

FEATURE_TEST = '''"""Contact search (Step 10 demo feature)."""


def _add(client, name, email):
    client.post("/contacts/", data={"name": name, "email": email})


def test_search_finds_by_name_and_email(app, logged_in):
    _add(logged_in, "Bob Martin", "bob@webmail.local")
    _add(logged_in, "Carol", "carol@webmail.local")
    page = logged_in.get("/contacts/?q=bob").data
    assert b"bob@webmail.local" in page and b"carol@webmail.local" not in page
    assert b"carol@webmail.local" in logged_in.get("/contacts/?q=CAROL").data
'''

REGRESSION_TEST = '''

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
'''


def patch(path: str, fn) -> None:
    p = ROOT / path
    before = p.read_text() if p.exists() else ""
    after = fn(before)
    if after != before:
        p.write_text(after)
        print(f"  patched {path}")


def set_search_impl(src: str, impl: str) -> str:
    src = re.sub(r"    def search_contacts\(.*?\n(?=    def )", "", src, flags=re.S)
    src = src.replace("    def add_contact(", impl + "    def add_contact(", 1)
    imports = re.search(r"^from sqlalchemy import (.+)$", src, flags=re.M)
    names = {n.strip() for n in imports.group(1).split(",")} | {"func", "or_"}
    return src.replace(imports.group(0), "from sqlalchemy import " + ", ".join(
        sorted(names, key=str.lower)), 1)


def main(mode: str) -> None:
    impl = {"vulnerable": VULNERABLE, "fixed": FIXED}[mode]
    patch("app/db.py", lambda s: set_search_impl(s, impl))
    patch("app/routes.py", lambda s: s.replace(ROUTE_OLD, ROUTE_NEW))
    patch("app/templates/contacts.html",
          lambda s: s if 'name="q"' in s else s.replace("<h2>Contacts</h2>\n", "<h2>Contacts</h2>\n" + FORM))
    patch("tests/test_contact_search.py",
          lambda s: FEATURE_TEST + (REGRESSION_TEST if mode == "fixed" else ""))


if __name__ == "__main__":
    if len(sys.argv) != 2 or sys.argv[1] not in ("vulnerable", "fixed"):
        sys.exit(__doc__)
    main(sys.argv[1])
