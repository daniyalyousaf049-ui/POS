from __future__ import annotations

from contextlib import closing
from datetime import date, timedelta
from typing import Iterable

from models.branch_report import BranchStock, BranchSummary
from models.user import Admin, Pharmacist
from repositories.database import Database


def _branch_scope(user: object, requested_branch_ids: Iterable[int] | None) -> tuple[int, ...] | None:
    if not isinstance(user, (Admin, Pharmacist)) or not hasattr(user, "branch_id"):
        raise PermissionError("The user's branch access is not configured.")

    assigned_branch_id = getattr(user, "branch_id")
    if isinstance(user, Admin) and assigned_branch_id is None:
        is_admin = True
    elif isinstance(user, Admin):
        raise PermissionError("An admin must have no assigned branch.")
    else:
        is_admin = False
        if assigned_branch_id is None:
            raise PermissionError("A pharmacist must have an assigned branch.")

    if assigned_branch_id is not None and (
        isinstance(assigned_branch_id, bool)
        or not isinstance(assigned_branch_id, int)
        or assigned_branch_id < 1
    ):
        raise PermissionError("The user's assigned branch is invalid.")

    requested_ids: tuple[int, ...] | None = None
    if requested_branch_ids is not None:
        if isinstance(requested_branch_ids, (str, bytes)):
            raise ValueError("Branch IDs must be an iterable of positive integers.")
        try:
            requested_ids = tuple(dict.fromkeys(requested_branch_ids))
        except TypeError as error:
            raise ValueError("Branch IDs must be an iterable of positive integers.") from error
        if any(
            isinstance(branch_id, bool)
            or not isinstance(branch_id, int)
            or branch_id < 1
            for branch_id in requested_ids
        ):
            raise ValueError("Branch IDs must be positive integers.")

    if not is_admin:
        if requested_ids is not None and any(
            branch_id != assigned_branch_id for branch_id in requested_ids
        ):
            raise PermissionError("Users may only access their assigned branch.")
        return (assigned_branch_id,) if requested_ids is None else requested_ids

    return requested_ids


def _scope_sql(branch_ids: tuple[int, ...] | None) -> tuple[str, tuple[int, ...]]:
    query = "SELECT branch_id, name FROM branches"
    if branch_ids is None:
        return query, ()
    if not branch_ids:
        return query + " WHERE 0", ()
    placeholders = ", ".join("?" for _ in branch_ids)
    return query + f" WHERE branch_id IN ({placeholders})", branch_ids


