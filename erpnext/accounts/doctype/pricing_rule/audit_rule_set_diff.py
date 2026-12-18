#!/usr/bin/env python3
# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt
"""Legacy vs Modern resolution on the production rule set described by the audit.

The 21 active `Pricing Rule` rows of the audited site are replayed against a handful of
representative document lines, in both resolution modes, through the real
`pricing_rule/utils.py` module (framework stand-ins come from
`modern_resolution_selftest`, which this script imports).

The SQL layer is approximated: transaction direction, price list, dates and the party /
item conditions of `get_other_conditions` are replayed by `matches()` so that both modes
see exactly the same candidates. What differs between the two columns is only the
resolution pipeline, which is the subject of this package. The 22nd audited row,
`PRLE-0015`, is an `apply_on='Transaction'` rule: it is out of scope, kept in
`TRANSACTION_RULES` and listed separately instead of being replayed.

Usage:
	python3 erpnext/accounts/doctype/pricing_rule/audit_rule_set_diff.py
"""

import os
import sys

import modern_resolution_selftest as harness

FRAPPE = harness.FRAPPE

DATE = "2026-12-12"  # Black Food Days still valid (valid_upto 15/12/2026)

# name, apply_on, target, party field, party value, priority, multi, validity, discount
AUDIT_RULES = [
	("Black Food Days", "Item Group", "Tous les Groupes d'Articles", None, None, 5, 0, None, "-10%"),
	(
		"DK HOTESSE",
		"Item Group",
		"Tous les Groupes d'Articles",
		"sales_partner",
		"DK HOTESSE",
		11,
		0,
		None,
		"marge 7%",
	),
	(
		"Le Caméléon",
		"Item Group",
		"Tous les Groupes d'Articles",
		"sales_partner",
		"Le Caméléon",
		10,
		0,
		None,
		"marge 7%",
	),
	("Matériel VB", "Item Code", "Mobilier cocktail Villa Blanche", None, None, 4, 0, None, "-100% mixed"),
	("NSE", "Item Group", "Matériel", "customer", "Nse Location", 5, 1, None, "-20%"),
	(
		"PRLE-0001",
		"Item Group",
		"Tous les Groupes d'Articles",
		"customer",
		"Dunkerque Congrés",
		1,
		1,
		None,
		"marge 15%",
	),
	(
		"PRLE-0002",
		"Item Group",
		"Tous les Groupes d'Articles",
		"customer",
		"SAS MAISON FICK",
		1,
		1,
		None,
		"marge 10%",
	),
	("PRLE-0004", "Item Group", "Matériel", "customer", "Franck Réception", 5, 1, None, "-20%"),
	("PRLE-0006", "Item Group", "Tous les Groupes d'Articles", "customer", "OTCC", 1, 1, None, "marge 15%"),
	(
		"PRLE-0007",
		"Item Group",
		"Tous les Groupes d'Articles",
		"sales_partner",
		"Office du tourisme",
		20,
		1,
		None,
		"marge 10%",
	),
	("PRLE-0008", "Item Group", "Tous les Groupes d'Articles", "customer", "ALE05", 1, 1, None, "marge 8%"),
	("PRLE-0009", "Item Group", "Tous les Groupes d'Articles", "customer", "Naboo", 1, 1, None, "marge 12%"),
	(
		"PRLE-0010",
		"Item Group",
		"Tous les Groupes d'Articles",
		"customer",
		"Kactus",
		0,
		0,
		("2026-05-15", "2026-10-27"),
		"marge 10%",
	),
	("PRLE-0011", "Item Group", "Tous les Groupes d'Articles", "customer", "Dotmap", 0, 0, None, "marge 10%"),
	("PRLE-0012", "Item Group", "Tous les Groupes d'Articles", "customer", "Kactus", 0, 0, None, "marge 12%"),
	(
		"PRLE-0013",
		"Item Group",
		"Tous les Groupes d'Articles",
		"customer",
		"ICI LA TERRE",
		0,
		0,
		None,
		"-10%",
	),
	(
		"PRLE-0014",
		"Item Group",
		"Tous les Groupes d'Articles",
		"customer",
		"test commission",
		0,
		1,
		None,
		"marge 10%",
	),
	(
		"Boissons Kursaal",
		"Item Group",
		"Boisson alcoolisée",
		"customer",
		"Dunkerque Congrés",
		9,
		1,
		(None, "2022-12-31"),
		"-5% marge",
	),
	(
		"Matériel 20% Kursaal",
		"Item Group",
		"Matériel",
		"customer",
		"Dunkerque Congrés",
		8,
		1,
		(None, "2022-12-31"),
		"-20%",
	),
	(
		"Produits finis Kursaal",
		"Item Group",
		"Produits finis",
		"customer",
		"Dunkerque Congrés",
		6,
		1,
		(None, "2022-12-31"),
		"-5%",
	),
	(
		"Service Kursaal",
		"Item Group",
		"Services",
		"customer",
		"Dunkerque Congrés",
		7,
		1,
		(None, "2022-12-31"),
		"marge 15%",
	),
]

TRANSACTION_RULES = ["PRLE-0015 (marge 10%, prio 20)"]

