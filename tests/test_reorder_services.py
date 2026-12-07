from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal

import pytest

from models.procurement import GoodsReceiptLine
from models.reorder import PurchaseOrderSelection, ReorderSettings
from models.user import Admin
from repositories.database import Database, PharmacyRepository
from services.procurement_service import ProcurementService
from services.purchase_order_service import PurchaseOrderService
from services.reorder_service import ReorderService
from services.sales_velocity_service import get_avg_daily_sales, get_velocity_for_all


@pytest.fixture
def repo() -> PharmacyRepository:
    repository = PharmacyRepository(Database(":memory:", import_legacy=False))
    repository.create_user(Admin("U-TEST", "test-admin", "secret"))
    return repository


def add_medicine(
    repo: PharmacyRepository,
    med_id: str = "MED-A",
    *,
    units_per_strip: int = 2,
    strips_per_box: int = 5,
    reorder_level: int = 10,
) -> None:
    repo.create_medicine(
        med_id, f"Medicine {med_id}", "salt", "maker", "",
        "OTC", units_per_strip, strips_per_box, reorder_level,
    )


def add_batch(
    repo: PharmacyRepository,
    supplier_id: str,
    *,
    med_id: str = "MED-A",
    batch_no: str = "B-1",
    stock: int = 0,
    expiry: date | None = None,
) -> str:
    return repo.add_batch(
        med_id,
        batch_no,
        expiry or date.today() + timedelta(days=365),
        stock,
        1000,
        2000,
        "0",
        supplier_id,
    )


def add_sale(
    repo: PharmacyRepository,
    batch_id: str,
    quantity: int,
    *,
    sold_on: date | None = None,
    status: str = "completed",
) -> None:
    sold_on = sold_on or date.today()
    with repo.database.transaction() as connection:
        connection.execute(
            """
            INSERT INTO sales_invoices (
                invoice_id, user_id, subtotal_paisa, discount_paisa, tax_paisa,
                total_paisa, status, timestamp
            ) VALUES (?, 'U-TEST', 0, 0, 0, 0, ?, ?)
            """,
            (f"INV-{sold_on.isoformat()}-{quantity}-{status}", status, sold_on.isoformat()),
        )
        invoice_id = f"INV-{sold_on.isoformat()}-{quantity}-{status}"
        connection.execute(
            """
            INSERT INTO sales_items (
                sales_item_id, invoice_id, batch_id, quantity, selling_unit,
                base_quantity, unit_price_paisa, cost_price_paisa, subtotal_paisa,
                discount_paisa, tax_paisa, total_paisa
            ) VALUES (?, ?, ?, ?, 'Tablet', ?, 1, 1, 0, 0, 0, 0)
            """,
            (f"SI-{invoice_id}", invoice_id, batch_id, quantity, quantity),
        )


def test_velocity_uses_base_unit_sales_and_excludes_voided_and_out_of_window(repo):
    repo.create_supplier("Supplier", "", "", "", "")
    supplier_id = repo.suppliers()[0]["supplier_id"]
    add_medicine(repo)
    batch_id = add_batch(repo, supplier_id)
    add_sale(repo, batch_id, 12)
    add_sale(repo, batch_id, 30, status="voided")
    add_sale(repo, batch_id, 100, sold_on=date.today() - timedelta(days=31))

    assert get_avg_daily_sales("MED-A", 30, date.today(), repository=repo) == Decimal("0.4")
    assert get_velocity_for_all(30, date.today(), repository=repo) == {
        "MED-A": Decimal("0.4")
    }

def test_batch_velocity_calls_aggregate_repository_once(repo, monkeypatch):
    repo.create_supplier("Supplier", "", "", "", "")
    add_medicine(repo, "MED-A")
    add_medicine(repo, "MED-B")
    original = repo.sales_units_by_medicine
    calls = 0

    def count_queries(*args, **kwargs):
        nonlocal calls
        calls += 1
        return original(*args, **kwargs)

    monkeypatch.setattr(repo, "sales_units_by_medicine", count_queries)
    result = get_velocity_for_all(repository=repo)

    assert result == {"MED-A": Decimal(0), "MED-B": Decimal(0)}
    assert calls == 1


def test_suggestion_formula_and_pack_rounding(repo):
    supplier_id = repo.create_supplier("Supplier", "", "", "", "")
    add_medicine(repo)
    batch_id = add_batch(repo, supplier_id, stock=20)
    add_sale(repo, batch_id, 60)
    service = ReorderService(repo)
    service.save_settings(ReorderSettings("MED-A", 5, 3, 1, supplier_id), "U-TEST")

    suggestion = service.get_suggestions(date.today())[0]
    assert suggestion.avg_daily_sales == Decimal(2)
    # Target is avg * (5 + 7) + avg * 3 = 30 units; stock is 20.
    assert suggestion.reorder_point == Decimal(16)
    assert suggestion.suggested_packs == 1
    assert suggestion.suggested_qty_base == 10
    assert suggestion.estimated_cost_paisa == 10000


