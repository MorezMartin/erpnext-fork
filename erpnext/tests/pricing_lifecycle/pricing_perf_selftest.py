#!/usr/bin/env python3
# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt
"""Server-side pricing resolution counters (P3 — pricing-perf).

A full bench is not available in the forge, so this replays the server side of a
multi-row refresh: the real `pricing_rule/utils.py` is loaded with the same framework
stubs as `modern_resolution_selftest.py`, only `frappe.db.sql` is replaced by a fixture
table (candidate selection per apply_on level). What is measured is not the decision,
it is the cost of taking it:

    * SQL calls issued to collect candidates — one per (item_code, uom, party context)
      after the patch, one per (row × apply_on level) before it;
    * `doc.as_dict()` calls — one per document after the patch, one per (row ×
      conditioned rule) before it.

Correctness is not assumed: the selected rules of every row are compared against the
same run on the baseline module, so a cache that changes an answer fails here.

Usage:
    python3 pricing_perf_selftest.py [--source utils.py] [--baseline utils.py] [--rows 12]
"""

import argparse
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
# the framework stubs and the module loader live with the modern resolution self test
PRICING_RULE_DIR = os.path.abspath(os.path.join(HERE, "..", "..", "accounts", "doctype", "pricing_rule"))
sys.path.insert(0, PRICING_RULE_DIR)
sys.path.insert(0, HERE)

import modern_resolution_selftest as selftest  # noqa: E402

FRAPPE = selftest.FRAPPE
FRAPPE.local = FRAPPE._dict()

COUNTS = {"sql": 0, "as_dict": 0}

# Fixture table: what `_get_pricing_rules` would find in the database.
# Two rules carry a condition, so the condition path is exercised as well.
FIXTURE_RULES = [
	{"name": "R-ITEM-A-10", "apply_on": "Item Code", "item_code": "A", "priority": 5,
	 "rate_or_discount": "Discount Percentage", "discount_percentage": 10, "condition": "customer == 'CUST-1'"},
	{"name": "R-ITEM-A-COND", "apply_on": "Item Code", "item_code": "A", "priority": 3,
	 "rate_or_discount": "Discount Percentage", "discount_percentage": 8,
	 "condition": "territory == 'North'"},
	{"name": "R-ITEM-B-20", "apply_on": "Item Code", "item_code": "B", "priority": 6,
	 "rate_or_discount": "Discount Percentage", "discount_percentage": 20, "condition": "customer == 'CUST-1'"},
	{"name": "R-ITEM-C-15", "apply_on": "Item Code", "item_code": "C", "priority": 4,
	 "rate_or_discount": "Discount Percentage", "discount_percentage": 15},
	{"name": "R-GRP-G1-5", "apply_on": "Item Group", "item_group": "G1", "priority": 2,
	 "rate_or_discount": "Discount Percentage", "discount_percentage": 5},
	{"name": "R-GRP-G2-7", "apply_on": "Item Group", "item_group": "G2", "priority": 2,
	 "rate_or_discount": "Discount Percentage", "discount_percentage": 7},
	{"name": "R-BRAND-3", "apply_on": "Brand", "brand": "Generic", "priority": 1,
	 "rate_or_discount": "Discount Percentage", "discount_percentage": 3},
]

ITEMS = [
	{"item_code": "A", "item_group": "G1", "brand": "Generic"},
	{"item_code": "B", "item_group": "G1", "brand": "Generic"},
	{"item_code": "C", "item_group": "G2", "brand": "Generic"},
]


class CountingDoc(FRAPPE._dict):
	"""A transaction document that reports every `as_dict()` it is asked for."""

	def as_dict(self):
		COUNTS["as_dict"] += 1
		return dict(self)


def install_fixtures():
	def sql(query, values=None, **kwargs):
		COUNTS["sql"] += 1
		for apply_on in ("Item Code", "Item Group", "Brand"):
			if f"`tabPricing Rule {apply_on}`" not in query:
				continue
			field = FRAPPE.scrub(apply_on) if hasattr(FRAPPE, "scrub") else apply_on.lower().replace(" ", "_")
			scope = (values or {}).get(field)
			return [
				FRAPPE._dict(selftest.rule(r["name"], **{k: v for k, v in r.items() if k != "name"}))
				for r in FIXTURE_RULES
				if r["apply_on"] == apply_on and r.get(field) == scope
			]
		return []

	FRAPPE.db.sql = sql
	# tree lookups: a leaf group has no descendants here
	FRAPPE.db.get_value = lambda *a, **k: (0, 0)
	FRAPPE.get_all = lambda *a, **k: []
	FRAPPE.db.get_list = lambda *a, **k: []


def load(source):
	module = selftest.load_module(source, "pricing_utils_under_test")
	module.has_enabled_pricing_rules = lambda transaction_type: True
	FRAPPE.test_settings = FRAPPE._dict(rule_resolution="Modern")
	FRAPPE.test_rules = FRAPPE._dict(
		{
			r["name"]: FRAPPE._dict(
				selftest.rule(r["name"], **{k: v for k, v in r.items() if k != "name"})
			)
			for r in FIXTURE_RULES
		}
	)
	FRAPPE.test_coupon_rule = None
	return module


def reset_counts():
	COUNTS["sql"] = 0
	COUNTS["as_dict"] = 0


