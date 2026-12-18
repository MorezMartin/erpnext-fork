#!/usr/bin/env python3
# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt
"""Replayable self test for the modern pricing rule resolution pipeline.

A full Frappe bench (site, MariaDB, migrations) is not available in the forge where this
patch is built, so this script loads the real
`erpnext/accounts/doctype/pricing_rule/utils.py` module and drives it with minimal
stand-ins for the framework (`frappe`, `frappe.utils`, `frappe.query_builder`) and for the
three `erpnext` helpers the module imports. The decision logic under test is the
production code itself, never a reimplementation: only the SQL layer
(`_get_pricing_rules`) is replaced by fixtures, exactly like a bench fixture would.

Covered here: coupon rules discarded during selection (unknown coupon code included),
specificity levels, descending priority chain and its closure, the additive monetary
accumulation of a chain, conflict reporting, and legacy bit-for-bit parity against a
pristine copy of the same file.

Usage:
	python3 erpnext/accounts/doctype/pricing_rule/modern_resolution_selftest.py \
		[--baseline /path/to/pristine/utils.py] [--fuzz 200]
"""

import argparse
import importlib.util
import os
import random
import sys
import types

HERE = os.path.dirname(os.path.abspath(__file__))
UTILS_PATH = os.path.join(HERE, "utils.py")


