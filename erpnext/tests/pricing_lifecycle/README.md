# Pricing rule lifecycle harness (P2 — pricing-controller-paths)

Replays the Desk controller lifecycle of Pricing Rules on the transaction doctypes
(Quotation, Sales Order, Sales Invoice, Delivery Note, Purchase Order, Purchase Invoice,
Purchase Receipt) without a bench: the **real** controller sources are loaded and executed
in a Node `vm` context, only the browser framework (`frappe`, `frm`, `$`) is stubbed.

## Run

```bash
node erpnext/tests/pricing_lifecycle/pricing_lifecycle.test.js .
```

Exit code 0 when the A–G matrix is green on every transaction, 1 otherwise.

## What is real / what is stubbed

| Layer | Status |
|---|---|
| `erpnext/public/js/controllers/transaction.js` | executed unmodified |
| `erpnext/public/js/controllers/taxes_and_totals.js` | executed unmodified |
| `erpnext/public/js/utils/sales_common.js` | executed unmodified |
| `erpnext/public/js/controllers/buying.js` | loaded, used for the buying controller |
| `frappe.*` / `frm` / `$` | stub, mirrors the framework API only |
| Pricing rule **selection** (SQL, priority, conditions) | fixture table `RULES` (P1 territory) |
| `pricing_rule.apply_pricing_rule` / `remove_pricing_rules` / `remove_pricing_rule_for_item` | transcribed from `pricing_rule.py:402,824,837,879` — a fixed oracle, not under test |
| totals, gross profit, commission, UI dialogs | neutralised: not part of the rule lifecycle |

Deliberately faithful details: `$.each` captures the array length once and stops on a
hole, exactly like jQuery — that is what makes the free-item removal defect observable.
`frappe.model.set_value` writes silently (no recursive field triggers), so assertions read
the settled row state.

## Red controls

```bash
python3 erpnext/tests/pricing_lifecycle/red_controls.py
```

Reverts each fix in isolation into a throwaway tree under `$TMPDIR` and re-runs the matrix.
Expected: reverting `ignore_pricing_rule()` free-item collection fails column D only;
reverting `drop_stale_pricing_rule_details()` fails C and E only.
