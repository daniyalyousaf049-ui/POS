from contextlib import closing
from datetime import date, datetime, timedelta
from types import SimpleNamespace

import pytest

from models.user import Admin, Pharmacist
from repositories.database import Database
from services.branch_report_service import BranchReportService


def _user(role, branch_id):
    user = role("test-user", "test-user", "unused", is_hashed=True)
    user.branch_id = branch_id
    return user


@pytest.fixture
def reporting_database(tmp_path):
    database = Database(tmp_path / "branch-report-service.sqlite3", import_legacy=False)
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
        connection.execute(
            "INSERT OR IGNORE INTO medicines (med_id, name, reorder_level) VALUES ('MED-A', 'Medicine A', 5)"
        )
        connection.commit()
    return database


def _add_invoice(database, invoice_id, branch_id, sold_on, total_paisa, status="completed"):
    with closing(database.connect()) as connection:
        connection.execute(
            "INSERT INTO sales_invoices (invoice_id, user_id, timestamp, subtotal_paisa, "
            "discount_paisa, tax_paisa, total_paisa, status, branch_id) "
            "VALUES (?, 'admin', ?, ?, 0, 0, ?, ?, ?)",
            (
                invoice_id,
                f"{sold_on.isoformat()} 12:00:00",
                total_paisa,
                total_paisa,
                status,
                branch_id,
            ),
        )
        connection.commit()


def _add_refund(database, return_id, invoice_id, refund_paisa):
    with closing(database.connect()) as connection:
        connection.execute(
            "INSERT INTO sales_returns (return_id, invoice_id, user_id, refund_method, "
            "refund_paisa, reason) VALUES (?, ?, 'admin', 'Cash', ?, 'Test refund')",
            (return_id, invoice_id, refund_paisa),
        )
        connection.commit()


def _add_batch(database, batch_id, branch_id, expiry, quantity, cost_paisa):
    with closing(database.connect()) as connection:
        connection.execute(
            "INSERT OR IGNORE INTO batches (batch_id, med_id, batch_no, expiry_date, stock_base_units, "
            "trade_price_paisa, retail_price_paisa, branch_id) "
            "VALUES (?, 'MED-A', ?, ?, ?, ?, ?, ?)",
            (batch_id, batch_id, expiry.isoformat(), quantity, cost_paisa, cost_paisa, branch_id),
        )
        connection.commit()


def test_sales_use_inclusive_dates_and_account_for_partial_full_and_voided_refunds(
    reporting_database,
):
    service = BranchReportService(reporting_database)
    start = date(2025, 1, 10)
    end = date(2025, 1, 12)
    _add_invoice(reporting_database, "START", 1, start, 10_000)
    _add_refund(reporting_database, "R-START", "START", 2_500)
    _add_refund(reporting_database, "R-START-2", "START", 500)
    _add_invoice(reporting_database, "END", 1, end, 5_000, "returned")
    _add_refund(reporting_database, "R-END", "END", 5_000)
    _add_invoice(reporting_database, "MIDDLE", 1, start + timedelta(days=1), 9_000)
    _add_invoice(reporting_database, "BEFORE", 1, start - timedelta(days=1), 20_000)
    _add_invoice(reporting_database, "AFTER", 1, end + timedelta(days=1), 30_000)
    _add_invoice(reporting_database, "VOID", 1, start, 40_000, "voided")
    _add_refund(reporting_database, "R-VOID", "VOID", 40_000)
    _add_invoice(reporting_database, "OTHER-BRANCH", 2, start, 700)

    summary = service.get_branch_summary(
        _user(Admin, None),
        datetime(2025, 1, 10, 23, 59),
        datetime(2025, 1, 12, 0, 1),
    )

    assert [(row.net_sales_paisa, row.invoice_count) for row in summary] == [
        (16_000, 3),
        (700, 1),
    ]


def test_pharmacist_cannot_read_other_branch_by_filter_or_stock_lookup(reporting_database):
    service = BranchReportService(reporting_database)
    pharmacist = _user(Pharmacist, 1)
    _add_invoice(reporting_database, "NORTH", 1, date.today(), 1_000)
    _add_invoice(reporting_database, "SOUTH", 2, date.today(), 2_000)

    assert [row.branch_id for row in service.get_branch_summary(
        pharmacist, date.today(), date.today(), branch_ids=[1]
    )] == [1]
    with pytest.raises(PermissionError):
        service.get_branch_summary(pharmacist, date.today(), date.today(), branch_ids=[2])
    with pytest.raises(PermissionError):
        service.get_branch_summary(pharmacist, date.today(), date.today(), branch_ids=[1, 2])
    assert [row.branch_id for row in service.get_stock_by_branch(pharmacist, "MED-A")] == [1]


def test_comparison_supports_every_summary_metric(reporting_database):
    service = BranchReportService(reporting_database)
    _add_invoice(reporting_database, "NORTH", 1, date.today(), 1_000)
    _add_invoice(reporting_database, "SOUTH", 2, date.today(), 2_000)
    _add_batch(reporting_database, "NORTH-STOCK", 1, date.today() + timedelta(days=30), 2, 300)
    _add_batch(reporting_database, "SOUTH-STOCK", 2, date.today() + timedelta(days=31), 7, 400)
    user = _user(Admin, None)

    expected = {
        "net_sales_paisa": [("North", 1_000), ("South", 2_000)],
        "invoice_count": [("North", 1), ("South", 1)],
        "stock_value_paisa": [("North", 600), ("South", 2_800)],
        "near_expiry_value_paisa": [("North", 600), ("South", 0)],
        "low_stock_count": [("North", 1), ("South", 0)],
    }
    for metric, values in expected.items():
        assert service.compare_branches(user, date.today(), date.today(), metric) == values


def test_pharmacist_with_null_branch_is_rejected(reporting_database):
    service = BranchReportService(reporting_database)
    pharmacist = _user(Pharmacist, None)

    with pytest.raises(PermissionError):
        service.get_branch_summary(pharmacist, date.today(), date.today())
    with pytest.raises(PermissionError):
        service.get_stock_by_branch(pharmacist, "MED-A")


def test_invalid_comparison_metric_is_rejected(reporting_database):
    service = BranchReportService(reporting_database)

    with pytest.raises(ValueError, match="Unsupported comparison metric"):
        service.compare_branches(_user(Admin, None), date.today(), date.today(), "unknown")


def test_empty_and_missing_branch_results(reporting_database):
    service = BranchReportService(reporting_database)

    assert service.get_branch_summary(
        _user(Admin, None), date.today(), date.today(), branch_ids=[999]
    ) == []
    assert service.get_branch_summary(
        _user(Pharmacist, 999), date.today(), date.today()
    ) == []
    assert service.get_stock_by_branch(_user(Pharmacist, 999), "MED-A") == []
    assert service.get_branch_summary(
        _user(Admin, None), date.today(), date.today()
    )[0].net_sales_paisa == 0


def test_invalid_date_ranges_and_missing_user_scope_are_rejected(reporting_database):
    service = BranchReportService(reporting_database)
    with pytest.raises(ValueError, match="on or before"):
        service.get_branch_summary(
            _user(Admin, None), date.today(), date.today() - timedelta(days=1)
        )
    with pytest.raises(PermissionError):
        service.get_branch_summary(SimpleNamespace(), date.today(), date.today())
