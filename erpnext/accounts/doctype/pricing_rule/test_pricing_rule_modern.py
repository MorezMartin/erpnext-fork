# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt


from unittest.mock import patch

import frappe
from frappe.utils import today

from erpnext.accounts.doctype.pricing_rule import utils
from erpnext.accounts.doctype.pricing_rule.test_pricing_rule import (
	make_pricing_rule,
	setup_pricing_rule_data,
)
from erpnext.accounts.doctype.pricing_rule.utils import (
	MultiplePricingRuleConflict,
	get_pricing_rule_resolution,
	get_pricing_rules,
)
from erpnext.tests.utils import ERPNextTestSuite

MODERN = {"rule_resolution": "Modern"}
LEGACY = {"rule_resolution": "Legacy"}


class TestPricingRuleModernResolution(ERPNextTestSuite):
	"""Modern pricing rule resolution, enabled only through `Pricing Rule Settings`."""

	def setUp(self):
		setup_pricing_rule_data()
		self.created_rules = []

		if not frappe.db.exists("Sales Partner", "_Test Sales Partner"):
			frappe.get_doc(
				{
					"doctype": "Sales Partner",
					"partner_name": "_Test Sales Partner",
					"territory": "All Territories",
					"commission_rate": 0,
				}
			).insert(ignore_permissions=True)

	def tearDown(self):
		for name in self.created_rules:
			frappe.delete_doc("Pricing Rule", name, force=True, ignore_permissions=True)

	def make_rule(self, **args):
		args.setdefault("apply_on", "Item Code")
		args.setdefault("item_code", "_Test Item")
		args.setdefault("selling", 1)
		rule = make_pricing_rule(**args)
		self.created_rules.append(rule.name)
		return rule

	def get_args(self, **args):
		values = frappe._dict(
			doctype="Sales Order",
			transaction_type="selling",
			company="_Test Company",
			item_code="_Test Item",
			price_list="_Test Price List",
			currency="INR",
			qty=1,
			stock_qty=1,
			price_list_rate=100,
			transaction_date=today(),
			customer="_Test Customer",
			for_shopping_cart=0,
		)
		values.update(args)
		return values

	def rule_names(self, rules, **args):
		return [rule.get("name") for rule in get_pricing_rules(self.get_args(**args)) or []]

	def test_default_resolution_is_legacy(self):
		"""Contract: without an explicit setting, the historical behaviour stays in charge."""
		self.assertEqual(get_pricing_rule_resolution(), "Legacy")

	def test_partner_rule_wins_in_modern_and_generic_wins_in_legacy(self):
		"""① generic rule with a high priority vs partner rule with a low priority, same line."""
		self.make_rule(title="_Test Modern Generic", priority=10, discount_percentage=5)
		self.make_rule(
			title="_Test Modern Partner",
			priority=5,
			discount_percentage=8,
			applicable_for="Sales Partner",
			sales_partner="_Test Sales Partner",
		)

		with self.change_settings("Pricing Rule Settings", LEGACY):
			self.assertEqual(self.rule_names(sales_partner="_Test Sales Partner"), ["_Test Modern Generic"])

		with self.change_settings("Pricing Rule Settings", MODERN):
			self.assertEqual(self.rule_names(sales_partner="_Test Sales Partner"), ["_Test Modern Partner"])

	def test_coupon_rule_without_coupon_is_discarded(self):
		"""② a coupon rule without a coupon on the document cannot block a customer rule."""
		coupon_rule = self.make_rule(
			title="_Test Modern Coupon",
			priority=20,
			coupon_code_based=1,
			discount_percentage=15,
			applicable_for="Customer",
			customer="_Test Customer",
		)
		customer_rule = self.make_rule(
			title="_Test Modern Customer",
			priority=1,
			discount_percentage=4,
			applicable_for="Customer",
			customer="_Test Customer",
		)
		coupon = (
			frappe.get_doc(
				{
					"doctype": "Coupon Code",
					"coupon_name": "_Test Modern Coupon Code",
					"coupon_type": "Promotional",
					"customer": "_Test Customer",
					"pricing_rule": coupon_rule.name,
				}
			)
			.insert(ignore_permissions=True)
			.name
		)
		self.addCleanup(frappe.delete_doc, "Coupon Code", coupon, force=True, ignore_permissions=True)

		with self.change_settings("Pricing Rule Settings", MODERN):
			self.assertEqual(self.rule_names(), [customer_rule.name])

			# with the coupon on the document, the coupon rule is a candidate again
			self.assertIn(coupon_rule.name, self.rule_names(coupon_code=coupon))

	def test_priority_chain_stacks_flagged_rules(self):
		"""③ priority 10 + 5 + 1, the first two allow stacking: all three apply, in that order."""
		first = self.make_rule(
			title="_Test Modern Chain 10", priority=10, apply_multiple_pricing_rules=1, discount_percentage=5
		)
		second = self.make_rule(
			title="_Test Modern Chain 5", priority=5, apply_multiple_pricing_rules=1, discount_percentage=10
		)
		third = self.make_rule(title="_Test Modern Chain 1", priority=1, discount_percentage=20)

		with self.change_settings("Pricing Rule Settings", MODERN):
			self.assertEqual(self.rule_names(), [first.name, second.name, third.name])

	def test_priority_chain_stops_on_first_unflagged_rule(self):
		"""③ a rule without the flag closes the chain: the priority 1 rule is never applied."""
		first = self.make_rule(
			title="_Test Modern Stop 10", priority=10, apply_multiple_pricing_rules=1, discount_percentage=5
		)
		second = self.make_rule(title="_Test Modern Stop 5", priority=5, discount_percentage=10)
		self.make_rule(title="_Test Modern Stop 1", priority=1, discount_percentage=20)

		with self.change_settings("Pricing Rule Settings", MODERN):
			self.assertEqual(self.rule_names(), [first.name, second.name])

	def test_rate_rule_closes_the_chain(self):
		"""④ a Rate rule closes the chain even when it allows multiple pricing rules."""
		rate_rule = self.make_rule(
			title="_Test Modern Rate",
			priority=10,
			rate_or_discount="Rate",
			rate=90,
			apply_multiple_pricing_rules=1,
		)
		self.make_rule(
			title="_Test Modern Rate Next", priority=5, apply_multiple_pricing_rules=1, discount_percentage=10
		)

		with self.change_settings("Pricing Rule Settings", MODERN):
			self.assertEqual(self.rule_names(), [rate_rule.name])

	def test_tie_raises_conflict_with_a_reason_per_rule(self):
		"""⑤ undecidable tie: MultiplePricingRuleConflict naming every discarded rule."""
		first = self.make_rule(
			title="_Test Modern Tie A",
			priority=10,
			discount_percentage=5,
			applicable_for="Customer",
			customer="_Test Customer",
		)
		second = self.make_rule(
			title="_Test Modern Tie B",
			priority=10,
			discount_percentage=7,
			applicable_for="Customer",
			customer="_Test Customer",
		)

		with self.change_settings("Pricing Rule Settings", MODERN):
			with self.assertRaises(MultiplePricingRuleConflict) as context:
				get_pricing_rules(self.get_args())

		message = str(context.exception)
		self.assertIn(first.name, message)
		self.assertIn(second.name, message)
		self.assertIn("same priority", message)

	def test_priority_mixing_flagged_and_unflagged_closes_the_chain(self):
		"""③ a priority holding an unflagged rule closes the chain after that level."""
		first = self.make_rule(
			title="_Test Modern Mix A",
			priority=10,
			discount_percentage=5,
			apply_multiple_pricing_rules=1,
		)
		second = self.make_rule(title="_Test Modern Mix B", priority=10, discount_percentage=10)
		lower = self.make_rule(
			title="_Test Modern Mix C",
			priority=5,
			discount_percentage=20,
			apply_multiple_pricing_rules=1,
		)

		with self.change_settings("Pricing Rule Settings", MODERN):
			names = self.rule_names()

		# one rule per priority joins the chain, and the level closes: priority 5 stays out
		self.assertEqual(len(names), 1, names)
		self.assertIn(names[0], (first.name, second.name))
		self.assertNotIn(lower.name, names)

	def test_conflict_lists_flagged_rule_of_the_same_priority(self):
		"""① the conflict names every rule tied at that priority, flagged rules included."""
		tied = [
			self.make_rule(
				title=f"_Test Modern Tie Flagged {index}",
				priority=10,
				discount_percentage=5 + index,
				applicable_for="Customer",
				customer="_Test Customer",
			)
			for index in range(2)
		]
		flagged = self.make_rule(
			title="_Test Modern Tie Flagged Allowed",
			priority=10,
			discount_percentage=12,
			apply_multiple_pricing_rules=1,
			applicable_for="Customer",
			customer="_Test Customer",
		)

		with self.change_settings("Pricing Rule Settings", MODERN):
			with self.assertRaises(MultiplePricingRuleConflict) as context:
				get_pricing_rules(self.get_args())

		message = str(context.exception)
		for rule in [*tied, flagged]:
			self.assertIn(rule.name, message)
		self.assertIn("allows multiple pricing rules", message)

	def test_no_enabled_rule_returns_none(self):
		"""⑨ without an enabled rule both modes return None, not an empty list."""
		with patch.object(utils, "has_enabled_pricing_rules", return_value=False):
			self.assertIsNone(utils.get_pricing_rules_legacy(self.get_args()))
			self.assertIsNone(utils.get_pricing_rules_modern(self.get_args()))

	def test_has_priority_is_ignored_in_modern(self):
		"""has_priority does not gate the modern selection, the priority chain does."""
		self.make_rule(title="_Test Modern Has Priority", priority=1, has_priority=1, discount_percentage=5)
		winner = self.make_rule(title="_Test Modern No Priority", priority=10, discount_percentage=9)

		with self.change_settings("Pricing Rule Settings", MODERN):
			self.assertEqual(self.rule_names(), [winner.name])
