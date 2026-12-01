"""Direct-mode tests for RentalDeposit.

Fast, in-memory (~30ms). Leader function only - validator logic is NOT
exercised here (see tests/integration for full consensus). All web/LLM
calls are mocked.
"""

import json

PROPERTY = "2-bed flat, House 8, Road 3, Dhanmondi, Dhaka"
DEPOSIT = 50000  # cents (BDT 500.00)
LEASE_URL = "https://example.com/leases/flat-8"
LEASE_TEXT = "Lease: 12 months from Jan 2026. Deposit BDT 500 refundable on move-out if the flat is returned in good condition, normal wear and tear excepted. Tenant pays for damage beyond normal wear. Cleaning fee BDT 20 only if the flat is left uncleaned."
EVIDENCE_URL = "https://example.com/evidence/flat-8-moveout"
EVIDENCE_TEXT = "Move-out inspection 2026-11-30: walls clean, no damage, kitchen and bathroom in good condition. Meter readings match. No unpaid rent."
SAMPLE_DEDUCTIONS = ["Broken window pane repair: BDT 80."]


def _hex(addr) -> str:
    """Raw 20-byte test address -> 0x-prefixed hex (contract returns checksummed)."""
    return "0x" + bytes(addr).hex()


def _submit(contract, direct_vm, requester, property_desc=PROPERTY,
            deposit_cents=DEPOSIT, lease_url=LEASE_URL,
            lease_text=LEASE_TEXT, evidence_url=EVIDENCE_URL,
            evidence_text=EVIDENCE_TEXT, landlord=None, tenant=None):
    direct_vm.sender = requester
    landlord = _hex(requester) if landlord is None else landlord
    tenant = _hex(requester) if tenant is None else tenant
    return contract.submit_case(
        property_desc, deposit_cents, lease_url, lease_text,
        evidence_url, evidence_text, landlord, tenant,
    )


def _mock_arbitrate(direct_vm, verdict_band, return_percent,
                    deductions=None,
                    rationale="The flat was returned in good condition with no documented damage.",
                    lease_page="Lease page: 12-month lease, deposit refundable, normal wear excepted.",
                    evidence_page="Move-out inspection: walls clean, no damage, no unpaid rent."):
    # NOTE (genlayer-test 0.30): mock_llm auto-parses a JSON-string mock into
    # a dict, but the v0.4 SDK's exec_prompt(response_format="json") expects
    # the LLM to return JSON *text*, so the payload must be double-encoded:
    # the mock layer parses once (back to JSON text) and the SDK parses again.
    direct_vm.mock_web(
        r".*example\.com/leases/flat-8.*",
        {"status": 200, "body": lease_page},
    )
    direct_vm.mock_web(
        r".*example\.com/evidence/flat-8-moveout.*",
        {"status": 200, "body": evidence_page},
    )
    payload = {
        "verdict_band": verdict_band,
        "return_percent": return_percent,
        "deductions": SAMPLE_DEDUCTIONS if deductions is None else deductions,
        "rationale": rationale,
    }
    direct_vm.mock_llm(
        r".*arbitrating a rental deposit.*",
        json.dumps(json.dumps(payload)),
    )


def test_submit_case(direct_vm, direct_deploy, direct_alice, direct_bob):
    contract = direct_deploy("contracts/rentaldeposit.py")

    case_id = _submit(contract, direct_vm, direct_alice,
                      landlord=_hex(direct_alice), tenant=_hex(direct_bob))
    assert case_id == "case_0"
    assert contract.get_case_count() == 1

    c = contract.get_case(case_id)
    assert c["submitter"].lower() == _hex(direct_alice).lower()
    assert c["property_desc"] == PROPERTY
    assert c["deposit_cents"] == DEPOSIT
    assert c["lease_terms_url"] == LEASE_URL
    assert c["lease_terms_text"] == LEASE_TEXT
    assert c["evidence_url"] == EVIDENCE_URL
    assert c["evidence_text"] == EVIDENCE_TEXT
    assert c["landlord"].lower() == _hex(direct_alice).lower()
    assert c["tenant"].lower() == _hex(direct_bob).lower()
    assert c["status"] == "OPEN"
    assert c["verdict_band"] == ""
    assert c["return_percent"] == 0
    assert c["deductions"] == []
    assert c["rationale"] == ""
    assert c["arbitrated_ts"] == 0

    listed = contract.list_cases()
    assert len(listed["cases"]) == 1
    assert listed["cases"][0]["id"] == "case_0"

    # A second submitter (bob) can submit too - anyone may submit
    case_id2 = _submit(contract, direct_vm, direct_bob,
                       landlord=_hex(direct_bob), tenant=_hex(direct_alice))
    assert case_id2 == "case_1"
    assert contract.get_case_count() == 2
    assert contract.get_case("case_1")["submitter"].lower() == _hex(direct_bob).lower()


