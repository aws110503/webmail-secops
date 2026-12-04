"""Contacts and audit log (SQLAlchemy 2.x, PostgreSQL in prod / SQLite in tests)."""
from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import create_engine, DateTime, func, Integer, or_, select, String, text, UniqueConstraint
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column, sessionmaker
from sqlalchemy.pool import StaticPool


_SCHEMA_LOCK_ID = 7_340_001  # arbitrary constant shared by all workers


class Base(DeclarativeBase):
    pass


class Contact(Base):
    __tablename__ = "contacts"
    __table_args__ = (UniqueConstraint("owner", "email", name="uq_owner_email"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    owner: Mapped[str] = mapped_column(String(255), index=True)
    name: Mapped[str] = mapped_column(String(255))
    email: Mapped[str] = mapped_column(String(255))


class AuditEvent(Base):
    """Security-relevant events (login, logout, send, delete). Also logged to Loki."""
    __tablename__ = "audit_events"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True),
                                         default=lambda: datetime.now(timezone.utc))
    username: Mapped[str] = mapped_column(String(255), index=True)
    action: Mapped[str] = mapped_column(String(50))
    ip: Mapped[str] = mapped_column(String(64))
    success: Mapped[bool]


class Database:
    def __init__(self, url: str):
        kwargs = {"pool_pre_ping": True}
        if url.startswith("sqlite") and ":memory:" in url:
            kwargs.update(connect_args={"check_same_thread": False}, poolclass=StaticPool)
        self.engine = create_engine(url, **kwargs)
        self.Session = sessionmaker(self.engine, expire_on_commit=False)

    def create_all(self) -> None:
        """Create tables once, even when several Gunicorn workers start at the same time.

        On PostgreSQL a transaction-level advisory lock serialises the workers:
        the first creates the tables, the others wait, then see they exist.
        """
        with self.engine.begin() as conn:
            if conn.dialect.name == "postgresql":
                conn.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": _SCHEMA_LOCK_ID})
            Base.metadata.create_all(conn)

    # ----- contacts -----
    def list_contacts(self, owner: str) -> list[Contact]:
        with self.Session() as s:
            return list(s.scalars(select(Contact).where(Contact.owner == owner)
                                  .order_by(Contact.name)))

    def search_contacts(self, owner: str, q: str) -> list[Contact]:
        """Contacts whose name or email contains q.

        The search text only ever travels as a BOUND PARAMETER: the database
        receives it as data, never as SQL (the f-string version was a SQL injection).
        """
        pattern = "%" + q.lower().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
        with self.Session() as s:
            return list(s.scalars(
                select(Contact)
                .where(Contact.owner == owner,
                       or_(func.lower(Contact.name).like(pattern, escape="\\"),
                           func.lower(Contact.email).like(pattern, escape="\\")))
                .order_by(Contact.name)))

    def add_contact(self, owner: str, name: str, email: str) -> None:
        with self.Session.begin() as s:
            exists = s.scalar(select(Contact).where(Contact.owner == owner,
                                                    Contact.email == email))
            if exists:
                exists.name = name
            else:
                s.add(Contact(owner=owner, name=name, email=email))

    def delete_contact(self, owner: str, contact_id: int) -> None:
        with self.Session.begin() as s:
            c = s.get(Contact, contact_id)
            if c and c.owner == owner:  # ownership check (prevents IDOR)
                s.delete(c)

    # ----- audit -----
    def audit(self, username: str, action: str, ip: str, success: bool) -> None:
        with self.Session.begin() as s:
            s.add(AuditEvent(username=username, action=action, ip=ip, success=success))

    def ping(self) -> bool:
        with Session(self.engine) as s:
            s.execute(select(1))
        return True
