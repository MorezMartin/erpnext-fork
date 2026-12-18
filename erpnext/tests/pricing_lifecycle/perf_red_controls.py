#!/usr/bin/env python3
"""Red controls for the pricing-perf counters (P3).

Each piece of the speed-up must be load-bearing: revert it alone and its counter check
must fail, while the correctness suites stay green. The reverts are applied to a
throwaway copy of the checkout under the build cache, never in the repository.

    python3 erpnext/tests/pricing_lifecycle/perf_red_controls.py [checkout-root]

Controls
  client/debounce   base transaction.js (no batching at all)  -> N calls instead of 1
  client/batch      batch sends the whole grid again          -> 20 rows instead of 5
  client/projection doc projection removed                    -> 20-row document instead of 5
  server/candidates base utils.py (no request cache)          -> 36 resolutions instead of 6
  server/context    condition context rebuilt per rule        -> 12 doc.as_dict() instead of 1
"""

import os
import shutil
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(sys.argv[1] if len(sys.argv) > 1 else os.path.join(HERE, "..", "..", ".."))
BASE_COMMIT = "b575aa2"  # consolidated P1+fixup+P2 base, before this package
WORK = os.path.join(
    os.environ.get("PRICING_PERF_RED_DIR", "/opt/data/cache/tmp/pricing-perf-red"), "tree"
)

CONTROLLERS = "erpnext/public/js/controllers"
UTILS = "erpnext/accounts/doctype/pricing_rule/utils.py"
PERF_TEST = "erpnext/tests/pricing_lifecycle/pricing_perf.test.js"
PERF_SELFTEST = "erpnext/tests/pricing_lifecycle/pricing_perf_selftest.py"
LIFECYCLE_TEST = "erpnext/tests/pricing_lifecycle/pricing_lifecycle.test.js"
MODERN_SELFTEST = "erpnext/accounts/doctype/pricing_rule/modern_resolution_selftest.py"

COPY = [
	CONTROLLERS,
	"erpnext/public/js/utils/sales_common.js",
	"erpnext/tests/pricing_lifecycle",
	"erpnext/accounts/doctype/pricing_rule/utils.py",
	"erpnext/accounts/doctype/pricing_rule/pricing_rule.py",
	MODERN_SELFTEST,
]


def build_tree(name):
	path = os.path.join(WORK, name)
	if os.path.isdir(path):
		shutil.rmtree(path)
	os.makedirs(path)

	for relative in COPY:
		source = os.path.join(ROOT, relative)
		target = os.path.join(path, relative)
		if os.path.isdir(source):
			shutil.copytree(source, target)
		else:
			os.makedirs(os.path.dirname(target), exist_ok=True)
			shutil.copy2(source, target)

	return path


def base_version(relative, destination):
	content = subprocess.run(
		["git", "show", f"{BASE_COMMIT}:{relative}"],
		cwd=ROOT,
		capture_output=True,
		text=True,
		check=True,
	).stdout
	with open(destination, "w") as handle:
		handle.write(content)


def patch_file(path, old, new):
	with open(path) as handle:
		content = handle.read()
	if content.count(old) != 1:
		raise SystemExit(f"revert anchor not unique in {path}: {old!r}")
	with open(path, "w") as handle:
		handle.write(content.replace(old, new))


def run(command, cwd):
	result = subprocess.run(command, cwd=cwd, capture_output=True, text=True)
	return result.returncode, result.stdout + result.stderr


def node_perf(tree):
	return run(["node", PERF_TEST, "."], tree)


def python_perf(tree, source=None):
	command = ["python3", PERF_SELFTEST]
	if source:
		command += ["--source", source]
	return run(command, tree)


CHECKS = []


def record(name, ok, detail):
	CHECKS.append((name, ok, detail))
	print(f"{'ok  ' if ok else 'FAIL'} {name} ({detail})")


def control_client_debounce():
	tree = build_tree("client-debounce")
	base_version(f"{CONTROLLERS}/transaction.js", os.path.join(tree, f"{CONTROLLERS}/transaction.js"))

	code, output = node_perf(tree)
	failed = "20 triggers -> 1 server call" in output and "FAIL" in output
	record("client/debounce: base transaction.js makes the counter fail", code != 0 and failed,
		f"exit={code} calls={'N' if 'calls=20' in output else '1'}")

	code, output = run(["node", LIFECYCLE_TEST, "."], tree)
	record("client/debounce: correctness matrix stays green without the patch",
		code == 0 and "ALL GREEN" in output, f"exit={code}")


def control_client_batch():
	tree = build_tree("client-batch")
	patch_file(
		os.path.join(tree, f"{CONTROLLERS}/transaction.js"),
		"const priced_rows = doc_wide ? null : rows;",
		"const priced_rows = null;",
	)

	code, output = node_perf(tree)
	failed = "only the 5 modified rows travel" in output and "rows_sent=20" in output
	record("client/batch: whole-grid payload makes the counter fail", code != 0 and failed,
		f"exit={code} rows_sent={'20' if 'rows_sent=20' in output else '5'}")


def control_client_projection():
	tree = build_tree("client-projection")
	patch_file(
		os.path.join(tree, f"{CONTROLLERS}/transaction.js"),
		"if (!doc_wide && !needs_full_doc) {",
		"if (false) {",
	)

	code, output = node_perf(tree)
	failed = "doc sent on a unit trigger is a projection" in output and "FAIL" in output
	record("client/projection: full document makes the counter fail", code != 0 and failed, f"exit={code}")


def control_server_candidates():
	tree = build_tree("server-candidates")
	base_version(UTILS, os.path.join(tree, UTILS))

	code, output = python_perf(tree)
	failed = "candidates resolved once per" in output and "sql_calls=36" in output
	record("server/candidates: base utils.py makes the counter fail", code != 0 and failed,
		f"exit={code} sql={'36' if 'sql_calls=36' in output else '6'}")

	code, output = run(
		["python3", MODERN_SELFTEST, "--baseline", "/opt/data/cache/tmp/utils_develop.py", "--fuzz", "200"],
		tree,
	)
	record("server/candidates: modern resolution suite stays green without the patch",
		code == 0 and "checks passed" in output, f"exit={code}")


def control_server_context():
	tree = build_tree("server-context")
	utils_path = os.path.join(tree, UTILS)
	patch_file(utils_path, "\t\tcontext = get_condition_context(doc)\n", "\t\tcontext = doc.as_dict()\n")
	patch_file(
		utils_path,
		"\tcontext = get_condition_context(doc) if doc else None\n",
		"\tcontext = None\n",
	)
	patch_file(
		utils_path,
		'\t\t\t\tif not frappe.safe_eval(rule.condition, None, context):',
		'\t\t\t\tif not frappe.safe_eval(rule.condition, None, doc.as_dict()):',
	)

	code, output = python_perf(tree)
	failed = "condition context built once per document" in output and "as_dict_calls=12" in output
	record("server/context: per-rule context makes the counter fail", code != 0 and failed,
		f"exit={code} as_dict={'12' if 'as_dict_calls=12' in output else '1'}")


def main():
	print(f"checkout : {ROOT}")
	print(f"base     : {BASE_COMMIT}")
	print(f"workdir  : {WORK}")
	print("")

	for control in (
		control_client_debounce,
		control_client_batch,
		control_client_projection,
		control_server_candidates,
		control_server_context,
	):
		control()

	failed = [c for c in CHECKS if not c[1]]
	print("")
	print(f"{len(CHECKS) - len(failed)}/{len(CHECKS)} red controls behaved as expected")
	return 1 if failed else 0


if __name__ == "__main__":
	sys.exit(main())
