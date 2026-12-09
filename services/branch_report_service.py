from __future__ import annotations

from datetime import date, datetime
from typing import Iterable

from models.branch_report import BranchStock, BranchSummary
from repositories.branch_report_repository import BranchReportRepository
from repositories.database import Database


class BranchReportService:
    """Validates report inputs and delegates branch-scoped reads."""

    _COMPARISON_METRICS = {
        "net_sales_paisa",
        "invoice_count",
        "stock_value_paisa",
        "near_expiry_value_paisa",
        "low_stock_count",
    }

    def __init__(self, database: Database):
        self.repository = BranchReportRepository(database)

    @staticmethod
    def _parse_date(value: date | str, label: str) -> date:
        if isinstance(value, datetime):
            return value.date()
        if isinstance(value, date):
            return value
        if isinstance(value, str):
            try:
                return date.fromisoformat(value)
            except ValueError as error:
                raise ValueError(f"{label} must be an ISO-formatted date.") from error
        raise ValueError(f"{label} must be a date or ISO-formatted date string.")

    @classmethod
    def _date_range(cls, date_from: date | str, date_to: date | str) -> tuple[date, date]:
        start = cls._parse_date(date_from, "date_from")
        end = cls._parse_date(date_to, "date_to")
        if start > end:
            raise ValueError("date_from must be on or before date_to.")
        return start, end

    def get_branch_summary(
        self,
        user: object,
        date_from: date | str,
        date_to: date | str,
        branch_ids: Iterable[int] | None = None,
    ) -> list[BranchSummary]:
        start, end = self._date_range(date_from, date_to)
        return self.repository.get_branch_summary(user, start, end, branch_ids)

    def get_stock_by_branch(self, user: object, med_id: str) -> list[BranchStock]:
        if not isinstance(med_id, str) or not med_id.strip():
            raise ValueError("med_id is required.")
        return self.repository.get_stock_by_branch(user, med_id.strip())

    def compare_branches(
        self,
        user: object,
        date_from: date | str,
        date_to: date | str,
        metric: str,
    ) -> list[tuple[str, int]]:
        if not isinstance(metric, str) or metric not in self._COMPARISON_METRICS:
            valid_metrics = ", ".join(sorted(self._COMPARISON_METRICS))
            raise ValueError(f"Unsupported comparison metric. Choose one of: {valid_metrics}.")
        summaries = self.get_branch_summary(user, date_from, date_to)
        return [(summary.branch_name, getattr(summary, metric)) for summary in summaries]