class BranchReportRepository:
    """Read-only aggregate queries for branch reporting."""

    def __init__(self, database: Database):
        self.database = database

    def get_branch_summary(
        self,
        user: object,
        date_from: date,
        date_to: date,
        branch_ids: Iterable[int] | None = None,
    ) -> list[BranchSummary]:
        visible_ids = _branch_scope(user, branch_ids)
        scope_sql, scope_params = _scope_sql(visible_ids)
        as_of = date.today()
        near_expiry_end = as_of + timedelta(days=30)

        query = f"""
            WITH branch_scope AS (
                {scope_sql}
            ),
            eligible_stock AS (
                SELECT branch_id, med_id,
                       SUM(stock_base_units) AS available_qty,
                       SUM(
                           (stock_base_units - bonus_base_units_remaining) * trade_price_paisa
                       ) AS stock_value_paisa,
                       SUM(
                           CASE WHEN date(expiry_date) <= date(?)
                                THEN (stock_base_units - bonus_base_units_remaining)
                                     * trade_price_paisa ELSE 0 END
                       ) AS near_expiry_value_paisa
                FROM batches
                WHERE date(expiry_date) > date(?)
                GROUP BY branch_id, med_id
            ),
            stock_totals AS (
                SELECT branch_id,
                       SUM(stock_value_paisa) AS stock_value_paisa,
                       SUM(near_expiry_value_paisa) AS near_expiry_value_paisa
                FROM eligible_stock
                GROUP BY branch_id
            ),
            low_stock AS (
                SELECT bs.branch_id,
                       SUM(
                           CASE WHEN COALESCE(es.available_qty, 0) <= m.reorder_level
                                THEN 1 ELSE 0 END
                       ) AS low_stock_count
                FROM branch_scope bs
                CROSS JOIN medicines m
                LEFT JOIN eligible_stock es
                    ON es.branch_id = bs.branch_id AND es.med_id = m.med_id
                GROUP BY bs.branch_id
            ),
            sales_by_branch AS (
                SELECT i.branch_id,
                       SUM(MAX(0, i.total_paisa - COALESCE(r.refund_paisa, 0)))
                           AS net_sales_paisa,
                       COUNT(*) AS invoice_count
                FROM sales_invoices i
                JOIN branch_scope bs ON bs.branch_id = i.branch_id
                LEFT JOIN (
                    SELECT invoice_id, SUM(refund_paisa) AS refund_paisa
                    FROM sales_returns
                    GROUP BY invoice_id
                ) r ON r.invoice_id = i.invoice_id
                WHERE i.status IN ('completed', 'partially_returned', 'returned')
                  AND date(i.timestamp) >= date(?)
                  AND date(i.timestamp) <= date(?)
                GROUP BY i.branch_id
            )
            SELECT bs.branch_id, bs.name AS branch_name,
                   COALESCE(s.net_sales_paisa, 0) AS net_sales_paisa,
                   COALESCE(s.invoice_count, 0) AS invoice_count,
                   COALESCE(st.stock_value_paisa, 0) AS stock_value_paisa,
                   COALESCE(st.near_expiry_value_paisa, 0) AS near_expiry_value_paisa,
                   COALESCE(ls.low_stock_count, 0) AS low_stock_count
            FROM branch_scope bs
            LEFT JOIN sales_by_branch s ON s.branch_id = bs.branch_id
            LEFT JOIN stock_totals st ON st.branch_id = bs.branch_id
            LEFT JOIN low_stock ls ON ls.branch_id = bs.branch_id
            ORDER BY bs.name COLLATE NOCASE, bs.branch_id
        """
        params = (
            *scope_params,
            near_expiry_end.isoformat(),
            as_of.isoformat(),
            date_from.isoformat(),
            date_to.isoformat(),
        )
        with closing(self.database.connect()) as connection:
            rows = connection.execute(query, params).fetchall()
        return [
            BranchSummary(
                branch_id=row["branch_id"],
                branch_name=row["branch_name"],
                net_sales_paisa=row["net_sales_paisa"],
                invoice_count=row["invoice_count"],
                stock_value_paisa=row["stock_value_paisa"],
                near_expiry_value_paisa=row["near_expiry_value_paisa"],
                low_stock_count=row["low_stock_count"],
            )
            for row in rows
        ]

    def get_stock_by_branch(self, user: object, med_id: str) -> list[BranchStock]:
        visible_ids = _branch_scope(user, None)
        scope_sql, scope_params = _scope_sql(visible_ids)
        as_of = date.today().isoformat()
        query = f"""
            WITH branch_scope AS (
                {scope_sql}
            )
            SELECT bs.branch_id, bs.name AS branch_name,
                   COALESCE(SUM(b.stock_base_units), 0) AS qty_base
            FROM medicines m
            CROSS JOIN branch_scope bs
            LEFT JOIN batches b
                ON b.branch_id = bs.branch_id
               AND b.med_id = m.med_id
               AND date(b.expiry_date) > date(?)
            WHERE m.med_id = ?
            GROUP BY bs.branch_id, bs.name
            ORDER BY bs.name COLLATE NOCASE, bs.branch_id
        """
        params = (*scope_params, as_of, med_id)
        with closing(self.database.connect()) as connection:
            rows = connection.execute(query, params).fetchall()
        return [
            BranchStock(
                branch_id=row["branch_id"],
                branch_name=row["branch_name"],
                qty_base=row["qty_base"],
            )
            for row in rows
        ]