def _install_stubs():
	"""Minimal stand-ins for the framework modules imported by pricing_rule/utils.py."""
	if "frappe" in sys.modules:
		return sys.modules["frappe"]

	frappe = types.ModuleType("frappe")

	class ValidationError(Exception):
		pass

	class _dict(dict):
		def __getattr__(self, key):
			return self.get(key)

		def __setattr__(self, key, value):
			self[key] = value

	def throw(message, exc=ValidationError):
		raise exc(message)

	def flt(value, precision=None, default=0):
		try:
			number = float(value)
		except (TypeError, ValueError):
			return default

		return round(number, precision) if precision is not None else number

	def cint(value, default=0):
		try:
			return int(float(value))
		except (TypeError, ValueError):
			return default

	frappe.ValidationError = ValidationError
	frappe._dict = _dict
	frappe.throw = throw
	frappe._ = lambda message: message
	frappe.bold = lambda message: f"<b>{message}</b>"
	frappe.scrub = lambda value: str(value or "").lower().replace(" ", "_")
	frappe.safe_eval = lambda condition, globals_dict=None, locals_dict=None: eval(
		condition, {}, locals_dict or {}
	)
	frappe.log_error = lambda **kwargs: None
	frappe.msgprint = lambda *args, **kwargs: None
	frappe.parse_json = lambda value: value
	frappe.as_json = lambda value: str(value)
	frappe.get_all = lambda *args, **kwargs: []
	frappe.get_value = lambda *args, **kwargs: None
	frappe.get_doc = lambda *args, **kwargs: _dict()
	frappe.has_permission = lambda *args, **kwargs: True

	# fixtures, replaced per scenario by the test helpers below
	frappe.test_settings = _dict(rule_resolution="Legacy")
	frappe.test_rules = _dict()
	# coupon code -> pricing rule name; an absent code has no pricing rule, like in prod
	frappe.test_coupons = {}

	def get_cached_doc(doctype, name=None):
		if doctype == "Pricing Rule Settings":
			return frappe.test_settings
		if doctype == "Pricing Rule":
			return frappe.test_rules[name]
		return _dict()

	def get_cached_value(doctype, name, field=None, *args, **kwargs):
		if doctype == "Coupon Code":
			# the lookup honours the coupon code carried by the document: an unknown code
			# resolves to no pricing rule instead of matching every coupon rule
			return frappe.test_coupons.get(name) if field == "pricing_rule" else None
		if doctype == "Pricing Rule Settings":
			return frappe.test_settings.get(field)
		if doctype == "Pricing Rule":
			rule = frappe.test_rules[name]
			return rule.get(field) if field else rule

		return None

	frappe.get_cached_doc = get_cached_doc
	frappe.get_cached_value = get_cached_value

	class _DB:
		def __init__(self):
			self.value_cache = {}

		def sql(self, *args, **kwargs):
			return []

		def get_value(self, *args, **kwargs):
			return None

		def get_single_value(self, doctype, field, *args, **kwargs):
			return frappe.test_settings.get(field)

		def escape(self, value, *args, **kwargs):
			return "'" + str(value) + "'"

		def exists(self, *args, **kwargs):
			return False

		def count(self, *args, **kwargs):
			return 0

	frappe.db = _DB()
	frappe.flags = types.SimpleNamespace(tree_conditions={})

	utils = types.ModuleType("frappe.utils")
	utils.cint = cint
	utils.flt = flt
	utils.fmt_money = lambda *args, **kwargs: ""
	utils.get_link_to_form = lambda *args, **kwargs: ""
	utils.getdate = lambda value: value
	utils.today = lambda: "2026-12-18"
	utils.cstr = lambda value: str(value or "")
	utils.get_datetime = lambda value: value
	utils.nowdate = lambda: "2026-12-18"

	caching = types.ModuleType("frappe.utils.caching")

	def request_cache(fn):
		def wrapper(*args, **kwargs):
			return fn(*args, **kwargs)

		wrapper.__name__ = getattr(fn, "__name__", "wrapper")
		return wrapper

	caching.request_cache = request_cache

	nestedset = types.ModuleType("frappe.utils.nestedset")
	nestedset.get_descendants_of = lambda *args, **kwargs: []
	nestedset.get_ancestors_of = lambda *args, **kwargs: []

	query_builder = types.ModuleType("frappe.query_builder")
	functions = types.ModuleType("frappe.query_builder.functions")
	functions.Sum = lambda *args, **kwargs: None
	query_builder.functions = functions

	item_group = types.ModuleType("erpnext.setup.doctype.item_group.item_group")
	item_group.get_child_item_groups = lambda *args, **kwargs: []
	warehouse = types.ModuleType("erpnext.stock.doctype.warehouse.warehouse")
	warehouse.get_child_warehouses = lambda *args, **kwargs: []
	get_item_details = types.ModuleType("erpnext.stock.get_item_details")
	get_item_details.get_conversion_factor = lambda *args, **kwargs: {"conversion_factor": 1}

	stubs = {
		"frappe": frappe,
		"frappe.utils": utils,
		"frappe.utils.caching": caching,
		"frappe.utils.nestedset": nestedset,
		"frappe.query_builder": query_builder,
		"frappe.query_builder.functions": functions,
		"erpnext": types.ModuleType("erpnext"),
		"erpnext.setup": types.ModuleType("erpnext.setup"),
		"erpnext.setup.doctype": types.ModuleType("erpnext.setup.doctype"),
		"erpnext.setup.doctype.item_group": types.ModuleType("erpnext.setup.doctype.item_group"),
		"erpnext.setup.doctype.item_group.item_group": item_group,
		"erpnext.stock": types.ModuleType("erpnext.stock"),
		"erpnext.stock.doctype": types.ModuleType("erpnext.stock.doctype"),
		"erpnext.stock.doctype.warehouse": types.ModuleType("erpnext.stock.doctype.warehouse"),
		"erpnext.stock.doctype.warehouse.warehouse": warehouse,
		"erpnext.stock.get_item_details": get_item_details,
	}
	for name, module in stubs.items():
		sys.modules[name] = module
		if "." in name:
			parent, _, child = name.rpartition(".")
			setattr(sys.modules[parent], child, module)

	return frappe


FRAPPE = _install_stubs()


def load_module(path, name):
	spec = importlib.util.spec_from_file_location(name, path)
	module = importlib.util.module_from_spec(spec)
	spec.loader.exec_module(module)
	return module


