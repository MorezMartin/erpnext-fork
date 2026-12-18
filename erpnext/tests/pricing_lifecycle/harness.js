/**
 * Pricing-rule lifecycle replay harness (P2 — pricing-controller-paths).
 *
 * Executes the REAL Desk controller sources (transaction.js, taxes_and_totals.js,
 * sales_common.js, buying.js) taken from the checkout, inside a Node vm context whose
 * `frappe` / `frm` layer is a documented stub (browser framework only).
 *
 * The server side is NOT under test here: `serverCall()` is a transcription of the
 * whitelisted pricing-rule methods
 *   - erpnext/accounts/doctype/pricing_rule/pricing_rule.py:402 apply_pricing_rule
 *   - .../pricing_rule.py:824 remove_pricing_rule_for_item
 *   - .../pricing_rule.py:837 reset_pricing_rule_details
 *   - .../pricing_rule.py:879 remove_pricing_rules
 *   - erpnext/stock/get_item_details.py apply_price_list
 * so that the client receives the payloads production sends. Selection itself (priority,
 * matching SQL) is P1 territory and is replaced by the fixture table below.
 */
"use strict";

const fs = require("fs");
const vm = require("vm");
const path = require("path");

// ---------------------------------------------------------------- server oracle

const RULES = [
	// group rule, 10 %
	{ name: "R-GRP-10", apply_on: "Item Group", target: "G1", priority: 5, discount_percentage: 10 },
	// item rule, 20 % (same group, higher priority)
	{ name: "R-ITEM-B-20", apply_on: "Item Code", target: "B", priority: 6, discount_percentage: 20 },
	// item rule that hits a customer-specific 15 % rule for C2
	{ name: "R-CUST-C2-15", apply_on: "Item Code", target: "C", priority: 9, discount_percentage: 15, customer: "C2" },
	// margin rule 7 % on the group, no priority -> only used when it is the sole match
	{ name: "R-MARGIN-7", apply_on: "Item Group", target: "G3", priority: 1, margin_type: "Percentage", margin_rate_or_amount: 7 },
	// product (free item) rule on the trigger item
	{ name: "R-FREE-GIFT", apply_on: "Item Code", target: "TRIGGER", priority: 4, free_item: "GIFT" },
	{ name: "R-FREE-GIFT2", apply_on: "Item Code", target: "TRIGGER2", priority: 4, free_item: "GIFT2" },
	// mixed conditions rule: baseline utils.py flags it as apply_rule_on_other_items
	{ name: "R-MIXED-5", apply_on: "Item Group", target: "G6", priority: 5, discount_percentage: 5, mixed_conditions: 1 },
];

const ITEM_GROUPS = { A: "G1", B: "G1", C: "G2", MARGIN: "G3", TRIGGER: "G4", GIFT: "G5", TRIGGER2: "G7", GIFT2: "G8", D1: "G6", D2: "G6" };

function rules_for(item_code, customer) {
	const group = ITEM_GROUPS[item_code] || "G0";
	return RULES.filter((r) => {
		if (r.apply_on === "Item Code" && r.target !== item_code) return false;
		if (r.apply_on === "Item Group" && r.target !== group) return false;
		if (r.customer && r.customer !== customer) return false;
		return true;
	});
}

/**
 * Mirror of get_pricing_rule_for_item(): highest priority wins, mixed_conditions is
 * flagged as apply_rule_on_other (baseline utils.py behaviour, the one PR #69535 fixes).
 */
function get_pricing_rule_for_item(item, ctx) {
	const found = rules_for(item.item_code, ctx.customer);
	if (!found.length) {
		return {
			doctype: item.doctype,
			name: item.name,
			item_code: item.item_code,
			pricing_rules: "",
			discount_percentage: 0,
			discount_amount: 0,
		};
	}
	const winner = found.slice().sort((a, b) => b.priority - a.priority)[0];
	const out = {
		doctype: item.doctype,
		name: item.name,
		item_code: item.item_code,
		pricing_rules: winner.name,
		price_or_product_discount: winner.free_item ? "Product" : "Price",
	};

	if (winner.free_item) {
		out.free_item_data = [
			{
				item_code: winner.free_item,
				qty: 1,
				is_free_item: 1,
				pricing_rules: winner.name,
				rate: 0,
				price_list_rate: 0,
			},
		];
		out.discount_percentage = 0;
		out.discount_amount = 0;
	} else {
		out.discount_percentage = winner.discount_percentage || 0;
		out.discount_amount = 0;
	}

	if (winner.margin_type) {
		out.margin_type = winner.margin_type;
		out.margin_rate_or_amount = winner.margin_rate_or_amount;
		out.price_or_product_discount = "Price";
	}

	// reset_pricing_rule_details() sets these for mixed_conditions OR apply_rule_on_other
	if (winner.mixed_conditions || winner.apply_rule_on_other) {
		out.apply_on = "item_group";
		out.applied_on_items = null; // filled below
		const group = ITEM_GROUPS[item.item_code] || "G0";
		out.apply_rule_on = "item_group";
		// get_pricing_rule_items(..., other_items=True) yields the ruled-out scope:
		// item groups for an Item Group rule, item codes for an Item Code rule.
		out.apply_rule_on_other_items = JSON.stringify([group]);
	}
	return out;
}

