# Checking the standalone evidence review

The frozen gate file and test matrix define 25 obligations in six
dimensions. Some have several mandatory lanes. A successful probe on
one host cannot establish a pass in a missing lane. Assess each lane in
plain language with its actual scope, revisions, artifacts and steps to
reproduce. Leave release decisions with the owner.

The checker must re-read both pinned definitions, reject duplicate keys,
omissions, extra claims and inconsistent totals, and hash the named files
locally. Every observed pass or failure needs a measured receipt and its
context. Missing evidence needs an explicit reason. A group of files
belongs to one measured revision. Never move a result across revisions
by inference. A blocked gate can include observations from another build
if the report names the measured build and the missing case.

Use the frozen precedence FAIL, BLOCKED, NOT TESTED, PASS over required
lanes, gates and dimensions. Explicitly retain older failures. A review
file documents human or engineering judgement. The checker validates structure, references and
arithmetic only. It does not certify that a referenced test was sound.
Keep the production and Atrium permissions out of this tool. Remove the
standalone checker to roll back. It is never invoked from App Engine.