def test_submit_case_text_only(direct_vm, direct_deploy, direct_alice, direct_bob):
    """A case with text only (no URLs) submits fine."""
    contract = direct_deploy("contracts/rentaldeposit.py")
    case_id = _submit(contract, direct_vm, direct_alice,
                      lease_url="", evidence_url="",
                      landlord=_hex(direct_alice), tenant=_hex(direct_bob))
    c = contract.get_case(case_id)
    assert c["lease_terms_url"] == ""
    assert c["evidence_url"] == ""
    assert c["status"] == "OPEN"


def test_submit_case_url_only(direct_vm, direct_deploy, direct_alice, direct_bob):
    """A case with URLs only (no text) submits fine."""
    contract = direct_deploy("contracts/rentaldeposit.py")
    case_id = _submit(contract, direct_vm, direct_alice,
                      lease_text="", evidence_text="",
                      landlord=_hex(direct_alice), tenant=_hex(direct_bob))
    c = contract.get_case(case_id)
    assert c["lease_terms_text"] == ""
    assert c["evidence_text"] == ""
    assert c["status"] == "OPEN"


def test_submit_case_validation(direct_vm, direct_deploy, direct_alice, direct_bob):
    contract = direct_deploy("contracts/rentaldeposit.py")
    direct_vm.sender = direct_alice
    L = _hex(direct_alice)
    T = _hex(direct_bob)

    with direct_vm.expect_revert("[EXPECTED] Property description is empty"):
        contract.submit_case("   ", DEPOSIT, LEASE_URL, LEASE_TEXT, EVIDENCE_URL, EVIDENCE_TEXT, L, T)
    with direct_vm.expect_revert("[EXPECTED] Property description too long"):
        contract.submit_case("x" * 501, DEPOSIT, LEASE_URL, LEASE_TEXT, EVIDENCE_URL, EVIDENCE_TEXT, L, T)
    with direct_vm.expect_revert("[EXPECTED] Deposit must be > 0"):
        contract.submit_case(PROPERTY, 0, LEASE_URL, LEASE_TEXT, EVIDENCE_URL, EVIDENCE_TEXT, L, T)
    with direct_vm.expect_revert("[EXPECTED] Provide lease terms URL and/or text"):
        contract.submit_case(PROPERTY, DEPOSIT, "", "", EVIDENCE_URL, EVIDENCE_TEXT, L, T)
    with direct_vm.expect_revert("[EXPECTED] Provide evidence URL and/or text"):
        contract.submit_case(PROPERTY, DEPOSIT, LEASE_URL, LEASE_TEXT, "", "", L, T)
    with direct_vm.expect_revert("[EXPECTED] Lease terms URL must be http(s)"):
        contract.submit_case(PROPERTY, DEPOSIT, "ftp://example.com/lease", "", EVIDENCE_URL, EVIDENCE_TEXT, L, T)
    with direct_vm.expect_revert("[EXPECTED] Evidence URL must be http(s)"):
        contract.submit_case(PROPERTY, DEPOSIT, LEASE_URL, LEASE_TEXT, "ftp://example.com/ev", "", L, T)
    with direct_vm.expect_revert("[EXPECTED] Lease terms text too long"):
        contract.submit_case(PROPERTY, DEPOSIT, "", "x" * 8001, EVIDENCE_URL, EVIDENCE_TEXT, L, T)
    with direct_vm.expect_revert("[EXPECTED] Evidence text too long"):
        contract.submit_case(PROPERTY, DEPOSIT, LEASE_URL, LEASE_TEXT, "", "x" * 8001, L, T)
    with direct_vm.expect_revert("[EXPECTED] Landlord must be a 0x address"):
        contract.submit_case(PROPERTY, DEPOSIT, LEASE_URL, LEASE_TEXT, EVIDENCE_URL, EVIDENCE_TEXT, "alice", T)
    with direct_vm.expect_revert("[EXPECTED] Tenant must be a 0x address"):
        contract.submit_case(PROPERTY, DEPOSIT, LEASE_URL, LEASE_TEXT, EVIDENCE_URL, EVIDENCE_TEXT, L, "bob")
    with direct_vm.expect_revert("[EXPECTED] Landlord and tenant must differ"):
        contract.submit_case(PROPERTY, DEPOSIT, LEASE_URL, LEASE_TEXT, EVIDENCE_URL, EVIDENCE_TEXT, L, L)
    with direct_vm.expect_revert("[EXPECTED] Case not found: case_99"):
        contract.get_case("case_99")


