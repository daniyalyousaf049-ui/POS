# Requests for Daniyal

Please add the branch pages to `app.py`; no existing source files were changed by this implementation.

Add these entries to the shared logged-in `pages` list:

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

Add this entry inside the existing Admin-only `pages.extend([...])` list:

```python
st.Page("ui/branch_management.py", title="Branch management",
        icon=":material/store:",
        help="Create, edit, activate, and deactivate pharmacy branches."),
```