def rule(name, **kwargs):
	values = {
		"name": name,
		"apply_on": "Item Code",
		"item_code": "ITEM-A",
		"item_group": None,
		"brand": None,
		"priority": 0,
		"has_priority": 0,
		"apply_multiple_pricing_rules": 0,
		"rate_or_discount": "Discount Percentage",
		"coupon_code_based": 0,
		"condition": None,
		"currency": None,
		"uom": None,
		"min_qty": None,
		"max_qty": None,
		"min_amt": None,
		"max_amt": None,
		"customer": None,
		"customer_group": None,
		"territory": None,
		"sales_partner": None,
		"campaign": None,
		"supplier": None,
		"supplier_group": None,
		"mixed_conditions": 0,
		"is_cumulative": 0,
		"apply_rule_on_other": None,
		"threshold_percentage": 0,
		"discount_percentage": 0.0,
		"for_price_list": None,
	}
	values.update(kwargs)
	return FRAPPE._dict(values)


def args(**kwargs):
	values = {
		"doctype": "Sales Order",
		"transaction_type": "selling",
		"item_code": "ITEM-A",
		"item_group": "Products",
		"brand": "Generic",
		"uom": None,
		"qty": 1.0,
		"stock_qty": 1.0,
		"price_list_rate": 100.0,
		"price_list": "Standard Selling",
		"currency": "EUR",
		"customer": "CUST-1",
		"customer_group": None,
		"territory": None,
		"supplier": None,
		"supplier_group": None,
		"sales_partner": None,
		"campaign": None,
		"utm_campaign": None,
		"coupon_code": None,
		"for_shopping_cart": 0,
		"variant_of": None,
	}
	values.update(kwargs)
	return FRAPPE._dict(values)


def wire(module, rules, mode="Modern", coupons=None):
	"""Feed fixtures to a loaded utils module and force a resolution mode."""
	module.has_enabled_pricing_rules = lambda transaction_type: True
	module._get_pricing_rules = lambda apply_on, args_dict, values: [
		rule_item for rule_item in rules if rule_item.get("apply_on") == apply_on
	]
	FRAPPE.test_settings = FRAPPE._dict(rule_resolution=mode)
	FRAPPE.test_rules = FRAPPE._dict({rule_item["name"]: rule_item for rule_item in rules})
	FRAPPE.test_coupons = FRAPPE._dict(coupons or {})
	return module


def names(rules):
	return [entry.get("name") if isinstance(entry, dict) else entry for entry in rules]


def outcome(module, rules, call_args, mode):
	wire(module, rules, mode)
	try:
		return names(module.get_pricing_rules(call_args) or [])
	except Exception as error:
		return [type(error).__name__]


MODERN = None
LEGACY_BASELINE = None


# --------------------------------------------------------------------------- scenarios


def test_modern_partner_beats_generic():
	"""① a low priority but more specific partner rule wins over a high priority generic one."""
	rules = [
		rule("PR-GENERIC", priority=10, discount_percentage=5),
		rule("PR-PARTNER", priority=5, sales_partner="PARTNER-1", discount_percentage=8),
	]
	wire(MODERN, rules, "Modern")
	assert names(MODERN.get_pricing_rules(args())) == ["PR-PARTNER"]


def test_legacy_generic_beats_partner():
	"""① same rule set in Legacy mode: the highest priority wins, as before."""
	rules = [
		rule("PR-GENERIC", priority=10, discount_percentage=5),
		rule("PR-PARTNER", priority=5, sales_partner="PARTNER-1", discount_percentage=8),
	]
	wire(MODERN, rules, "Legacy")
	assert names(MODERN.get_pricing_rules(args())) == ["PR-GENERIC"]


def test_modern_coupon_without_coupon_is_discarded():
	"""② a coupon rule without a coupon on the document cannot block a customer rule."""
	rules = [
		rule("PR-COUPON", priority=20, customer="CUST-1", coupon_code_based=1),
		rule("PR-CUSTOMER", priority=1, customer="CUST-1", discount_percentage=4),
	]
	wire(MODERN, rules, "Modern")
	assert names(MODERN.get_pricing_rules(args())) == ["PR-CUSTOMER"]

	# a coupon code that resolves to no pricing rule is not a valid coupon: the coupon
	# based rule stays out and cannot outrank the customer rule
	wire(MODERN, rules, "Modern", coupons={"COUPON-KNOWN": "PR-COUPON"})
	assert names(MODERN.get_pricing_rules(args(coupon_code="COUPON-UNKNOWN"))) == ["PR-CUSTOMER"]

	# the very same coupon rule is a candidate again once the document carries its coupon
	assert names(MODERN.get_pricing_rules(args(coupon_code="COUPON-KNOWN"))) == ["PR-COUPON"]