def test_arbitrate_case_partial(direct_vm, direct_deploy, direct_alice, direct_bob):
    contract = direct_deploy("contracts/rentaldeposit.py")
    case_id = _submit(contract, direct_vm, direct_alice,
                      landlord=_hex(direct_alice), tenant=_hex(direct_bob))

    # Cannot arbitrate a case that does not exist
    with direct_vm.expect_revert("[EXPECTED] Case not found: case_99"):
        contract.arbitrate_case("case_99")

    _mock_arbitrate(direct_vm, "partial_return", 80)
    result = contract.arbitrate_case(case_id)
    assert result["verdict_band"] == "partial_return"
    assert result["return_percent"] == 80
    assert result["deductions"] == SAMPLE_DEDUCTIONS
    assert "good condition" in result["rationale"]
    c = contract.get_case(case_id)
    assert c["status"] == "ARBITRATED"
    assert c["verdict_band"] == "partial_return"
    assert c["return_percent"] == 80
    assert c["arbitrated_ts"] > 0

    # Arbitrating twice reverts
    with direct_vm.expect_revert("[EXPECTED] Case is not open"):
        contract.arbitrate_case(case_id)


def test_arbitrate_case_all_bands(direct_vm, direct_deploy, direct_alice, direct_bob):
    contract = direct_deploy("contracts/rentaldeposit.py")
    ids = [_submit(contract, direct_vm, direct_alice,
                   landlord=_hex(direct_alice), tenant=_hex(direct_bob)) for _ in range(3)]

    # full_return: 100%, no deductions
    _mock_arbitrate(direct_vm, "full_return", 100, deductions=[])
    result = contract.arbitrate_case(ids[0])
    assert result["verdict_band"] == "full_return"
    assert result["return_percent"] == 100
    assert result["deductions"] == []

    # no_return: 0%
    direct_vm.clear_mocks()
    _mock_arbitrate(direct_vm, "no_return", 0,
                    deductions=["Unpaid rent BDT 500.", "Severe wall damage BDT 300."])
    result = contract.arbitrate_case(ids[1])
    assert result["verdict_band"] == "no_return"
    assert result["return_percent"] == 0
    assert len(result["deductions"]) == 2

    # partial_return: mid percent
    direct_vm.clear_mocks()
    _mock_arbitrate(direct_vm, "partial_return", 55)
    result = contract.arbitrate_case(ids[2])
    assert result["verdict_band"] == "partial_return"
    assert result["return_percent"] == 55
    assert contract.get_case(ids[2])["status"] == "ARBITRATED"


def test_arbitrate_case_percent_boundaries(direct_vm, direct_deploy, direct_alice, direct_bob):
    """Return percent boundaries: 0, 1, 99, 100 all store fine."""
    contract = direct_deploy("contracts/rentaldeposit.py")
    ids = [_submit(contract, direct_vm, direct_alice,
                   landlord=_hex(direct_alice), tenant=_hex(direct_bob)) for _ in range(4)]
    for case_id, band, pct in [
        (ids[0], "no_return", 0),
        (ids[1], "partial_return", 1),
        (ids[2], "partial_return", 99),
        (ids[3], "full_return", 100),
    ]:
        direct_vm.clear_mocks()
        _mock_arbitrate(direct_vm, band, pct, deductions=[])
        result = contract.arbitrate_case(case_id)
        assert result["verdict_band"] == band, (band, result)
        assert result["return_percent"] == pct, (pct, result)


def test_arbitrate_case_llm_validation(direct_vm, direct_deploy, direct_alice, direct_bob):
    """Invalid band, out-of-range percent and missing fields are LLM errors."""
    contract = direct_deploy("contracts/rentaldeposit.py")
    case_id = _submit(contract, direct_vm, direct_alice,
                      landlord=_hex(direct_alice), tenant=_hex(direct_bob))

    # Invalid verdict band
    _mock_arbitrate(direct_vm, "half_return", 50)
    with direct_vm.expect_revert("[LLM_ERROR] Invalid verdict_band: half_return"):
        contract.arbitrate_case(case_id)

    # Percent above 100
    direct_vm.clear_mocks()
    _mock_arbitrate(direct_vm, "full_return", 120)
    with direct_vm.expect_revert("[LLM_ERROR] 'return_percent' out of range 0-100"):
        contract.arbitrate_case(case_id)

    # Percent below 0
    direct_vm.clear_mocks()
    _mock_arbitrate(direct_vm, "no_return", -10)
    with direct_vm.expect_revert("[LLM_ERROR] 'return_percent' out of range 0-100"):
        contract.arbitrate_case(case_id)

    # Missing verdict band
    direct_vm.clear_mocks()
    direct_vm.mock_web(r".*example\.com/leases/flat-8.*", {"status": 200, "body": "Lease page."})
    direct_vm.mock_web(r".*example\.com/evidence/flat-8-moveout.*", {"status": 200, "body": "Evidence page."})
    direct_vm.mock_llm(
        r".*arbitrating a rental deposit.*",
        json.dumps(json.dumps({"return_percent": 80, "deductions": [], "rationale": "Looks fine."})),
    )
    with direct_vm.expect_revert("[LLM_ERROR] Missing 'verdict_band'"):
        contract.arbitrate_case(case_id)

    # Missing return_percent
    direct_vm.clear_mocks()
    direct_vm.mock_web(r".*example\.com/leases/flat-8.*", {"status": 200, "body": "Lease page."})
    direct_vm.mock_web(r".*example\.com/evidence/flat-8-moveout.*", {"status": 200, "body": "Evidence page."})
    direct_vm.mock_llm(
        r".*arbitrating a rental deposit.*",
        json.dumps(json.dumps({"verdict_band": "full_return", "deductions": [], "rationale": "Looks fine."})),
    )
    with direct_vm.expect_revert("[LLM_ERROR] Missing 'return_percent'"):
        contract.arbitrate_case(case_id)

    # Too many deductions
    direct_vm.clear_mocks()
    _mock_arbitrate(direct_vm, "partial_return", 50, deductions=[f"deduction {i}" for i in range(11)])
    with direct_vm.expect_revert("[LLM_ERROR] Too many deductions: 11"):
        contract.arbitrate_case(case_id)


