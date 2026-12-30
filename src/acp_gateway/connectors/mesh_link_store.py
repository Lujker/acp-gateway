"""Bounded one-time discovery records in the group's existing private transaction."""

from acp_gateway.connectors import mesh_group as g
from acp_gateway.connectors import mesh_link as link

MAX_LINKS = 128

_TABLE = """
CREATE TABLE links(
    side TEXT NOT NULL CHECK(side IN ('member','issuer')),
    name TEXT NOT NULL,
    first_id TEXT NOT NULL,
    second_id TEXT NOT NULL,
    client TEXT NOT NULL,
    relay TEXT NOT NULL,
    code TEXT NOT NULL,
    peer TEXT,
    state TEXT NOT NULL CHECK(state IN
        ('agreed','sent','received','forwarded','confirmed','ready','revoked')),
    material BLOB,
    packet BLOB CHECK(packet IS NULL OR length(packet) BETWEEN 1 AND 4096),
    envelope BLOB CHECK(envelope IS NULL OR length(envelope) BETWEEN 1 AND 4096),
    PRIMARY KEY (side,name,first_id,second_id),
    CHECK(first_id<second_id AND ((client=first_id AND relay=second_id)
        OR (client=second_id AND relay=first_id))),
    CHECK((side='issuer' AND peer IS NULL AND material IS NULL
           AND state IN ('forwarded','confirmed')) OR
          (side='member' AND peer IS NOT NULL AND peer IN (client,relay)
           AND state IN ('agreed','sent','received','ready','revoked')
           AND ((state='revoked' AND material IS NULL) OR
                (state!='revoked' AND material IS NOT NULL AND length(material)=32)))),
    CHECK((state='revoked')=(packet IS NULL)),
    CHECK((state IN ('received','confirmed','ready'))=(envelope IS NOT NULL))
)
"""

# INSERT also covers the group's INSERT OR REPLACE. Delete material in the
# transaction that observes an exit, key change, retirement or expired lease.
_ON_UPDATE = """
CREATE TRIGGER links_after_update AFTER UPDATE ON membership BEGIN
    DELETE FROM links WHERE side=NEW.side AND name=NEW.name AND
        (NEW.state!='active' OR code IS NOT NEW.code);
END
"""
_ON_INSERT = """
CREATE TRIGGER links_after_insert AFTER INSERT ON membership BEGIN
    DELETE FROM links WHERE side=NEW.side AND name=NEW.name AND
        (NEW.state!='active' OR code IS NOT NEW.code);
END
"""

_TYPES = {
    "agreed": link.Consent,
    "sent": link.Envelope,
    "forwarded": link.Ticket,
    "received": link.Receipt,
    "confirmed": link.Confirmation,
    "ready": link.Confirmation,
}


def _installed(db):
    return db.execute("PRAGMA user_version").fetchone()[0] == 2


def find(ledger, side, name, client, relay):
    if not _installed(ledger.db):
        return None
    return ledger.db.execute(
        "SELECT * FROM links WHERE side=? AND name=? AND first_id=? AND second_id=?",
        (side, name, *sorted((client, relay))),
    ).fetchone()


def require(row, scope, state):
    if (
        row is None
        or row["state"] != state
        or (row["code"], row["client"], row["relay"]) != (scope.code, scope.client, scope.relay)
    ):
        raise ValueError("no matching pending discovery record")


def unused(row):
    if row is not None:
        raise ValueError("discovery pair already recorded. Use export or a new group revision.")


def current(ledger, side, name, code, *, commit=False):
    ledger.recheck()
    if commit:
        # Keep one durable operation boundary after the original clock fence.
        ledger.refresh()
        ledger.require_time()
    group = ledger.get(side, name)
    if group["state"] != "active" or group["code"] != code:
        raise ValueError("discovery requires active group membership")


def save(ledger, side, name, scope, state, document, *, material=None, peer=None, envelope=None):
    db = ledger.db
    current(ledger, side, name, scope.code)
    if not _installed(db):
        for sql in (_TABLE, _ON_UPDATE, _ON_INSERT, "PRAGMA user_version=2"):
            db.execute(sql)
    if state in ("agreed", "forwarded"):
        unused(find(ledger, side, name, scope.client, scope.relay))
        if db.execute("SELECT count(*) FROM links").fetchone()[0] >= MAX_LINKS:
            raise ValueError("local discovery pair limit reached")
    db.execute(
        "INSERT OR REPLACE INTO links(side,name,first_id,second_id,client,relay,code,peer,"
        "state,material,packet,envelope) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
        (
            side,
            name,
            *sorted((scope.client, scope.relay)),
            scope.client,
            scope.relay,
            scope.code,
            peer,
            state,
            material,
            g.encode(document),
            g.encode(envelope) if envelope else None,
        ),
    )


def revoke(ledger, name, peer, *, missing_ok=False):
    if (
        _installed(ledger.db)
        and ledger.db.execute(
            "UPDATE links SET state='revoked',material=NULL,packet=NULL,envelope=NULL "
            "WHERE side='member' AND name=? AND peer=? AND state!='revoked'",
            (name, peer),
        ).rowcount
    ):
        ledger.db.commit()
    elif not missing_ok:
        raise ValueError("no local discovery pair to withdraw")


def unpack(row, grant, *, now):
    if row is None or row["state"] not in _TYPES:
        raise ValueError("no current discovery document")
    state = row["state"]
    doc = g.decode(row["packet"], _TYPES[state])
    if row["envelope"] is not None:
        envelope = g.decode(row["envelope"], link.Envelope)
        doc.verify(grant, envelope, now=now)
        scope = envelope.scope
    else:
        doc.verify(grant, now=now)
        if state == "agreed":
            scope = doc.body.scope
        elif state == "sent":
            scope = doc.scope
        else:
            scope = doc.envelope.scope
    require(row, scope, state)
    return doc
