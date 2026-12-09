# Mohsin changes: Multi-Branch Reporting and UI

## Files created

- `models/branch_report.py` — immutable `BranchSummary` and `BranchStock` report records.
- `repositories/branch_report_repository.py` — read-only, parameterized aggregate queries using one query per report; it does not perform per-branch/per-medicine N+1 reads.
- `services/branch_report_service.py` — date validation, branch visibility enforcement, summaries, stock lookup, and metric comparison.
- `ui/branch_dashboard.py` — period presets, branch metric cards, comparison chart, summary table, and Excel export.
- `ui/branch_management.py` — administrator-only branch listing, creation, editing, and activation/deactivation.
- `ui/transfer_request.py` — sending/receiving branch selection, medicine search, FEFO allocation, editable quantities, and request submission.
- `ui/transfer_inbox.py` — Incoming, Outgoing, and History tabs with status-aware approve/reject/dispatch/receive/cancel actions.
- `ui/branch_stock_lookup.py` — medicine search with base-unit stock by authorized branch.
- `tests/test_branch_report_service.py` — hand-calculated sales/returns/voids, branch isolation, stock-by-branch, comparison order, and empty-data tests.
- `docs/MOHSIN_REQUESTS.md` — requested app navigation additions for Daniyal.

## Sales and refund treatment

The existing invoice status constraint is `completed`, `partially_returned`, `returned`, or `voided`. Voiding changes the invoice status to `voided` and writes payment reversal rows to `sales_returns`. The reporting repository excludes voided invoices, and subtracts `SUM(sales_returns.refund_paisa)` from the total for each remaining invoice. Stock and money totals are accumulated as integer base units and integer paisa.

## Test commands

Focused reporting tests:

```powershell
python -m pytest -q tests/test_branch_report_service.py
```

Full suite:

```powershell
python -m pytest -q
```

The test fixture creates a temporary database through the existing `Database` class, then ensures the branch table and contract branch columns exist before inserting the reporting fixture directly.

Latest full-suite result: **53 passed, 1 failed**. The remaining failure is the existing `tests/test_reorder_services.py::test_current_schema_migration_is_idempotent`, whose assertion still expects `user_version == 3`; the branch contract requires version 4. That file is outside this task's allowed edit list.

## App menu entries for Daniyal

Add these pages to the shared logged-in `pages` list in `app.py`:

```python
st.Page("ui/branch_dashboard.py", title="Branch dashboard",
        icon=":material/monitoring:",
        help="Compare branch sales, stock value, near-expiry exposure, and low stock."),
st.Page("ui/branch_stock_lookup.py", title="Branch stock lookup",
        icon=":material/manage_search:",
        help="Find medicine stock across branches the signed-in user may view."),
st.Page("ui/transfer_request.py", title="Request branch stock",
        icon=":material/local_shipping:",
        help="Create a branch stock request using FEFO source-batch allocation."),
st.Page("ui/transfer_inbox.py", title="Inter-branch transfers",
        icon=":material/swap_horiz:",
        help="Approve, dispatch, receive, and review branch stock transfers."),
```

Add this page only inside the existing Admin `pages.extend([...])` block:

```python
st.Page("ui/branch_management.py", title="Branch management",
        icon=":material/store:",
        help="Create, edit, activate, and deactivate pharmacy branches."),
```
