from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class BranchSummary:
    branch_id: int
    branch_name: str
    net_sales_paisa: int
    invoice_count: int
    stock_value_paisa: int
    near_expiry_value_paisa: int
    low_stock_count: int


@dataclass(frozen=True, slots=True)
class BranchStock:
    branch_id: int
    branch_name: str
    qty_base: int