def test_minimum_order_packs_are_enforced(repo):
    supplier_id = repo.create_supplier("Supplier", "", "", "", "")
    add_medicine(repo)
    batch_id = add_batch(repo, supplier_id, stock=0)
    add_sale(repo, batch_id, 1)
    ReorderService(repo).save_settings(
        ReorderSettings("MED-A", 1, 0, 4, supplier_id), "U-TEST"
    )

    suggestion = ReorderService(repo).get_suggestions(date.today())[0]
    assert suggestion.suggested_packs == 4
    assert suggestion.suggested_qty_base == 40


def test_near_expiry_stock_is_excluded_from_sellable_stock(repo):
    supplier_id = repo.create_supplier("Supplier", "", "", "", "")
    add_medicine(repo)
    early = add_batch(
        repo, supplier_id, batch_no="EXP", stock=100,
        expiry=date.today() + timedelta(days=2),
    )
    add_batch(
        repo, supplier_id, batch_no="LATE", stock=100,
        expiry=date.today() + timedelta(days=100),
    )
    add_sale(repo, early, 300)
    ReorderService(repo).save_settings(
        ReorderSettings("MED-A", 7, 7, 1, supplier_id), "U-TEST"
    )

    suggestion = ReorderService(repo).get_suggestions(date.today())[0]
    assert suggestion.current_stock == 200
    assert suggestion.sellable_stock == 120


def test_pending_purchase_order_quantity_reduces_suggestion(repo):
    supplier_id = repo.create_supplier("Supplier", "", "", "", "")
    add_medicine(repo)
    batch_id = add_batch(repo, supplier_id, stock=0)
    add_sale(repo, batch_id, 300)
    ReorderService(repo).save_settings(
        ReorderSettings("MED-A", 7, 7, 1, supplier_id), "U-TEST"
    )
    PurchaseOrderService(repo).create_po_from_suggestions(
        [PurchaseOrderSelection("MED-A", supplier_id, 3, 10000)], "U-TEST"
    )

    suggestion = ReorderService(repo).get_suggestions(date.today())[0]
    assert suggestion.suggested_packs == 18
    assert suggestion.suggested_qty_base == 180


def test_suggestions_default_to_minimum_order_for_low_stock_without_sales(repo):
    supplier_id = repo.create_supplier("Supplier", "", "", "", "")
    add_medicine(repo, reorder_level=10)
    add_batch(repo, supplier_id, stock=5)

    suggestion = ReorderService(repo).get_suggestions(date.today())[0]
    assert suggestion.avg_daily_sales == 0
    assert suggestion.suggested_packs == 1


def test_purchase_orders_are_grouped_by_supplier_and_can_be_rendered(repo):
    first_supplier = repo.create_supplier("Supplier one", "03001234567", "", "", "")
    second_supplier = repo.create_supplier("Supplier two", "", "", "", "")
    add_medicine(repo, "MED-A")
    add_medicine(repo, "MED-B")
    service = PurchaseOrderService(repo)

    ids = service.create_po_from_suggestions(
        [
            PurchaseOrderSelection("MED-A", first_supplier, 2, 12500),
            PurchaseOrderSelection("MED-B", second_supplier, 1, 8000),
        ],
        "U-TEST",
    )
    orders = repo.list_purchase_orders()
    assert len(ids) == len(orders) == 2
    assert {order["supplier_id"] for order in orders} == {first_supplier, second_supplier}
    assert len(service.list_orders("DRAFT")) == 2
    assert len(service.list_open_orders_for_supplier(first_supplier)) == 1
    assert sum(
        row["action"] == "purchase_order_create" for row in repo.list_audit_logs()
    ) == 2

    first_id = next(
        order["id"] for order in orders if order["supplier_id"] == first_supplier
    )
    text = service.generate_po_text(first_id)
    assert "Medicine MED-A: 2 pack(s)" in text
    assert "Estimated total: PKR 250.00" in text
    assert service.generate_po_pdf(first_id).startswith(b"%PDF")
    assert service.get_whatsapp_link(first_id).startswith("https://wa.me/923001234567?")
    service.update_status(first_id, "SENT", "U-TEST")
    assert next(order for order in repo.list_purchase_orders() if order["id"] == first_id)["status"] == "SENT"


def test_purchase_order_group_creation_rolls_back_atomically(repo, monkeypatch):
    first_supplier = repo.create_supplier("Supplier one", "", "", "", "")
    second_supplier = repo.create_supplier("Supplier two", "", "", "", "")
    add_medicine(repo, "MED-A")
    add_medicine(repo, "MED-B")
    service = PurchaseOrderService(repo)
    original = repo.create_purchase_order
    calls = 0

    def fail_second(*args, **kwargs):
        nonlocal calls
        calls += 1
        if calls == 2:
            raise RuntimeError("simulated insert failure")
        return original(*args, **kwargs)

    monkeypatch.setattr(repo, "create_purchase_order", fail_second)
    with pytest.raises(RuntimeError, match="simulated insert failure"):
        service.create_po_from_suggestions(
            [
                PurchaseOrderSelection("MED-A", first_supplier, 1, 100),
                PurchaseOrderSelection("MED-B", second_supplier, 1, 100),
            ],
            "U-TEST",
        )
    assert repo.list_purchase_orders() == []
    assert not any(
        row["action"] == "purchase_order_create" for row in repo.list_audit_logs()
    )