/** transcription of pricing_rule.py:837 reset_pricing_rule_details */
function reset_pricing_rule_details(pricing_rules, item_details, item_code, rate) {
	for (const name of String(pricing_rules || "")
		.split(",")
		.map((s) => s.trim())
		.filter(Boolean)) {
		const rule = RULES.find((r) => r.name === name);
		if (!rule) continue;
		if (!rule.free_item) {
			item_details.discount_percentage = 0.0;
			item_details.discount_amount = 0.0;
			item_details.rate = rate || 0.0;
			if (rule.margin_type) {
				item_details.margin_rate_or_amount = 0.0;
				item_details.margin_type = null;
			}
		} else {
			item_details.remove_free_item = rule.free_item;
		}
		if (rule.mixed_conditions || rule.apply_rule_on_other) {
			const group = ITEM_GROUPS[item_code] || "G0";
			item_details.apply_on = "item_group";
			item_details.applied_on_items = Object.keys(ITEM_GROUPS)
				.filter((code) => ITEM_GROUPS[code] === group)
				.join(",");
		}
	}
	item_details.pricing_rules = "";
	item_details.pricing_rule_removed = true;
	return item_details;
}

function serverCall(frm, method, call_opts) {
	const doc = frm && frm.doc;
	const args = (call_opts && call_opts.args) || {};
	switch (method) {
		case "erpnext.accounts.doctype.pricing_rule.pricing_rule.apply_pricing_rule": {
			const ctx = args.args || {};
			return (ctx.items || []).map((item) =>
				get_pricing_rule_for_item(item, { customer: ctx.customer })
			);
		}
		case "erpnext.accounts.doctype.pricing_rule.pricing_rule.remove_pricing_rules": {
			const out = [];
			for (const item of args.item_list || []) {
				if (!item.pricing_rules) continue;
				out.push(reset_pricing_rule_details(item.pricing_rules, { ...item }, item.item_code, item.price_list_rate));
			}
			return out;
		}
		case "erpnext.accounts.doctype.pricing_rule.pricing_rule.remove_pricing_rule_for_item": {
			const details = JSON.parse(JSON.stringify(args.item_details));
			return reset_pricing_rule_details(args.pricing_rules, details, args.item_code, args.rate);
		}
		case "erpnext.stock.get_item_details.apply_price_list": {
			const ctx = args.ctx || {};
			const children = (ctx.items || []).map((item) => {
				const pr = get_pricing_rule_for_item(item, { customer: ctx.customer });
				const row = {
					doctype: item.doctype,
					name: item.name,
					item_code: item.item_code,
					price_list_rate: 100,
					rate: 100,
					discount_percentage: pr.discount_percentage,
					discount_amount: pr.discount_amount,
					pricing_rules: pr.pricing_rules,
					pricing_rule_removed: false,
				};
				if (pr.margin_type) {
					row.margin_type = pr.margin_type;
					row.margin_rate_or_amount = pr.margin_rate_or_amount;
				}
				return row;
			});
			return {
				parent: { price_list_currency: "EUR", plc_conversion_rate: 1 },
				children,
			};
		}
		default:
			return null;
	}
}

// ---------------------------------------------------------------- loaders/stubs

