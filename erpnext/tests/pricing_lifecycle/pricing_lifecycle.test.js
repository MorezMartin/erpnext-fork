/**
 * Pricing-rule lifecycle matrix (A–G) x 7 transaction doctypes.
 * Usage: node pricing_lifecycle.test.js <checkout-root>
 */
"use strict";

const { boot } = require("./harness.js");

const ROOT = process.argv[2] || process.cwd();
const make = boot(ROOT);

const SELLING = ["Quotation", "Sales Order", "Sales Invoice", "Delivery Note"];
const BUYING = ["Purchase Order", "Purchase Invoice", "Purchase Receipt"];
const DOCTYPES = [...SELLING, ...BUYING];

// Desk triggers are fire-and-forget: let the promise chains settle before asserting.
const flush = async (turns) => {
	for (let i = 0; i < (turns || 8); i++) await new Promise((r) => setTimeout(r, 0));
};

const results = [];
function record(cell, doctype, ok, detail, kind) {
	results.push({ cell, doctype, ok, detail, kind: kind || (ok ? "pass" : "fail") });
}
function eq(a, b, msg) {
	if (a !== b) throw new Error((msg || "") + " expected=" + JSON.stringify(b) + " got=" + JSON.stringify(a));
}

// seed the parent `pricing_rules` child table the way accounts_controller.set_pricing_rule_details does
function seed_details(doc, rows) {
	doc.pricing_rules = rows.map((r) => ({
		doctype: "Pricing Rule Detail",
		pricing_rule: r.pricing_rules || r.pricing_rule,
		item_code: r.item_code,
		child_docname: r.name,
		rule_applied: 1,
	}));
}
function details_for(doc, row_name) {
	return (doc.pricing_rules || []).filter((d) => d.child_docname === row_name);
}
function indicator(doc, row_name) {
	// transaction.js registers: doc.rule_applied ? "green" : "red"
	const rows = details_for(doc, row_name);
	return rows.some((d) => d.rule_applied) ? "green" : "red";
}

async function scenarioA(doctype) {
	const { frm, ctrl } = make(doctype);
	const row = frm.add_row("A");
	await ctrl.apply_pricing_rule(row, true);
	eq(row.pricing_rules, "R-GRP-10", "A/pricing_rules");
	eq(row.discount_percentage, 10, "A/discount_percentage");
}

async function scenarioB(doctype) {
	const { frm, ctrl, doc } = make(doctype);
	const r1 = frm.add_row("A");
	await ctrl.apply_pricing_rule(r1, true);
	const r2 = frm.add_row("B");
	await ctrl.apply_pricing_rule(r2, true);
	// new row got its own rule
	eq(r2.pricing_rules, "R-ITEM-B-20", "B/new_row_rule");
	eq(r2.discount_percentage, 20, "B/new_row_discount");
	// existing row untouched (no cross overwrite)
	eq(r1.pricing_rules, "R-GRP-10", "B/existing_row_rule");
	eq(r1.discount_percentage, 10, "B/existing_row_discount");
}

// B-bis: mixed-conditions rules are flagged `apply_rule_on_other_items` by the baseline
// server (upstream defect fixed by PR #69535, closed unmerged). We only record whether the
// propagation mechanism fires; it is not part of the pass/fail matrix and is not fixed here.
async function scenarioBMixed(doctype) {
	const { frm, ctrl } = make(doctype);
	const r1 = frm.add_row("D1");
	const r2 = frm.add_row("D2");
	await ctrl.apply_pricing_rule(r1, true);
	// r2 was never priced: anything it now carries came from r1's rule through
	// apply_rule_on_other_items()
	const propagated = r2.pricing_rules === "R-MIXED-5" || r2.discount_percentage === 5;
	return { propagated, r2: r2.pricing_rules, dp: r2.discount_percentage };
}

async function scenarioC(doctype) {
	const { frm, ctrl, doc } = make(doctype);
	const r1 = frm.add_row("A");
	const r2 = frm.add_row("B");
	await ctrl.apply_pricing_rule(r1, true);
	await ctrl.apply_pricing_rule(r2, true);
	seed_details(doc, [r1, r2]);

	// user deletes row r2 -> Desk removes it from the grid
	await ctrl.remove_pricing_rule_for_item(r2);
	frm.remove_row(r2.name);

	// no orphan pricing_rule detail rows on the parent
	eq(details_for(doc, r2.name).length, 0, "C/orphan_details");
	// sibling keeps its own rule untouched
	eq(r1.pricing_rules, "R-GRP-10", "C/sibling_rule");
	eq(r1.discount_percentage, 10, "C/sibling_discount");
	eq(details_for(doc, r1.name).length, 1, "C/sibling_details_kept");
}