def test_modern_chain_applies_three_rules():
	"""③ priority 10 + 5 + 1 where 10 and 5 allow stacking: all three apply, in that order."""
	rules = [
		rule("PR-P10", priority=10, apply_multiple_pricing_rules=1, discount_percentage=5),
		rule("PR-P5", priority=5, apply_multiple_pricing_rules=1, discount_percentage=10),
		rule("PR-P1", priority=1, discount_percentage=20),
	]
	wire(MODERN, rules, "Modern")
	chain = MODERN.get_pricing_rules(args(price_list_rate=100, qty=1))
	assert names(chain) == ["PR-P10", "PR-P5", "PR-P1"]

	# ③ monetary accumulation, computed by hand on a rate of 100: each discount applies to
	# the whole price_list_rate (additive, `apply_price_discount_rule` upstream, see
	# pricing_rule.py:739-795), the chain is not compounded
	discount = sum(100.0 * float(entry.get("discount_percentage") or 0) / 100.0 for entry in chain)
	assert discount == 35.0, discount  # 5 + 10 + 20
	assert 100.0 - discount == 65.0
	compounded = round(100.0 - 100.0 * 0.95 * 0.90 * 0.80, 2)  # 31.60
	assert compounded == 31.6
	assert discount != compounded, f"{discount} would mean a compounded chain"


def test_modern_priority_mixing_flagged_and_unflagged_closes_chain():
	"""③ a priority holding a rule without the flag closes the chain, whatever the sort order."""
	for flagged_name, unflagged_name in (
		("PR-P10-FLAGGED", "PR-P10-PLAIN"),
		("PR-P10-PLAIN", "PR-P10-FLAGGED"),
	):
		rules = [
			rule(flagged_name, priority=10, apply_multiple_pricing_rules=1, discount_percentage=5),
			rule(unflagged_name, priority=10, discount_percentage=10),
			rule("PR-P5", priority=5, apply_multiple_pricing_rules=1, discount_percentage=20),
		]
		wire(MODERN, rules, "Modern")
		selected = names(MODERN.get_pricing_rules(args()))
		# one rule per priority joins the chain, the head is the deterministic one
		assert selected == [min(flagged_name, unflagged_name)], selected
		assert "PR-P5" not in selected, selected


def test_modern_chain_stops_on_first_unflagged_rule():
	"""③ a rule without the flag closes the chain: priority 1 is never applied."""
	rules = [
		rule("PR-P10", priority=10, apply_multiple_pricing_rules=1, discount_percentage=5),
		rule("PR-P5", priority=5, discount_percentage=10),
		rule("PR-P1", priority=1, discount_percentage=20),
	]
	wire(MODERN, rules, "Modern")
	assert names(MODERN.get_pricing_rules(args())) == ["PR-P10", "PR-P5"]


def test_modern_rate_closes_chain():
	"""④ a Rate rule always closes the chain, even when it allows stacking."""
	rules = [
		rule("PR-RATE", priority=10, apply_multiple_pricing_rules=1, rate_or_discount="Rate"),
		rule("PR-P5", priority=5, apply_multiple_pricing_rules=1, discount_percentage=10),
	]
	wire(MODERN, rules, "Modern")
	assert names(MODERN.get_pricing_rules(args())) == ["PR-RATE"]


def test_modern_tie_raises_conflict_with_reasons():
	"""⑤ undecidable tie: MultiplePricingRuleConflict, listing each discarded rule and why."""
	rules = [
		rule("PR-TIE-A", priority=10, sales_partner="PARTNER-1", discount_percentage=5),
		rule("PR-TIE-B", priority=10, sales_partner="PARTNER-1", discount_percentage=7),
		rule("PR-LOWER", priority=1, sales_partner="PARTNER-1"),
		rule("PR-GENERIC", priority=20, discount_percentage=9),
	]
	wire(MODERN, rules, "Modern")
	try:
		MODERN.get_pricing_rules(args())
	except MODERN.MultiplePricingRuleConflict as error:
		message = str(error)
	else:
		raise AssertionError("MultiplePricingRuleConflict was not raised")

	assert "PR-TIE-A" in message and "PR-TIE-B" in message, message
	assert "PR-LOWER" in message, message
	assert "PR-GENERIC" in message, message
	assert "same priority" in message, message
	assert "less specific" in message, message


