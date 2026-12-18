/**
 * Pricing refresh traffic (P3 — pricing-perf).
 *
 * Counts what the Desk client sends to the server when the user edits a multi-row
 * transaction, using the same harness as the lifecycle matrix (real controllers, stubbed
 * framework). The point is not selection: it is the shape of the traffic.
 *
 *   node erpnext/tests/pricing_lifecycle/pricing_perf.test.js .
 *
 * Before P3 every pricing trigger posted the whole document and every row: N triggers
 * meant N calls, each carrying the full grid. After P3 the triggers of one interaction
 * collapse into a single batched call, and the later ones only carry the touched rows.
 *
 * Thresholds below are the contract: they must fail when the debounce, the batch payload
 * or the document projection is reverted (see perf_red_controls.py).
 */
"use strict";

const { boot } = require("./harness.js");

const ROOT = process.argv[2] || process.cwd();
const make = boot(ROOT);

const APPLY = "erpnext.accounts.doctype.pricing_rule.pricing_rule.apply_pricing_rule";
const DEBOUNCE_MS = 250;
const SETTLE_MS = DEBOUNCE_MS + 150;

const settle = (ms) => new Promise((r) => setTimeout(r, ms || SETTLE_MS));

const results = [];
function check(name, ok, detail) {
	results.push({ name, ok, detail });
}

function seed(frm, plan) {
	const rows = [];
	for (const item_code of plan) rows.push(frm.add_row(item_code));
	return rows;
}

// 20 rows, the shape of the frozen quotation in the issue: mostly grouped items with a
// couple of item-level rules.
const PLAN = [
	"A", "A", "A", "A", "A", "A", "A", "A", "A", "A",
	"B", "B", "B", "B", "B",
	"C", "C", "C", "C", "C",
];

async function batchOfTriggers() {
	const { frm, ctrl, counters } = make("Quotation");
	const rows = seed(frm, PLAN);
	counters.reset();

	// one edit per row: as many triggers as a user re-typing quantities would fire
	for (const row of rows) {
		row.qty = 2;
		ctrl.apply_pricing_rule(row, true);
	}

	await settle();

	const calls = counters.count(APPLY);
	const payload = counters.payloads.filter((p) => p.method === APPLY);
	const rows_sent = payload.reduce((total, p) => total + p.rows, 0);

	check("20 triggers -> 1 server call", calls === 1, `calls=${calls}`);
	check("batch carries the 20 triggered rows", rows_sent === 20, `rows_sent=${rows_sent}`);
	check(
		"batch doc projection carries at most the triggered rows",
		payload.every((p) => p.doc_rows <= 20),
		`doc_rows=${payload.map((p) => p.doc_rows).join(",")}`
	);

	return { ctrl, frm, rows, counters };
}

async function unitTriggersAfterPriming() {
	const { frm, ctrl, counters } = make("Quotation");
	const rows = seed(frm, PLAN);

	// first refresh prices the whole document and primes the cross-row rules
	await ctrl.apply_pricing_rule(rows[0], true);
	await settle();

	counters.reset();
	const touched = rows.slice(0, 5);
	for (const row of touched) {
		row.qty = 3;
		ctrl.apply_pricing_rule(row, true);
	}
	await settle();

	const calls = counters.count(APPLY);
	const payload = counters.payloads.filter((p) => p.method === APPLY);
	const rows_sent = payload.reduce((total, p) => total + p.rows, 0);
	const doc_rows = payload.reduce((total, p) => total + p.doc_rows, 0);

	check("5 unit triggers -> 1 batched call", calls === 1, `calls=${calls}`);
	check("only the 5 modified rows travel", rows_sent === 5, `rows_sent=${rows_sent}`);
	check(
		"doc sent on a unit trigger is a projection, not the 20-row document",
		doc_rows === 5,
		`doc_rows=${doc_rows}`
	);

	return { ctrl, counters };
}

async function noLoop() {
	const { frm, ctrl, counters } = make("Quotation");
	const rows = seed(frm, PLAN);
	await ctrl.apply_pricing_rule(rows[0], true);
	await settle();
	counters.reset();

	rows[1].qty = 4;
	await ctrl.apply_pricing_rule(rows[1], true);
	await settle();

	const after = counters.count(APPLY);
	// the response writes fields back: none of them may queue another refresh
	await settle(DEBOUNCE_MS * 3);
	const later = counters.count(APPLY);

	check("response does not re-enter the pricing engine", later === after, `after=${after} later=${later}`);
	check("one interaction -> one call", after === 1, `after=${after}`);
}

async function emptyDocument() {
	const { frm, ctrl, counters } = make("Quotation");
	counters.reset();
	const returned = ctrl.apply_pricing_rule(undefined, true);
	await settle(DEBOUNCE_MS / 5);
	check("no priced row -> no call", counters.count(APPLY) === 0, `calls=${counters.count(APPLY)}`);
	check("no priced row -> no pending promise", returned === undefined, `returned=${typeof returned}`);
}

async function qtyTriggerPath() {
	const { frm, ctrl, doc, counters } = make("Quotation");
	const rows = seed(frm, PLAN);
	await ctrl.apply_pricing_rule(rows[0], true);
	await settle();

	counters.reset();
	// the real Desk path: qty() runs its chain, apply_pricing_rule() is its last step
	for (const row of rows.slice(0, 8)) {
		row.qty = 5;
		ctrl.qty(doc, row.doctype, row.name);
	}
	await settle(DEBOUNCE_MS * 3);

	const calls = counters.count(APPLY);
	check("qty() chain batches across rows", calls === 1, `calls=${calls}`);
}

async function main() {
	const first = await batchOfTriggers();
	await unitTriggersAfterPriming();
	await noLoop();
	await emptyDocument();
	await qtyTriggerPath();

	for (const r of results) {
		console.log(`${r.ok ? "ok  " : "FAIL"} ${r.name} (${r.detail})`);
	}

	const failed = results.filter((r) => !r.ok);
	console.log("");
	console.log(
		`${results.length - failed.length}/${results.length} perf checks passed`
	);
	process.exit(failed.length ? 1 : 0);
}

main().catch((error) => {
	console.log("ERROR " + (error && error.stack ? error.stack : error));
	process.exit(1);
});
