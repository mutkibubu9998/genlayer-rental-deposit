"""Integration tests for RentalDeposit against GLSim (localnet).

Full consensus: leader + validators run the arbitration with mocked
web/LLM responses (via transaction_context), so no real LLM API key is
needed.

Requires a running simulator: glsim --port 4000 --validators 5
Run: gltest tests/integration/ -v -s --network localnet
"""

import json
import urllib.request

from gltest import create_accounts, get_contract_factory
from gltest.assertions import tx_execution_failed, tx_execution_succeeded

PROPERTY = "2-bed flat, House 8, Road 3, Dhanmondi, Dhaka"
DEPOSIT = 50000
LEASE_URL = "https://example.com/leases/flat-8"
LEASE_TEXT = "Lease: 12 months from Jan 2026. Deposit BDT 500 refundable on move-out if the flat is returned in good condition, normal wear and tear excepted. Tenant pays for damage beyond normal wear."
EVIDENCE_URL = "https://example.com/evidence/flat-8-moveout"
EVIDENCE_TEXT = "Move-out inspection 2026-11-30: walls clean, no damage, kitchen and bathroom in good condition. Meter readings match. No unpaid rent."
GLSIM_URL = "http://127.0.0.1:4000/api"


def _rpc(method, params):
    body = json.dumps(
        {"jsonrpc": "2.0", "id": 1, "method": method, "params": params}
    ).encode()
    req = urllib.request.Request(
        GLSIM_URL, data=body, headers={"Content-Type": "application/json"}
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        payload = json.loads(resp.read())
    if "error" in payload:
        raise RuntimeError(f"GLSim RPC {method} failed: {payload['error']}")
    return payload["result"]


def _arbitrate_context(verdict_band, return_percent, deductions=None):
    """Mocks for arbitrate_case: lease + evidence pages and the LLM verdict."""
    payload = {
        "verdict_band": verdict_band,
        "return_percent": return_percent,
        "deductions": ["Broken window pane repair: BDT 80."] if deductions is None else deductions,
        "rationale": "The flat was returned in good condition with no documented damage.",
    }
    return {
        "validators": [
            {
                "plugin_config": {
                    "mock_web_response": {
                        "nondet_web_request": {
                            LEASE_URL: {
                                "status": 200,
                                "body": "Lease page: 12-month lease, deposit refundable, normal wear excepted.",
                            },
                            EVIDENCE_URL: {
                                "status": 200,
                                "body": "Move-out inspection: walls clean, no damage, no unpaid rent.",
                            },
                        }
                    },
                    "mock_response": {
                        "response": {
                            # NOTE (genlayer-test 0.30): the mock layer
                            # auto-parses a JSON-string mock into a dict,
                            # but exec_prompt(response_format="json")
                            # expects the LLM to return JSON *text*, so the
                            # payload is double-encoded here (see direct
                            # tests for the same workaround).
                            ".*arbitrating a rental deposit.*": json.dumps(
                                json.dumps(payload)
                            )
                        }
                    },
                }
            }
        ],
    }


def _deploy():
    factory = get_contract_factory("RentalDeposit")
    contract = factory.deploy(args=[])
    alice, bob = create_accounts(2)
    return contract, alice, bob


def _submit(contract, reporter, landlord, tenant):
    receipt = contract.connect(reporter).submit_case(
        args=[PROPERTY, DEPOSIT, LEASE_URL, LEASE_TEXT,
              EVIDENCE_URL, EVIDENCE_TEXT, landlord.address, tenant.address]
    ).transact()
    assert tx_execution_succeeded(receipt)
    return "case_0"


def test_full_flow_submit_arbitrate_partial():
    contract, alice, bob = _deploy()
    case_id = _submit(contract, alice, alice, bob)

    case = contract.get_case(args=[case_id]).call()
    assert case["status"] == "OPEN"
    assert case["lease_terms_url"] == LEASE_URL
    assert case["evidence_url"] == EVIDENCE_URL
    assert case["property_desc"] == PROPERTY
    assert case["deposit_cents"] == DEPOSIT
    assert contract.get_case_count(args=[]).call() == 1

    # Arbitrate with mocked lease + evidence pages and LLM verdict (full consensus)
    receipt = contract.arbitrate_case(args=[case_id]).transact(
        transaction_context=_arbitrate_context("partial_return", 80)
    )
    assert tx_execution_succeeded(receipt)
    case = contract.get_case(args=[case_id]).call()
    assert case["status"] == "ARBITRATED"
    assert case["verdict_band"] == "partial_return"
    assert case["return_percent"] == 80
    assert case["deductions"] == ["Broken window pane repair: BDT 80."]
    assert "good condition" in case["rationale"]
    assert case["arbitrated_ts"] > 0


def test_full_flow_arbitrate_full_return():
    contract, alice, bob = _deploy()
    case_id = _submit(contract, alice, alice, bob)

    receipt = contract.arbitrate_case(args=[case_id]).transact(
        transaction_context=_arbitrate_context("full_return", 100, deductions=[])
    )
    assert tx_execution_succeeded(receipt)
    case = contract.get_case(args=[case_id]).call()
    assert case["status"] == "ARBITRATED"
    assert case["verdict_band"] == "full_return"
    assert case["return_percent"] == 100
    assert case["deductions"] == []


def test_full_flow_arbitrate_no_return():
    contract, alice, bob = _deploy()
    case_id = _submit(contract, alice, alice, bob)

    receipt = contract.arbitrate_case(args=[case_id]).transact(
        transaction_context=_arbitrate_context(
            "no_return", 0,
            deductions=["Unpaid rent BDT 500.", "Severe wall damage BDT 300."],
        )
    )
    assert tx_execution_succeeded(receipt)
    case = contract.get_case(args=[case_id]).call()
    assert case["status"] == "ARBITRATED"
    assert case["verdict_band"] == "no_return"
    assert case["return_percent"] == 0
    assert case["deductions"] == ["Unpaid rent BDT 500.", "Severe wall damage BDT 300."]


def test_close_case_owner_only_and_arbitrate_closed_fails():
    contract, alice, bob = _deploy()
    case_id = _submit(contract, alice, alice, bob)

    # Submitter (alice) is not the contract owner - close must fail
    receipt = contract.connect(alice).close_case(args=[case_id]).transact()
    assert tx_execution_failed(receipt)
    assert contract.get_case(args=[case_id]).call()["status"] == "OPEN"

    # Owner (default account) closes the case
    receipt = contract.close_case(args=[case_id]).transact()
    assert tx_execution_succeeded(receipt)
    assert contract.get_case(args=[case_id]).call()["status"] == "CLOSED"

    # A closed case cannot be arbitrated
    receipt = contract.arbitrate_case(args=[case_id]).transact(
        transaction_context=_arbitrate_context("full_return", 100, deductions=[])
    )
    assert tx_execution_failed(receipt)


def test_withdraw_case_submitter_only():
    contract, alice, bob = _deploy()
    case_id = _submit(contract, alice, alice, bob)

    # Someone else (bob) cannot withdraw alice's case
    receipt = contract.connect(bob).withdraw_case(args=[case_id]).transact()
    assert tx_execution_failed(receipt)
    assert contract.get_case(args=[case_id]).call()["status"] == "OPEN"

    # The submitter withdraws their own open case
    receipt = contract.connect(alice).withdraw_case(args=[case_id]).transact()
    assert tx_execution_succeeded(receipt)
    assert contract.get_case(args=[case_id]).call()["status"] == "WITHDRAWN"

    # A withdrawn case cannot be arbitrated
    receipt = contract.arbitrate_case(args=[case_id]).transact(
        transaction_context=_arbitrate_context("full_return", 100, deductions=[])
    )
    assert tx_execution_failed(receipt)


def test_arbitrate_open_only():
    contract, alice, bob = _deploy()

    # Arbitrating a case that was never submitted fails
    receipt = contract.arbitrate_case(args=["case_99"]).transact(
        transaction_context=_arbitrate_context("full_return", 100, deductions=[])
    )
    assert tx_execution_failed(receipt)