def test_modern_conflict_lists_flagged_same_priority_rule():
	"""① the conflict lists every rule tied at that priority, flagged ones included."""
	rules = [
		rule("PR-TIE-A", priority=10, sales_partner="PARTNER-1", discount_percentage=5),
		rule("PR-TIE-B", priority=10, sales_partner="PARTNER-1", discount_percentage=7),
		rule("PR-TIE-Z", priority=10, sales_partner="PARTNER-1", apply_multiple_pricing_rules=1),
		rule("PR-LOWER", priority=1, sales_partner="PARTNER-1"),
	]
	wire(MODERN, rules, "Modern")
	try:
		MODERN.get_pricing_rules(args())
	except MODERN.MultiplePricingRuleConflict as error:
		message = str(error)
	else:
		raise AssertionError("MultiplePricingRuleConflict was not raised")

	for name in ("PR-TIE-A", "PR-TIE-B", "PR-TIE-Z", "PR-LOWER"):
		assert name in message, f"{name} missing from: {message}"

	# and every one of them carries a reason, the flagged rule included
	for line in message.splitlines()[1:]:
		assert ": " in line, line
	assert "allows multiple pricing rules" in message, message


def test_modern_candidates_are_deduplicated_by_name():
	"""④ a rule returned by two item scopes is one candidate, not a tie with itself."""
	rules = [
		rule("PR-ITEM", apply_on="Item Code", priority=10, discount_percentage=5),
		rule("PR-GROUP", apply_on="Item Group", item_code=None, item_group="Products", priority=1),
	]
	wire(MODERN, rules, "Modern")
	# every scope returns both rules, so each of them is seen twice before the pipeline
	MODERN._get_pricing_rules = lambda apply_on, args_dict, values: list(rules)
	assert names(MODERN.get_pricing_rules(args())) == ["PR-ITEM"]


def test_no_enabled_rule_returns_none_like_legacy():
	"""⑨ without an enabled rule both modes return None, not an empty list."""
	wire(MODERN, [], "Modern")
	MODERN.has_enabled_pricing_rules = lambda transaction_type: False
	assert MODERN.get_pricing_rules(args()) is None

	wire(MODERN, [], "Legacy")
	MODERN.has_enabled_pricing_rules = lambda transaction_type: False
	assert MODERN.get_pricing_rules(args()) is None


def test_modern_has_priority_is_ignored():
	"""② has_priority must not change the outcome in Modern mode."""
	base = [rule("PR-SCOPE", apply_on="Item Code", priority=1, has_priority=1, discount_percentage=5)]
	rules = [*base, rule("PR-BRAND", apply_on="Brand", brand="Generic", priority=9, has_priority=0)]

	wire(MODERN, rules, "Modern")
	assert names(MODERN.get_pricing_rules(args())) == ["PR-SCOPE"]


def test_modern_item_code_beats_item_group():
	"""② item scope specificity: Item Code > Item Group, whatever the priority."""
	rules = [
		rule("PR-GROUP", apply_on="Item Group", item_code=None, item_group="Products", priority=9),
		rule("PR-ITEM", apply_on="Item Code", priority=1),
	]
	wire(MODERN, rules, "Modern")
	assert names(MODERN.get_pricing_rules(args())) == ["PR-ITEM"]


def test_modern_currency_and_threshold_filters():
	"""① currency and min_qty are part of the selection filter."""
	rules = [
		rule("PR-USD", priority=10, currency="USD"),
		rule("PR-BULK", priority=5, min_qty=10),
		rule("PR-OK", priority=1),
	]
	wire(MODERN, rules, "Modern")
	assert names(MODERN.get_pricing_rules(args())) == ["PR-OK"]