ITEM_GROUP_PARENTS = {
	"Matériel": ["Matériel", "Tous les Groupes d'Articles"],
	"Boisson alcoolisée": ["Boisson alcoolisée", "Tous les Groupes d'Articles"],
	"Produits finis": ["Produits finis", "Tous les Groupes d'Articles"],
	"Services": ["Services", "Tous les Groupes d'Articles"],
	"Alimentaire": ["Alimentaire", "Tous les Groupes d'Articles"],
}


def build_fixture():
	rules = []
	for name, apply_on, target, party_field, party_value, priority, multi, validity, discount in AUDIT_RULES:
		values = {
			"apply_on": apply_on,
			"item_code": None,
			"item_group": None,
			"priority": priority,
			"apply_multiple_pricing_rules": multi,
			"coupon_code_based": 1 if name == "Black Food Days" else 0,
			"mixed_conditions": 1 if "mixed" in discount else 0,
		}
		if apply_on == "Item Code":
			values["item_code"] = target
		elif target != "Tous les Groupes d'Articles":
			values["item_group"] = target
		if party_field:
			values[party_field] = party_value
		if validity:
			values["valid_from"], values["valid_upto"] = validity

		rules.append(harness.rule(name, **values))

	return rules


def matches(rule, line):
	"""Replay the SQL conditions for one candidate rule and one document line."""
	valid_from = rule.get("valid_from") or "2000-01-01"
	valid_upto = rule.get("valid_upto") or "2500-12-31"
	if not (valid_from <= line["date"] <= valid_upto):
		return False

	if rule.get("coupon_code_based") and line["coupon_ok"] is False:
		return False

	if rule.get("item_code"):
		return rule.item_code == line["item_code"]

	groups = ITEM_GROUP_PARENTS.get(line["item_group"], [line["item_group"]])
	if rule.get("item_group") and rule.item_group not in groups:
		return False

	for party_field in ("customer", "customer_group", "territory", "sales_partner", "campaign"):
		if rule.get(party_field) and rule.get(party_field) != line.get(party_field):
			return False

	return True


def run(module, mode, rules, line):
	module.has_enabled_pricing_rules = lambda transaction_type: True
	module._get_pricing_rules = lambda apply_on, args_dict, values: [
		rule for rule in rules if rule.get("apply_on") == apply_on and matches(rule, line)
	]
	FRAPPE.test_settings = FRAPPE._dict(rule_resolution=mode)
	FRAPPE.test_rules = FRAPPE._dict({rule["name"]: rule for rule in rules})
	FRAPPE.test_coupons = FRAPPE._dict({"BFD-2026": "Black Food Days"} if line["coupon_ok"] else {})

	call_args = FRAPPE._dict(
		doctype="Sales Order",
		transaction_type="selling",
		item_code=line["item_code"],
		item_group=line["item_group"],
		qty=1,
		stock_qty=1,
		price_list_rate=100,
		price_list="Standard Selling",
		currency="EUR",
		transaction_date=line["date"],
		customer=line.get("customer"),
		sales_partner=line.get("sales_partner"),
		coupon_code="BFD-2026" if line["coupon_ok"] else None,
		for_shopping_cart=0,
	)

	try:
		result = module.get_pricing_rules(call_args) or []
	except module.MultiplePricingRuleConflict:
		return "CONFLIT (MultiplePricingRuleConflict)"

	if not result:
		return "aucune règle"

	return " puis ".join(entry.get("name") for entry in result)


def main():
	path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "utils.py")
	module = harness.load_module(path, "pricing_rule_utils_audit")
	rules = build_fixture()

	lines = [
		("Matériel, client Nse Location, coupon BFD saisi", "Matériel", "Nse Location", "SAISIE", True),
		("Matériel, client Nse Location, sans coupon", "Matériel", "Nse Location", None, False),
		("Matériel, client Franck Réception, coupon saisi", "Matériel", "Franck Réception", None, True),
		(
			"Alimentaire, client Dunkerque Congrés, coupon saisi",
			"Alimentaire",
			"Dunkerque Congrés",
			None,
			True,
		),
		(
			"Alimentaire, client Dunkerque Congrés, sans coupon",
			"Alimentaire",
			"Dunkerque Congrés",
			None,
			False,
		),
		(
			"Alimentaire, partenaire Office du tourisme, coupon saisi",
			"Alimentaire",
			None,
			"Office du tourisme",
			True,
		),
		("Article « Mobilier cocktail Villa Blanche », sans client", "Alimentaire", None, None, True),
	]

	print(f"Jeu de règles : {len(rules)} règles actives de l'audit, date simulée {DATE}")
	print(f"Hors périmètre (Transaction) : {', '.join(TRANSACTION_RULES)}\n")

	header = f"{'Ligne simulée':<62} {'Legacy':<34} {'Modern':<34}"
	print(header)
	print("-" * len(header))

	for label, item_group, customer, sales_partner, coupon_ok in lines:
		line = {
			"date": DATE,
			"item_code": "Mobilier cocktail Villa Blanche" if "Mobilier" in label else "Friteuse",
			"item_group": item_group,
			"customer": customer,
			"sales_partner": sales_partner,
			"coupon_ok": coupon_ok,
		}
		legacy = run(module, "Legacy", rules, line)
		modern = run(module, "Modern", rules, line)
		print(f"{label:<62} {legacy:<34} {modern:<34}")

	return 0


if __name__ == "__main__":
	sys.exit(main())
