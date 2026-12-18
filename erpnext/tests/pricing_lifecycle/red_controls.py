#!/usr/bin/env python3
"""Red controls for the pricing-rule lifecycle fixes.

Every fix must make its own test fail when reverted. This script rebuilds the matrix
against trees where one fix is removed at a time, under $TMPDIR (never inside the repo).

    python3 erpnext/tests/pricing_lifecycle/red_controls.py [checkout-root]
"""
import os
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(sys.argv[1] if len(sys.argv) > 1 else os.path.join(HERE, "../../.."))
SRC = os.path.join(ROOT, "erpnext/public/js/controllers/transaction.js")
TEST = os.path.join(HERE, "pricing_lifecycle.test.js")

FIX1_NEW = '''			let item_list = [];
			let free_item_rows = [];

			$.each(this.frm.doc["items"] || [], function (i, d) {
				if (d.item_code) {
					if (d.is_free_item) {
						// Collect free items: removing rows while iterating the live list
						// skips the row that slides into the freed index.
						free_item_rows.push(d.name);
					} else {'''
FIX1_OLD = '''			let item_list = [];

			$.each(this.frm.doc["items"] || [], function (i, d) {
				if (d.item_code) {
					if (d.is_free_item) {
						// Simply remove free items
						me.frm.get_field("items").grid.grid_rows[i].remove();
					} else {'''

FIX1_TAIL_NEW = '''			});

			free_item_rows.forEach((row_name) => {
				const grid = me.frm.get_field("items").grid;
				const idx = (me.frm.doc.items || []).findIndex((d) => d.name === row_name);
				if (idx !== -1 && grid.grid_rows[idx]) grid.grid_rows[idx].remove();
			});

			return this.frm.call({'''
FIX1_TAIL_OLD = '''			});
			return this.frm.call({'''

FIX2_HELPER_NEW = '''	drop_stale_pricing_rule_details() {
		// Pricing Rule Detail rows must follow the item rows: a deleted item, or an item
		// whose rule was removed, must not leave a `rule_applied` row behind (orphan rows
		// keep the indicator green on a row that carries no rule anymore).
		const doc = this.frm.doc;
		if (!Array.isArray(doc.pricing_rules)) return;

		const applied_rules = (row) =>
			String(row.pricing_rules || "")
				.split(",")
				.map((d) => d.trim())
				.filter(Boolean);

		doc.pricing_rules = doc.pricing_rules.filter((detail) => {
			const row = (doc.items || []).find((d) => d.name === detail.child_docname);
			return row && applied_rules(row).includes(detail.pricing_rule);
		});

		if (this.frm.refresh_field) this.frm.refresh_field("pricing_rules");
	}

	remove_pricing_rule(item, removed_pricing_rule, row_name) {'''
FIX2_HELPER_OLD = '''	remove_pricing_rule(item, removed_pricing_rule, row_name) {'''


def revert_fix1(s):
    assert FIX1_NEW in s and FIX1_TAIL_NEW in s, "fix 1 not found — source already reverted?"
    s = s.replace(FIX1_NEW, FIX1_OLD, 1)
    return s.replace(FIX1_TAIL_NEW, FIX1_TAIL_OLD, 1)


def revert_fix2(s):
    assert FIX2_HELPER_NEW in s, "fix 2 not found — source already reverted?"
    s = s.replace(FIX2_HELPER_NEW, FIX2_HELPER_OLD, 1)
    s = s.replace('''		}

		this.drop_stale_pricing_rule_details();
	}''', '''		}
	}''', 1)
    s = s.replace('''		this.apply_rule_on_other_items(items_rule_dict);
		this.drop_stale_pricing_rule_details();
		this.calculate_taxes_and_totals();''', '''		this.apply_rule_on_other_items(items_rule_dict);
		this.calculate_taxes_and_totals();''', 1)
    assert "drop_stale_pricing_rule_details" not in s
    return s


def build(name, text, base):
    root = os.path.join(base, name)
    for rel in ("erpnext/public/js/controllers", "erpnext/public/js/utils"):
        os.makedirs(os.path.join(root, rel), exist_ok=True)
    with open(os.path.join(root, "erpnext/public/js/controllers/transaction.js"), "w") as fh:
        fh.write(text)
    for rel in (
        "erpnext/public/js/controllers/taxes_and_totals.js",
        "erpnext/public/js/controllers/buying.js",
        "erpnext/public/js/utils/sales_common.js",
    ):
        os.symlink(os.path.join(ROOT, rel), os.path.join(root, rel))
    return root


def run(root, label):
    print("\n=== red control: %s ===" % label)
    proc = subprocess.run([os.environ.get("NODE", "node"), TEST, root], capture_output=True, text=True)
    tail = [ln for ln in proc.stdout.splitlines() if ln.strip()]
    print("\n".join(tail[-14:]))
    return proc.returncode


def main():
    patched = open(SRC).read()
    base = tempfile.mkdtemp(prefix="pricing-lifecycle-rc-")
    try:
        run(build("baseline", patched, base), "no fix reverted (expect ALL GREEN)")
        rc1 = run(build("nofix-d", revert_fix1(patched), base), "free-item collection reverted (expect D red)")
        rc2 = run(build("nofix-ce", revert_fix2(patched), base), "stale detail rows reverted (expect C+E red)")
        rc3 = run(build("nofix-all", revert_fix2(revert_fix1(patched)), base), "upstream baseline (expect C+D+E red)")
        ok = rc1 == 1 and rc2 == 1 and rc3 == 1
        print("\n" + ("RED CONTROLS OK" if ok else "RED CONTROLS FAILED"))
        return 0 if ok else 1
    finally:
        shutil.rmtree(base, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