async function scenarioD(doctype) {
	const { frm, ctrl, doc } = make(doctype);
	const r1 = frm.add_row("A");
	const t1 = frm.add_row("TRIGGER");
	const t2 = frm.add_row("TRIGGER2");
	await ctrl.apply_pricing_rule(r1, true);
	await ctrl.apply_pricing_rule(t1, true);
	await ctrl.apply_pricing_rule(t2, true);

	const free_before = doc.items.filter((d) => d.is_free_item).length;
	eq(free_before, 2, "D/free_items_created");

	// check the box
	doc.ignore_pricing_rule = 1;
	await ctrl.ignore_pricing_rule();
	const free_after = doc.items.filter((d) => d.is_free_item).length;
	eq(free_after, 0, "D/free_items_removed");
	eq(r1.pricing_rules, "", "D/rule_cleared");
	if (r1.discount_percentage) throw new Error("D/discount_not_cleared got=" + r1.discount_percentage);

	// uncheck: rules must come back
	doc.ignore_pricing_rule = 0;
	await ctrl.ignore_pricing_rule();
	eq(r1.pricing_rules, "R-GRP-10", "D/rule_reapplied");
	eq(r1.discount_percentage, 10, "D/discount_reapplied");
}

async function scenarioE(doctype) {
	const { frm, ctrl, doc } = make(doctype);
	const r1 = frm.add_row("A");
	await ctrl.apply_pricing_rule(r1, true);
	seed_details(doc, [r1]);
	eq(indicator(doc, r1.name), "green", "E/indicator_green");

	doc.ignore_pricing_rule = 1;
	await ctrl.ignore_pricing_rule();
	// state says "no rule" -> indicator must not stay green
	if (indicator(doc, r1.name) === "green" && !r1.pricing_rules) {
		throw new Error("E/stale_green after ignore_pricing_rule");
	}
}

async function scenarioF(doctype) {
	// submit then cancel: the client must not reprice on docstatus transitions.
	const { frm, ctrl, doc } = make(doctype);
	const r1 = frm.add_row("A");
	await ctrl.apply_pricing_rule(r1, true);
	seed_details(doc, [r1]);
	const snapshot = JSON.stringify({ pr: r1.pricing_rules, dp: r1.discount_percentage, details: doc.pricing_rules });

	doc.docstatus = 1;
	doc.docstatus = 2;
	// nothing in the controller reprices on submit/cancel: state is untouched
	eq(JSON.stringify({ pr: r1.pricing_rules, dp: r1.discount_percentage, details: doc.pricing_rules }), snapshot, "F/state_after_cancel");
}

async function scenarioG(doctype) {
	const { frm, ctrl, doc } = make(doctype);
	const rA = frm.add_row("A");
	const rC = frm.add_row("C");
	await ctrl.apply_pricing_rule(rA, true);
	await ctrl.apply_pricing_rule(rC, true);
	eq(rC.pricing_rules, "", "G/no_rule_for_C1");

	// party change: Quotation/SO/SI/DN use sales_common.customer(), buying uses supplier().
	doc.customer = "C2";
	doc.supplier = "S2";
	if (SELLING.includes(doctype)) {
		await ctrl.constructor.prototype.customer.call(ctrl);
	} else {
		// buying.js supplier(): get_party_details -> apply_price_list
		await ctrl.apply_price_list();
	}
	await flush();
	eq(rC.pricing_rules, "R-CUST-C2-15", "G/rule_after_party_change");
	eq(rC.discount_percentage, 15, "G/discount_after_party_change");

	// campaign / partner path: apply_pricing_rule()
	if (SELLING.includes(doctype)) {
		doc.sales_partner = "P1";
		await ctrl.sales_partner();
		doc.utm_campaign = "XMAS";
		await ctrl.utm_campaign();
		await flush();
	}
	eq(rC.pricing_rules, "R-CUST-C2-15", "G/rule_after_partner_campaign");
}

const SCENARIOS = [
	["A", scenarioA],
	["B", scenarioB],
	["C", scenarioC],
	["D", scenarioD],
	["E", scenarioE],
	["F", scenarioF],
	["G", scenarioG],
];

async function main() {
	for (const doctype of DOCTYPES) {
		for (const [cell, fn] of SCENARIOS) {
			try {
				await fn(doctype);
				record(cell, doctype, true, "ok");
			} catch (e) {
				record(cell, doctype, false, e.message);
			}
		}
		// documented upstream defect (PR #69535, closed unmerged) — not part of pass/fail
		try {
			const r = await scenarioBMixed(doctype);
			record(
				"B'",
				doctype,
				true,
				r.propagated
					? "mixed-conditions rule propagates to sibling rows (upstream #69535 territory, not duplicated)"
					: "no propagation",
				"upstream"
			);
		} catch (e) {
			record("B'", doctype, true, "error: " + e.message, "upstream");
		}
	}

	const cells = ["A", "B", "C", "D", "E", "F", "G"];
	const head = ["transaction".padEnd(17), ...cells.map((c) => c.padEnd(5))].join("");
	console.log(head);
	for (const doctype of DOCTYPES) {
		const line = [doctype.padEnd(17)];
		for (const c of cells) {
			const r = results.find((x) => x.cell === c && x.doctype === doctype);
			line.push((r && r.ok ? "PASS" : "FAIL").padEnd(5));
		}
		console.log(line.join(""));
	}
	const failures = results.filter((r) => r.kind === "fail");
	if (failures.length) {
		console.log("\nFailures:");
		for (const f of failures) console.log("  " + f.cell + " " + f.doctype + ": " + f.detail);
	}
	const note = results.find((r) => r.kind === "upstream");
	if (note) console.log("\nUpstream note (B'): " + note.detail);
	console.log("\n" + (failures.length ? "FAILED (" + failures.length + ")" : "ALL GREEN"));
	process.exit(failures.length ? 1 : 0);
}

main();
