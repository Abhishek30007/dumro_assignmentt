import sqlite3
from pathlib import Path

import pytest

from app import audit, db


@pytest.fixture
def conn(tmp_path: Path) -> sqlite3.Connection:
    c = db.connect(tmp_path / "a.db")
    db.init_schema(c)
    with db.transaction(c):
        for i in range(1, 6):
            audit.append(c, "TEST", {"i": i}, actor_id=f"a{i}")
    return c


def test_append_requires_transaction(conn):
    with pytest.raises(RuntimeError):
        audit.append(conn, "TEST", {})


def test_clean_chain_verifies(conn):
    report = audit.verify_db(conn)
    assert report.ok and report.checked == 5 and report.broken_at_seq is None


def test_rollback_leaves_no_event(conn):
    with pytest.raises(ZeroDivisionError):
        with db.transaction(conn):
            audit.append(conn, "TEST", {"i": 99})
            1 / 0
    assert audit.verify_db(conn).checked == 5


def test_edited_row_fails_at_that_row(conn):
    conn.execute("UPDATE audit_events SET body_json = '{\"i\":999}' WHERE seq = 3")
    report = audit.verify_db(conn)
    assert not report.ok and report.broken_at_seq == 3 and "content" in report.reason


def test_edited_actor_fails_at_that_row(conn):
    conn.execute("UPDATE audit_events SET actor_id = 'someone-else' WHERE seq = 2")
    report = audit.verify_db(conn)
    assert not report.ok and report.broken_at_seq == 2


def test_edit_with_recomputed_hash_fails_at_next_row(conn):
    row = conn.execute("SELECT * FROM audit_events WHERE seq = 3").fetchone()
    new_hash = audit.compute_hash(row["prev_hash"], 3, row["ts"], row["type"], row["actor_id"], row["run_id"], {"i": 999})
    conn.execute("UPDATE audit_events SET body_json = '{\"i\":999}', event_hash = ? WHERE seq = 3", (new_hash,))
    report = audit.verify_db(conn)
    assert not report.ok and report.broken_at_seq == 4 and "prev_hash" in report.reason


def test_deleted_row_fails_where_the_gap_is(conn):
    conn.execute("DELETE FROM audit_events WHERE seq = 3")
    report = audit.verify_db(conn)
    assert not report.ok and report.broken_at_seq == 4 and "gap" in report.reason


def test_reordered_rows_fail_at_first_moved_row(conn):
    conn.execute("UPDATE audit_events SET seq = 100 WHERE seq = 2")
    conn.execute("UPDATE audit_events SET seq = 2 WHERE seq = 4")
    conn.execute("UPDATE audit_events SET seq = 4 WHERE seq = 100")
    report = audit.verify_db(conn)
    assert not report.ok and report.broken_at_seq == 2


def test_expected_head_catches_a_cut_off_end(conn):
    head = audit.verify_db(conn).head
    assert audit.verify_db(conn, expected_head=head).ok
    conn.execute("DELETE FROM audit_events WHERE seq = 5")
    report = audit.verify_db(conn, expected_head=head)
    assert audit.verify_db(conn).ok          # the shorter chain is internally consistent...
    assert not report.ok and "cut" in report.reason  # ...but the noted head is gone


def test_expected_head_from_the_past_still_passes_after_growth(conn):
    old_head = audit.verify_db(conn).head
    with db.transaction(conn):
        audit.append(conn, "TEST", {"i": 6})
    assert audit.verify_db(conn, expected_head=old_head).ok