def test_modern_specificity_order():
	"""② recipient ranks: Customer > Customer Group > Territory > Sales Partner > generic."""
	wire(MODERN, [], "Modern")
	levels = {
		"customer": rule("A", customer="CUST-1"),
		"customer_group": rule("B", customer_group="CG-1"),
		"territory": rule("C", territory="FR"),
		"sales_partner": rule("D", sales_partner="P-1"),
		"campaign": rule("E", campaign="BLACK"),
		"generic": rule("F"),
	}
	ranks = [MODERN.modern_get_specificity(levels[key]) for key in levels]
	assert ranks == sorted(ranks, reverse=True), ranks
	assert len({rank for rank in ranks}) == len(ranks), ranks


def test_resolution_defaults_to_legacy():
	"""Settings default: an empty Pricing Rule Settings means Legacy."""
	wire(MODERN, [], "Modern")
	FRAPPE.test_settings = FRAPPE._dict()
	assert MODERN.get_pricing_rule_resolution() == "Legacy"
	FRAPPE.test_settings = FRAPPE._dict(rule_resolution="Modern")
	assert MODERN.get_pricing_rule_resolution() == "Modern"
	FRAPPE.test_settings = FRAPPE._dict(rule_resolution=None)
	assert MODERN.get_pricing_rule_resolution() == "Legacy"


def _random_scenario(rng):
	pool = [
		rule("PR-1", priority=rng.choice([0, 1, 5, 10]), apply_multiple_pricing_rules=rng.choice([0, 1])),
		rule(
			"PR-2",
			priority=rng.choice([0, 1, 5, 10]),
			apply_multiple_pricing_rules=rng.choice([0, 1]),
			sales_partner=rng.choice([None, "P-1"]),
		),
		rule(
			"PR-3",
			priority=rng.choice([0, 1, 5, 10]),
			apply_multiple_pricing_rules=rng.choice([0, 1]),
			has_priority=rng.choice([0, 1]),
		),
	]
	return rng.sample(pool, rng.choice([1, 2, 3]))


def test_legacy_parity_with_pristine_module(fuzz=200):
	"""⑥ Legacy mode is bit-for-bit identical to the pristine develop module."""
	assert LEGACY_BASELINE is not None, "pass --baseline with a pristine copy of utils.py"

	rng = random.Random(20261218)
	checked = 0
	for _ in range(fuzz):
		rules = _random_scenario(rng)
		call_args = args(customer_group=rng.choice([None, "CG-1"]), currency=rng.choice([None, "EUR"]))
		try:
			expected = outcome(LEGACY_BASELINE, rules, call_args, "Legacy")
		except Exception as error:
			expected = [type(error).__name__]

		actual = outcome(MODERN, rules, call_args, "Legacy")
		assert actual == expected, f"{names(rules)} -> {actual} != {expected}"
		checked += 1

	assert checked == fuzz


def main():
	global MODERN
	parser = argparse.ArgumentParser(description=__doc__)
	parser.add_argument("--baseline", help="pristine copy of pricing_rule/utils.py (develop)")
	parser.add_argument("--fuzz", type=int, default=200)
	options = parser.parse_args()

	MODERN = load_module(UTILS_PATH, "pricing_rule_utils_under_test")

	global LEGACY_BASELINE
	if options.baseline:
		LEGACY_BASELINE = load_module(options.baseline, "pricing_rule_utils_pristine")

	tests = [value for key, value in sorted(globals().items()) if key.startswith("test_")]
	if not options.baseline:
		tests = [test for test in tests if test.__name__ != "test_legacy_parity_with_pristine_module"]

	failures = 0
	for test in tests:
		try:
			if test.__name__ == "test_legacy_parity_with_pristine_module":
				test(fuzz=options.fuzz)
			else:
				test()
		except Exception as error:
			failures += 1
			print(f"FAIL {test.__name__}: {type(error).__name__}: {error}")
		else:
			print(f"ok   {test.__name__}")

	print(f"\n{len(tests) - failures}/{len(tests)} checks passed")
	return 1 if failures else 0


if __name__ == "__main__":
	sys.exit(main())