def test_close_case(direct_vm, direct_deploy, direct_alice, direct_bob, direct_owner):
    contract = direct_deploy("contracts/rentaldeposit.py")
    case_id = _submit(contract, direct_vm, direct_alice,
                      landlord=_hex(direct_alice), tenant=_hex(direct_bob))

    # The submitter (alice) is NOT the contract owner here (deployer is the
    # default test account), so closing as alice must revert
    direct_vm.sender = direct_alice
    with direct_vm.expect_revert("[EXPECTED] Only the owner can close a case"):
        contract.close_case(case_id)

    # Owner closes an OPEN case
    direct_vm.sender = direct_owner
    contract.close_case(case_id)
    assert contract.get_case(case_id)["status"] == "CLOSED"

    # Cannot close twice
    with direct_vm.expect_revert("[EXPECTED] Case is already closed"):
        contract.close_case(case_id)

    # A closed case cannot be arbitrated
    with direct_vm.expect_revert("[EXPECTED] Case is not open"):
        contract.arbitrate_case(case_id)


def test_close_after_arbitration(direct_vm, direct_deploy, direct_alice, direct_owner, direct_bob):
    contract = direct_deploy("contracts/rentaldeposit.py")
    case_id = _submit(contract, direct_vm, direct_alice,
                      landlord=_hex(direct_alice), tenant=_hex(direct_bob))
    _mock_arbitrate(direct_vm, "partial_return", 80)
    result = contract.arbitrate_case(case_id)
    assert result["verdict_band"] == "partial_return"

    # Owner closes after arbitration; the verdict and percent are kept
    direct_vm.sender = direct_owner
    contract.close_case(case_id)
    c = contract.get_case(case_id)
    assert c["status"] == "CLOSED"
    assert c["verdict_band"] == "partial_return"
    assert c["return_percent"] == 80
    assert c["deductions"] == SAMPLE_DEDUCTIONS


def test_withdraw_case(direct_vm, direct_deploy, direct_alice, direct_bob):
    contract = direct_deploy("contracts/rentaldeposit.py")
    case_id = _submit(contract, direct_vm, direct_alice,
                      landlord=_hex(direct_alice), tenant=_hex(direct_bob))

    # Someone else (bob) cannot withdraw alice's case
    direct_vm.sender = direct_bob
    with direct_vm.expect_revert("[EXPECTED] Only the submitter can withdraw a case"):
        contract.withdraw_case(case_id)

    # The submitter withdraws their own open case
    direct_vm.sender = direct_alice
    contract.withdraw_case(case_id)
    assert contract.get_case(case_id)["status"] == "WITHDRAWN"

    # A withdrawn case cannot be arbitrated or withdrawn again
    with direct_vm.expect_revert("[EXPECTED] Case is not open"):
        contract.arbitrate_case(case_id)
    with direct_vm.expect_revert("[EXPECTED] Only an open case can be withdrawn"):
        contract.withdraw_case(case_id)

    # An arbitrated case cannot be withdrawn
    case_id2 = _submit(contract, direct_vm, direct_alice,
                       landlord=_hex(direct_alice), tenant=_hex(direct_bob))
    _mock_arbitrate(direct_vm, "full_return", 100, deductions=[])
    contract.arbitrate_case(case_id2)
    with direct_vm.expect_revert("[EXPECTED] Only an open case can be withdrawn"):
        contract.withdraw_case(case_id2)