function makeFrappe(ctx) {
	const model = {
		get_value: (cdt, cdn, field) => {
			const row = ctx.find(cdt, cdn);
			return row ? row[field] : undefined;
		},
		set_value: (cdt, cdn, field, value) => {
			const row = ctx.find(cdt, cdn);
			if (row) row[field] = value;
		},
		round_floats_in: (row, fields) => {
			for (const f of fields || []) if (typeof row[f] === "number") row[f] = Math.round(row[f] * 1e6) / 1e6;
		},
		add_child: (parent, doctype, table) => {
			const row = { doctype, name: "row-" + Math.random().toString(36).slice(2, 8), parenttype: parent.doctype, parent: parent.name };
			parent[table].push(row);
			ctx.register(row);
			if (ctx.frm && table === "items") ctx.frm.attach_grid_row(row);
			return row;
		},
	};
	return {
		provide: () => {},
		model,
		get_doc: (cdt, cdn) => ctx.find(cdt, cdn) || null,
		meta: {
			has_field: () => true,
			get_docfield: (doctype, field) => ({ fieldname: field, doctype }),
			get_translated_label: (d, f) => f,
		},
		msgprint: (m) => ctx.messages.push(String(m)),
		throw: (m) => {
			throw new Error("frappe.throw: " + m);
		},
		scrub: (s) => String(s || "").toLowerCase().replace(/ /g, "_"),
		run_serially: async (fns) => {
			for (const fn of fns) await fn();
		},
		call: async (o) => ({ exc: null, message: serverCall(ctx.frm, o.method, o) }),
		xcall: async () => 0,
		flags: {},
		user_defaults: {},
		dynamic_link: {},
		get_doc_list: async () => [],
		db: {
			get_value: async () => ({ message: {} }),
			get_single_value: async () => null,
		},
	};
}

/**
 * Boot the controller class hierarchy from the real sources.
 * Returns a factory: make(doc) -> controller instance.
 */
