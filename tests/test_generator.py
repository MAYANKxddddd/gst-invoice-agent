"""The eval data itself has to be right: the rules must agree with every label."""

import pytest
from generate import FAULTS, TODAY, make_cases

from invoice_agent.checks import run_checks
from invoice_agent.extract import read_document

CASES = make_cases("dev") + make_cases("test")
IMPLIED = {"supplier-gstin": {"unknown-vendor", "po-vendor"}}


@pytest.mark.parametrize("case", CASES, ids=lambda c: c.name)
def test_perfect_reading_gives_exactly_the_expected_finding(case):
    source = read_document(case.pdf)
    found = run_checks(case.printed, source, case.history, our_gstin=case.our_gstin, today=TODAY)
    codes = {f.code for f in found} - IMPLIED.get(case.expected, set())
    assert codes == ({case.expected} if case.expected else set())


def test_every_fault_is_covered():
    assert {c.expected for c in CASES} == {"", *FAULTS}
