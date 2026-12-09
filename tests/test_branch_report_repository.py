from contextlib import closing
from datetime import date, timedelta

import pytest

from models.user import Admin, Pharmacist
from repositories.branch_report_repository import BranchReportRepository
from repositories.database import Database


def _user(role, branch_id):
    user = role("test-user", "test-user", "unused", is_hashed=True)
    user.branch_id = branch_id
    return user


@pytest.fixture
def reporting_database(tmp_path):
    database = Database(tmp_path / "branch-report.sqlite3", import_legacy=False)
    with closing(database.connect()) as connection:
        connection.execute(
            "CREATE TABLE IF NOT EXISTS branches "
            "(branch_id INTEGER PRIMARY KEY, code TEXT UNIQUE, name TEXT)"
        )
        for table, declaration in (
            ("users", "INTEGER"),
            ("batches", "INTEGER NOT NULL DEFAULT 1"),
            ("sales_invoices", "INTEGER NOT NULL DEFAULT 1"),
            ("shifts", "INTEGER NOT NULL DEFAULT 1"),
            ("purchase_invoices", "INTEGER NOT NULL DEFAULT 1"),
        ):
            columns = {
                row[1] for row in connection.execute(f"PRAGMA table_info({table})")
            }
            if "branch_id" not in columns:
                connection.execute(
                    f"ALTER TABLE {table} ADD COLUMN branch_id {declaration}"
                )
        connection.executemany(
            "INSERT OR IGNORE INTO branches (branch_id, code, name) VALUES (?, ?, ?)",
            [(1, "NORTH", "North"), (2, "SOUTH", "South")],
        )
        connection.execute(
            "UPDATE branches SET code = 'NORTH', name = 'North' WHERE branch_id = 1"
        )
        connection.executemany(
            "INSERT OR IGNORE INTO users (user_id, username, password_hash, role, branch_id) "
            "VALUES (?, ?, ?, ?, ?)",
            [
                ("admin", "admin", "unused", "Admin", None),
                ("pharmacist", "pharmacist", "unused", "Pharmacist", 1),
            ],
        )
        connection.executemany(
            "INSERT OR IGNORE INTO medicines (med_id, name, reorder_level) VALUES (?, ?, ?)",
            [("MED-A", "Medicine A", 5), ("MED-B", "Medicine B", 0)],
        )
        connection.commit()
    return database


def _add_batch(
    database, batch_id, branch_id, med_id, expiry, quantity, cost_paisa, bonus_quantity=0
):
    with closing(database.connect()) as connection:
        connection.execute(
            "INSERT OR IGNORE INTO batches (batch_id, med_id, batch_no, expiry_date, stock_base_units, "
            "trade_price_paisa, retail_price_paisa, branch_id, bonus_base_units_remaining) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                batch_id,
                med_id,
                batch_id,
                expiry.isoformat(),
                quantity,
                cost_paisa,
                cost_paisa,
                branch_id,
                bonus_quantity,
            ),
        )
        connection.commit()


def test_summary_aggregates_branch_stock_cost_near_expiry_and_low_stock(reporting_database):
    today = date.today()
    _add_batch(reporting_database, "A1", 1, "MED-A", today + timedelta(days=1), 2, 100)
    _add_batch(reporting_database, "A2", 1, "MED-A", today + timedelta(days=30), 3, 200)
    _add_batch(reporting_database, "A3", 1, "MED-A", today, 50, 900)
    _add_batch(reporting_database, "B1", 1, "MED-B", today + timedelta(days=31), 1, 500)
    _add_batch(reporting_database, "A4", 2, "MED-A", today + timedelta(days=2), 6, 300)
    _add_batch(reporting_database, "B2", 2, "MED-B", today + timedelta(days=2), 1, 500)

    summaries = BranchReportRepository(reporting_database).get_branch_summary(
        _user(Admin, None), today, today
    )

    assert [(row.branch_name, row.stock_value_paisa) for row in summaries] == [
        ("North", 1_300),
        ("South", 2_300),
    ]
    assert [row.near_expiry_value_paisa for row in summaries] == [800, 2_300]
    assert [row.low_stock_count for row in summaries] == [1, 0]


def test_bonus_units_are_in_stock_quantity_but_excluded_from_both_valuations(
    reporting_database,
):
    today = date.today()
    _add_batch(reporting_database, "PAID-BONUS", 1, "MED-A", today + timedelta(days=1), 8, 100, 3)
    _add_batch(
        reporting_database, "NEAR-BONUS", 1, "MED-A", today + timedelta(days=30), 10, 200, 4
    )
    repository = BranchReportRepository(reporting_database)

    summary = repository.get_branch_summary(_user(Admin, None), today, today)[0]
    stock = repository.get_stock_by_branch(_user(Admin, None), "MED-A")[0]

    assert summary.stock_value_paisa == 1_700
    assert summary.near_expiry_value_paisa == 1_700
    assert stock.qty_base == 18


def test_stock_by_branch_excludes_expired_and_respects_user_scope(reporting_database):
    today = date.today()
    _add_batch(reporting_database, "A1", 1, "MED-A", today + timedelta(days=1), 4, 100)
    _add_batch(reporting_database, "A2", 1, "MED-A", today, 99, 100)
    _add_batch(reporting_database, "A3", 2, "MED-A", today + timedelta(days=1), 7, 100)
    repository = BranchReportRepository(reporting_database)

    assert [row.qty_base for row in repository.get_stock_by_branch(
        _user(Admin, None), "MED-A"
    )] == [4, 7]
    assert [row.qty_base for row in repository.get_stock_by_branch(
        _user(Pharmacist, 1), "MED-A"
    )] == [4]
    assert repository.get_stock_by_branch(_user(Admin, None), "missing") == []


def test_repository_rejects_unauthorized_branch_filter(reporting_database):
    repository = BranchReportRepository(reporting_database)

    with pytest.raises(PermissionError):
        repository.get_branch_summary(
            _user(Pharmacist, 1), date.today(), date.today(), branch_ids=[2]
        )


def test_admin_with_null_branch_can_read_all_branches(reporting_database):
    repository = BranchReportRepository(reporting_database)

    assert [row.branch_id for row in repository.get_branch_summary(
        _user(Admin, None), date.today(), date.today()
    )] == [1, 2]


def test_admin_with_non_null_branch_is_rejected(reporting_database):
    repository = BranchReportRepository(reporting_database)
    admin = _user(Admin, 1)

    with pytest.raises(PermissionError, match="no assigned branch"):
        repository.get_branch_summary(admin, date.today(), date.today())
    with pytest.raises(PermissionError, match="no assigned branch"):
        repository.get_stock_by_branch(admin, "MED-A")


def test_pharmacist_with_null_branch_is_rejected(reporting_database):
    repository = BranchReportRepository(reporting_database)
    pharmacist = _user(Pharmacist, None)

    with pytest.raises(PermissionError):
        repository.get_branch_summary(pharmacist, date.today(), date.today())
    with pytest.raises(PermissionError):
        repository.get_stock_by_branch(pharmacist, "MED-A")


def test_empty_database_reports_zero_metrics_and_missing_branches(reporting_database):
    repository = BranchReportRepository(reporting_database)

    rows = repository.get_branch_summary(
        _user(Admin, None), date.today(), date.today(), branch_ids=[999]
    )
    assert rows == []
    assert [row.low_stock_count for row in repository.get_branch_summary(
        _user(Admin, None), date.today(), date.today()
    )] == [2, 2]