function boot(root, opts) {
	opts = opts || {};
	const ctx = { rows: [], messages: [], frm: null };
	ctx.register = (row) => {
		if (!ctx.rows.includes(row)) ctx.rows.push(row);
	};
	ctx.find = (cdt, cdn) => {
		if (ctx.frm && cdt === ctx.frm.doc.doctype && cdn === ctx.frm.doc.name) return ctx.frm.doc;
		return ctx.rows.find((r) => r.doctype === cdt && r.name === cdn) || null;
	};

	const frappe = makeFrappe(ctx);
	const sandbox = {
		console,
		erpnext: { stock: { StockController: class { constructor(o) { this.frm = o && o.frm; this.frm && (this.frm.cscript = this); } } }, utils: {}, selling: {}, buying: {}, accounts: {} },
		frappe,
		locals: {},
		cint: (v) => (v ? 1 : 0),
		flt: (v) => (v === undefined || v === null || v === "" ? 0 : parseFloat(v)),
		precision: () => 2,
		refresh_field: () => {},
		__: (s) => s,
		cur_frm: null,
		// browser globals the controllers rely on (pricing refreshes are debounced)
		setTimeout,
		clearTimeout,
	};
	sandbox.globalThis = sandbox;
	sandbox.window = sandbox;

	function jq() {
		return { each: (arr, cb) => $.each(arr, cb) };
	}
	function $(x) {
		return jq();
	}
	// jQuery.each semantics: array length captured once, iteration stops on a hole.
	// This matters: removing grid rows while iterating skips the next row in production too.
	$.each = (arr, cb) => {
		if (Array.isArray(arr)) {
			const length = arr.length;
			for (let i = 0; i < length; i++) {
				const v = arr[i];
				if (v === undefined || v === null) break;
				if (cb(i, v) === false) break;
			}
		} else if (arr && typeof arr === "object") Object.keys(arr).forEach((k) => cb(k, arr[k]));
	};
	$.extend = Object.assign;
	$.map = (arr, cb) => (arr || []).map((v, i) => cb(v, i));
	sandbox.$ = $;
	sandbox.jQuery = $;

	// erpnext.utils.get_party_details is used by customer()/supplier() triggers
	sandbox.erpnext.utils.get_party_details = (frm, a, b, cb) => cb && cb();

	const vmctx = vm.createContext(sandbox);
	const files = [
		"erpnext/public/js/controllers/taxes_and_totals.js",
		"erpnext/public/js/controllers/transaction.js",
		"erpnext/public/js/controllers/buying.js",
		"erpnext/public/js/utils/sales_common.js",
	];
	for (const f of files) {
		const code = fs.readFileSync(path.join(root, f), "utf8");
		new vm.Script(code, { filename: f }).runInContext(vmctx);
	}
	// sales_common.js publishes the selling controller through a factory
	if (sandbox.erpnext.sales_common && sandbox.erpnext.sales_common.setup_selling_controller) {
		sandbox.erpnext.sales_common.setup_selling_controller();
	}

	// Build a document + frm + controller for one doctype.
	return function make(doctype, docFields) {
		// each document gets a clean row registry, like a fresh browser page
		ctx.rows.length = 0;
		ctx.messages.length = 0;
		// Server traffic counter for the perf checks: how many calls the client sends and
		// how many rows each one carries.
		ctx.counters = {
			calls: {},
			payloads: [],
			reset() {
				this.calls = {};
				this.payloads = [];
			},
			count(method) {
				return this.calls[method] || 0;
			},
		};
		const doc = Object.assign(
			{
				doctype,
				name: "DOC-0001",
				docstatus: 0,
				company: "C",
				currency: "EUR",
				conversion_rate: 1,
				price_list_currency: "EUR",
				plc_conversion_rate: 1,
				selling_price_list: "Standard Selling",
				buying_price_list: "Standard Buying",
				transaction_date: "2026-12-18",
				posting_date: "2026-12-18",
				customer: "C1",
				supplier: "S1",
				customer_group: "All Customer Groups",
				territory: "All Territories",
				ignore_pricing_rule: 0,
				items: [],
				pricing_rules: [],
			},
			docFields || {}
		);

		const gridRows = [];
		const frm = {
			doc,
			fields_dict: {},
			set_value: async (f, v) => {
				doc[f] = v;
			},
			refresh_field: () => {},
			refresh_fields: () => {},
			trigger: async () => {},
			set_indicator_formatter: (field, fn) => {
				frm.indicator_formatters[field] = fn;
			},
			indicator_formatters: {},
			get_field: (f) => frm.fields_dict[f],
			meta: frappe.meta,
			script_manager: {
				trigger: async () => {},
				copy_from_first_row: () => {},
			},
			call: (o) => {
				ctx.counters.calls[o.method] = (ctx.counters.calls[o.method] || 0) + 1;
				ctx.counters.payloads.push({
					method: o.method,
					rows: ((o.args && o.args.args && o.args.args.items) || []).length,
					doc_rows: ((o.args && o.args.doc && o.args.doc.items) || []).length,
				});
				const p = (async () => {
					const r = { exc: null, message: serverCall(frm, o.method, o) };
					if (o.callback) await o.callback(r);
					return r;
				})();
				p.always = (cb) => p.then(cb);
				return p;
			},
			add_child: (doctype, table) => frappe.model.add_child(doc, doctype, table),
			grid_rows: gridRows,
		};
		frm.fields_dict.items = {
			grid: {
				grid_rows: gridRows,
				doctype: doctype + " Item",
				get_field: () => null,
			},
		};
		ctx.frm = frm;

		const Ctor = ["Quotation", "Sales Order", "Sales Invoice", "Delivery Note"].includes(doctype)
			? sandbox.erpnext.selling.SellingController
			: sandbox.erpnext.TransactionController;
		const ctrl = new Ctor({ frm });
		ctrl.frm = frm;
		// Out of scope for the pricing lifecycle: totals, gross profit and UI-only hooks.
		ctrl.calculate_taxes_and_totals = () => {};
		ctrl.calculate_stock_uom_rate = () => {};
		ctrl.set_gross_profit = () => {};
		ctrl.toggle_conversion_factor = () => {};
		ctrl.show_batch_dialog_if_required = () => {};
		ctrl.conversion_factor = () => {};
		ctrl.set_internal_valuation_rate = async () => false;
		if (typeof ctrl.apply_discount_on_item !== "function") ctrl.apply_discount_on_item = () => {};

		// add a row the way the grid does: push into doc.items + register in the vm locals
		frm.add_row = (item_code, qty, extra) => {
			const row = Object.assign(
				{
					doctype: doctype + " Item",
					name: "row-" + (doc.items.length + 1) + "-" + item_code,
					parenttype: doctype,
					parent: doc.name,
					item_code,
					item_group: ITEM_GROUPS[item_code] || "G0",
					qty: qty || 1,
					uom: "Nos",
					stock_uom: "Nos",
					conversion_factor: 1,
					price_list_rate: 100,
					rate: 100,
					discount_percentage: 0,
					discount_amount: 0,
					pricing_rules: "",
				},
				extra || {}
			);
			doc.items.push(row);
			ctx.register(row);
			gridRows.push({ doc: row, remove: () => frm.remove_row(row.name) });
			return row;
		};
		frm.attach_grid_row = (row) => {
			gridRows.push({ doc: row, remove: () => frm.remove_row(row.name) });
		};
		frm.remove_row = (name) => {
			const idx = doc.items.findIndex((d) => d.name === name);
			if (idx >= 0) doc.items.splice(idx, 1);
			const gidx = gridRows.findIndex((g) => g.doc.name === name);
			if (gidx >= 0) gridRows.splice(gidx, 1);
		};
		frm.doc.pricing_rules = [];
		ctrl.ctx = ctx;
		ctrl.frappe = frappe;
		return { frm, ctrl, doc, ctx, counters: ctx.counters };
	};
}

module.exports = { boot, RULES, ITEM_GROUPS, serverCall };