def test_grn_updates_linked_purchase_order_until_all_packs_arrive(repo):
    supplier_id = repo.create_supplier("Supplier", "", "", "", "")
    add_medicine(repo)
    po_service = PurchaseOrderService(repo)
    po_id = po_service.create_po_from_suggestions(
        [PurchaseOrderSelection("MED-A", supplier_id, 2, 10000)], "U-TEST"
    )[0]
    procurement = ProcurementService(repo)

    first = procurement.receive_grn(
        supplier_id=supplier_id,
        invoice_number="GRN-1",
        created_by="U-TEST",
        purchase_order_id=po_id,
        lines=[
            GoodsReceiptLine(
                "MED-A", "B-GRN-1", date.today() + timedelta(days=365),
                "Tablet", 10, 0, Decimal("10"), Decimal("20"), Decimal("0"),
            )
        ],
    )
    assert first["purchase_order_status"] == "PARTIAL"
    second = procurement.receive_grn(
        supplier_id=supplier_id,
        invoice_number="GRN-2",
        created_by="U-TEST",
        purchase_order_id=po_id,
        lines=[
            GoodsReceiptLine(
                "MED-A", "B-GRN-2", date.today() + timedelta(days=365),
                "Tablet", 10, 0, Decimal("10"), Decimal("20"), Decimal("0"),
            )
        ],
    )
    assert second["purchase_order_status"] == "RECEIVED"
    assert any(
        row["action"] == "purchase_order_status_update"
        for row in repo.list_audit_logs()
    )


def test_pending_purchase_order_prevents_duplicate_zero_sales_replenishment(repo):
    supplier_id = repo.create_supplier("Supplier", "", "", "", "")
    add_medicine(repo, reorder_level=10)
    add_batch(repo, supplier_id, stock=5)
    PurchaseOrderService(repo).create_po_from_suggestions(
        [PurchaseOrderSelection("MED-A", supplier_id, 1, 10000)], "U-TEST"
    )

    assert ReorderService(repo).get_suggestions(date.today()) == []


def test_reorder_settings_round_trip_and_audit(repo):
    supplier_id = repo.create_supplier("Supplier", "", "", "", "")
    add_medicine(repo)
    service = ReorderService(repo)
    settings = ReorderSettings("MED-A", 4, 6, 2, supplier_id)
    service.save_settings(settings, "U-TEST")

    assert service.get_settings("MED-A") == settings
    assert service.get_settings("missing") == ReorderSettings("missing")
    assert service.list_medicines()[0]["med_id"] == "MED-A"
    assert service.list_suppliers()[0]["supplier_id"] == supplier_id
    assert any(row["action"] == "reorder_settings_update" for row in repo.list_audit_logs())


def test_sales_window_rejects_nonpositive_days(repo):
    with pytest.raises(ValueError, match="positive"):
        get_avg_daily_sales("MED-A", 0, repository=repo)
    with pytest.raises(ValueError, match="positive"):
        get_velocity_for_all(-1, repository=repo)


def test_reorder_settings_reject_fractional_values(repo):
    add_medicine(repo)
    with pytest.raises(ValueError, match="whole numbers"):
        ReorderService(repo).save_settings(
            ReorderSettings("MED-A", 2.5, 1, 1), "U-TEST"
        )


def test_procurement_lists_open_orders_for_supplier(repo):
    supplier_id = repo.create_supplier("Supplier", "", "", "", "")
    add_medicine(repo)
    po_service = PurchaseOrderService(repo)
    po_id = po_service.create_po_from_suggestions(
        [PurchaseOrderSelection("MED-A", supplier_id, 1, 100)], "U-TEST"
    )[0]
    procurement = ProcurementService(repo)

    assert [row["id"] for row in procurement.open_purchase_orders(supplier_id)] == [po_id]
    assert procurement.open_purchase_orders("missing") == []


def test_current_schema_migration_is_idempotent(repo):
    repo.database.initialize(import_legacy=False)

    with repo.database.connect() as connection:
        version = connection.execute("PRAGMA user_version").fetchone()[0]
        tables = {
            row[0] for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            ).fetchall()
        }
    assert version >= 4
    assert {
        "reorder_settings", "purchase_orders", "purchase_order_items", "purchase_order_grns"
    }.issubset(tables)
    assert {
        "salts", "medicine_salts", "drug_interactions", "customer_allergies",
        "interaction_overrides",
    }.issubset(tables)