def reset_request_cache(module):
	if hasattr(module, "clear_pricing_rule_request_cache"):
		module.clear_pricing_rule_request_cache()
	if getattr(FRAPPE, "local", None) is not None:
		setattr(FRAPPE.local, "_pricing_rule_resolution_cache", None)


def build_doc(rows):
	items = []
	for index in range(rows):
		item = ITEMS[index % len(ITEMS)]
		items.append(
			FRAPPE._dict(
				{
					"doctype": "Sales Order Item",
					"name": f"row-{index + 1}",
					"item_code": item["item_code"],
					"item_group": item["item_group"],
					"brand": item["brand"],
					"uom": "Nos",
					"qty": 2.0,
					"stock_qty": 2.0,
					"price_list_rate": 100.0,
				}
			)
		)

	return CountingDoc(
		{
			"doctype": "Sales Order",
			"name": "SO-PERF-0001",
			"company": "C",
			"customer": "CUST-1",
			"customer_group": "All Customer Groups",
			"territory": "North",
			"currency": "EUR",
			"transaction_date": "2026-12-18",
			"posting_date": "2026-12-18",
			"selling_price_list": "Standard Selling",
			"price_list": "Standard Selling",
			"items": items,
		}
	)


def run_resolution(module, doc):
	"""Replay one `apply_pricing_rule` batch: one resolution per row, same document."""
	reset_counts()
	reset_request_cache(module)

	selected = []
	for row in doc["items"]:
		row_args = selftest.args(
			item_code=row["item_code"],
			item_group=row["item_group"],
			brand=row["brand"],
			uom=row["uom"],
			qty=row["qty"],
			stock_qty=row["stock_qty"],
			price_list_rate=row["price_list_rate"],
			price_list="Standard Selling",
			territory="North",
			transaction_date="2026-12-18",
			posting_date="2026-12-18",
			customer="CUST-1",
			name="SO-PERF-0001",
		)
		rules = module.get_pricing_rules(row_args, doc) or []
		selected.append([entry.get("name") if isinstance(entry, dict) else entry for entry in rules])

	stats = module.get_pricing_rule_request_stats() if hasattr(module, "get_pricing_rule_request_stats") else {}
	return {
		"selected": selected,
		"sql_calls": COUNTS["sql"],
		"as_dict_calls": COUNTS["as_dict"],
		"stats": stats,
	}


def distinct_candidates(doc):
	"""Candidate sets the run really needs: one per (apply_on, scope value, uom, party)."""
	keys = set()
	for row in doc["items"]:
		party = ("CUST-1", "All Customer Groups", "North", "CUST-1", "EUR", "Standard Selling")
		keys.add(("Item Code", row["item_code"], row["uom"], party))
		keys.add(("Item Group", row["item_group"], row["uom"], party))
		keys.add(("Brand", row["brand"], row["uom"], party))
	return len(keys)


def main():
	parser = argparse.ArgumentParser()
	parser.add_argument("--source", default=os.path.join(PRICING_RULE_DIR, "utils.py"))
	parser.add_argument("--baseline", default=None)
	parser.add_argument("--rows", type=int, default=12)
	options = parser.parse_args()

	install_fixtures()
	doc = build_doc(options.rows)

	patched = load(os.path.abspath(options.source))
	current = run_resolution(patched, doc)

	expected_candidates = distinct_candidates(doc)
	expected_context = 1

	checks = [
		(
			"candidates resolved once per (item_code, uom, party)",
			current["sql_calls"] <= expected_candidates,
			f"sql_calls={current['sql_calls']} expected<={expected_candidates}",
		),
		(
			"condition context built once per document",
			current["as_dict_calls"] == expected_context,
			f"as_dict_calls={current['as_dict_calls']} expected={expected_context}",
		),
	]

	print("Pricing resolution counters")
	print(f"  rows                 : {options.rows}")
	print(f"  apply_on levels      : 3")
	print(f"  distinct candidates  : {expected_candidates}")
	print(f"  sql calls            : {current['sql_calls']}")
	print(f"  doc.as_dict() calls  : {current['as_dict_calls']}")
	if current["stats"]:
		print(
			"  request stats        : "
			+ " ".join(f"{key}={value}" for key, value in sorted(current["stats"].items()))
		)

	if options.baseline:
		baseline = load(os.path.abspath(options.baseline))
		before = run_resolution(baseline, doc)
		print("")
		print("Baseline (pre-patch resolution)")
		print(f"  sql calls            : {before['sql_calls']}")
		print(f"  doc.as_dict() calls  : {before['as_dict_calls']}")
		parity = before["selected"] == current["selected"]
		checks.append(
			(
				"same rules selected as the baseline",
				parity,
				"identical" if parity else f"differs: {before['selected']} != {current['selected']}",
			)
		)
		print(f"  parity               : {'identical per row' if parity else 'DIFFERS'}")

	print("")

	failed = [c for c in checks if not c[1]]
	for name, ok, detail in checks:
		print(f"{'ok  ' if ok else 'FAIL'} {name} ({detail})")

	print("")
	print(f"{len(checks) - len(failed)}/{len(checks)} perf checks passed")
	return 1 if failed else 0


if __name__ == "__main__":
	sys.exit(main())
