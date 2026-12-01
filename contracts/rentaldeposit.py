# { "Depends": "py-genlayer:kzybg95x1gn21dw72m7hyg0maaap04n4nx55j9yt6fkdqxtz6bz0" }

"""RentalDeposit - rental deposit return arbitration by GenLayer consensus.

Anyone submits a rental deposit case: a property description, the
deposit amount in cents, the lease terms (URL and/or text), the
evidence (URL and/or text - photos, inspection reports, messages),
and the landlord and tenant addresses. Anyone can then trigger
arbitration. The leader fetches the lease terms and evidence pages
(when URLs are given) and an LLM decides how much of the deposit
must be returned, returning strict JSON: a verdict band
(full_return, partial_return, or no_return), a return_percent
0-100, a list of deductions, and a rationale.

Every validator independently re-fetches the same pages and re-runs
the same judgment; the arbitration is accepted ONLY on an exact
verdict-band match (with return_percent within +/-15 points), so no
single leader can set an outcome alone. Deductions and rationale
may differ.

State machine:
    OPEN -> ARBITRATED  (consensus arbitration stored)
    OPEN -> CLOSED      (contract owner closes the case)
    ARBITRATED -> CLOSED (contract owner closes after arbitration)
    OPEN -> WITHDRAWN   (the submitter withdraws their own case)

No money moves in this contract at all: no GEN transfers, no
payments, no payable methods, no escrow. The arbitration is
advisory and on-record only - the same contract serves any rental
deposit case because the lease terms, the evidence, the property,
and the parties are per-case inputs, not hard-coded prompts.
"""

import json
import re
from dataclasses import dataclass
from datetime import datetime, timezone

import genlayer as gl
from genlayer import *
from genlayer.storage import DynArray, TreeMap, allow

# ---------------------------------------------------------------------------
# Error classification (validators compare these prefixes, see _handle_leader_error)
# ---------------------------------------------------------------------------
ERROR_EXPECTED = "[EXPECTED]"  # Business logic (deterministic) - exact match required
ERROR_EXTERNAL = "[EXTERNAL]"  # External API 4xx (deterministic) - exact match required
ERROR_TRANSIENT = "[TRANSIENT]"  # Network/5xx (non-deterministic) - agree if both transient
ERROR_LLM = "[LLM_ERROR]"  # LLM misbehavior - always disagree, force rotation

MAX_DESC_LEN = 500
MAX_URL_LEN = 500
MAX_TEXT_LEN = 8000
MAX_DEDUCTIONS = 10
PAGE_CHARS = 12000
VERDICT_BANDS = ("full_return", "partial_return", "no_return")


@allow
@dataclass
class Case:
    id: str
    submitter: Address
    property_desc: str
    deposit_cents: u256
    lease_terms_url: str
    lease_terms_text: str
    evidence_url: str
    evidence_text: str
    landlord: Address
    tenant: Address
    status: str  # OPEN | ARBITRATED | CLOSED | WITHDRAWN
    verdict_band: str  # "" | full_return | partial_return | no_return
    return_percent: u256
    deductions_json: str  # JSON array of strings
    rationale: str
    created_ts: u256
    arbitrated_ts: u256


class RentalDeposit(gl.contract.Contract):
    owner: Address
    case_count: u256
    cases: TreeMap[str, Case]
    case_ids: DynArray[str]

    def __init__(self):
        self.owner = gl.message.sender_address
        self.case_count = u256(0)

    # ------------------------------------------------------------------
    # Helpers (deterministic)
    # ------------------------------------------------------------------
    def _now(self) -> u256:
        return u256(int(datetime.now(timezone.utc).timestamp()))

    def _get_case(self, case_id: str) -> Case:
        if case_id not in self.cases:
            raise gl.vm.UserError(
                f"{ERROR_EXPECTED} Case not found: {case_id}"
            )
        return self.cases[case_id]

    def _case_to_dict(self, c: Case) -> dict:
        try:
            deductions = json.loads(c.deductions_json) if c.deductions_json else []
        except Exception:
            deductions = []
        return {
            "id": c.id,
            "submitter": c.submitter.as_hex,
            "property_desc": c.property_desc,
            "deposit_cents": int(c.deposit_cents),
            "lease_terms_url": c.lease_terms_url,
            "lease_terms_text": c.lease_terms_text,
            "evidence_url": c.evidence_url,
            "evidence_text": c.evidence_text,
            "landlord": c.landlord.as_hex,
            "tenant": c.tenant.as_hex,
            "status": c.status,
            "verdict_band": c.verdict_band,
            "return_percent": int(c.return_percent),
            "deductions": deductions,
            "rationale": c.rationale,
            "created_ts": int(c.created_ts),
            "arbitrated_ts": int(c.arbitrated_ts),
        }

    def _fetch_page(self, url: str) -> str:
        """Fetch one URL, classifying failures for consensus."""
        res = gl.nondet.web.get(url)
        if res.status == 200:
            pass
        elif 400 <= res.status < 500:
            raise gl.vm.UserError(f"{ERROR_EXTERNAL} URL returned {res.status}: {url}")
        else:
            raise gl.vm.UserError(f"{ERROR_TRANSIENT} URL returned {res.status}: {url}")
        try:
            return res.body.decode("utf-8", errors="ignore")[:PAGE_CHARS]
        except Exception:
            raise gl.vm.UserError(f"{ERROR_TRANSIENT} Page undecodable: {url}")

    def _parse_arbitration(self, raw) -> dict:
        """Defensively parse the LLM arbitration JSON (dict or raw string)."""
        if isinstance(raw, dict):
            data = raw
        elif isinstance(raw, str):
            text = raw
            first = text.find("{")
            last = text.rfind("}")
            if first < 0 or last < 0:
                raise gl.vm.UserError(f"{ERROR_LLM} LLM returned no JSON object")
            text = text[first : last + 1]
            text = re.sub(r",(?!\s*?[\{\[\"\'\w])", "", text)
            try:
                data = json.loads(text)
            except Exception:
                raise gl.vm.UserError(f"{ERROR_LLM} LLM JSON unparsable")
        else:
            raise gl.vm.UserError(f"{ERROR_LLM} LLM returned non-dict: {type(raw)}")

        if not isinstance(data, dict):
            raise gl.vm.UserError(f"{ERROR_LLM} LLM JSON is not an object")

        verdict_band = data.get("verdict_band")
        if verdict_band is None:
            for alt in ("verdict", "result", "decision", "band"):
                if alt in data:
                    verdict_band = data[alt]
                    break
        if verdict_band is None:
            raise gl.vm.UserError(
                f"{ERROR_LLM} Missing 'verdict_band'. Keys: {list(data.keys())}"
            )
        if not isinstance(verdict_band, str):
            verdict_band = str(verdict_band)
        verdict_band = verdict_band.strip().lower()
        if verdict_band not in VERDICT_BANDS:
            raise gl.vm.UserError(
                f"{ERROR_LLM} Invalid verdict_band: {verdict_band}"
            )

        return_percent = data.get("return_percent")
        if return_percent is None:
            for alt in ("percent", "return_percentage", "percentage"):
                if alt in data:
                    return_percent = data[alt]
                    break
        if return_percent is None:
            raise gl.vm.UserError(
                f"{ERROR_LLM} Missing 'return_percent'. Keys: {list(data.keys())}"
            )
        try:
            percent_int = int(round(float(str(return_percent).strip())))
        except (ValueError, TypeError):
            raise gl.vm.UserError(
                f"{ERROR_LLM} Non-numeric 'return_percent': {return_percent}"
            )
        if percent_int < 0 or percent_int > 100:
            raise gl.vm.UserError(
                f"{ERROR_LLM} 'return_percent' out of range 0-100: {percent_int}"
            )

        deductions = data.get("deductions")
        if deductions is None:
            deductions = []
        if not isinstance(deductions, list):
            raise gl.vm.UserError(f"{ERROR_LLM} 'deductions' is not a list")
        if len(deductions) > MAX_DEDUCTIONS:
            raise gl.vm.UserError(
                f"{ERROR_LLM} Too many deductions: {len(deductions)}"
            )
        clean_deductions = []
        for d in deductions:
            if not isinstance(d, str):
                d = str(d)
            clean_deductions.append(d[:500])

        rationale = data.get("rationale")
        if rationale is None:
            rationale = ""
        if not isinstance(rationale, str):
            rationale = str(rationale)
        rationale = rationale[:2000]

        return {
            "verdict_band": verdict_band,
            "return_percent": percent_int,
            "deductions": clean_deductions,
            "rationale": rationale,
        }

    def _error_text(self, res) -> str:
        """Extract the message text from a VM Result (v0.4 SDK: UserError carries .data, VMError carries .message)."""
        if isinstance(res, gl.vm.UserError):
            data = res.data
            return data if isinstance(data, str) else str(data)
        msg = getattr(res, "message", None)
        return msg if isinstance(msg, str) else str(res)

    def _handle_leader_error(self, leaders_res, leader_fn) -> bool:
        """Canonical error comparison for validators (see write-contract skill)."""
        leader_msg = self._error_text(leaders_res)
        try:
            leader_fn()
            return False  # Leader errored, validator succeeded - disagree
        except gl.vm.UserError as e:
            validator_msg = self._error_text(e)
            if validator_msg.startswith(ERROR_EXPECTED) or validator_msg.startswith(
                ERROR_EXTERNAL
            ):
                return validator_msg == leader_msg
            if validator_msg.startswith(ERROR_TRANSIENT) and leader_msg.startswith(
                ERROR_TRANSIENT
            ):
                return True
            return False
        except Exception:
            return False

    def _validate_address(self, value: str, label: str) -> Address:
        value = value.strip()
        if not (value.startswith("0x") and len(value) == 42):
            raise gl.vm.UserError(
                f"{ERROR_EXPECTED} {label} must be a 0x address"
            )
        return Address(value)

    def _validate_url(self, url: str, label: str) -> str:
        url = url.strip()
        if len(url) > MAX_URL_LEN:
            raise gl.vm.UserError(f"{ERROR_EXPECTED} {label} too long")
        if len(url) > 0 and not (
            url.startswith("http://") or url.startswith("https://")
        ):
            raise gl.vm.UserError(f"{ERROR_EXPECTED} {label} must be http(s)")
        return url

    # ------------------------------------------------------------------
    # Submit a rental deposit case for arbitration (anyone may submit)
    # ------------------------------------------------------------------
    @gl.public.write
    def submit_case(
        self,
        property_desc: str,
        deposit_cents: u256,
        lease_terms_url: str,
        lease_terms_text: str,
        evidence_url: str,
        evidence_text: str,
        landlord: str,
        tenant: str,
    ) -> str:
        property_desc = property_desc.strip()
        if len(property_desc) == 0:
            raise gl.vm.UserError(f"{ERROR_EXPECTED} Property description is empty")
        if len(property_desc) > MAX_DESC_LEN:
            raise gl.vm.UserError(f"{ERROR_EXPECTED} Property description too long")

        if deposit_cents == u256(0):
            raise gl.vm.UserError(f"{ERROR_EXPECTED} Deposit must be > 0")

        lease_terms_url = self._validate_url(lease_terms_url, "Lease terms URL")
        evidence_url = self._validate_url(evidence_url, "Evidence URL")

        lease_terms_text = lease_terms_text.strip()
        if len(lease_terms_text) > MAX_TEXT_LEN:
            raise gl.vm.UserError(f"{ERROR_EXPECTED} Lease terms text too long")
        evidence_text = evidence_text.strip()
        if len(evidence_text) > MAX_TEXT_LEN:
            raise gl.vm.UserError(f"{ERROR_EXPECTED} Evidence text too long")

        if len(lease_terms_url) == 0 and len(lease_terms_text) == 0:
            raise gl.vm.UserError(
                f"{ERROR_EXPECTED} Provide lease terms URL and/or text"
            )
        if len(evidence_url) == 0 and len(evidence_text) == 0:
            raise gl.vm.UserError(
                f"{ERROR_EXPECTED} Provide evidence URL and/or text"
            )

        landlord_addr = self._validate_address(landlord, "Landlord")
        tenant_addr = self._validate_address(tenant, "Tenant")
        if landlord_addr == tenant_addr:
            raise gl.vm.UserError(
                f"{ERROR_EXPECTED} Landlord and tenant must differ"
            )

        case_id = f"case_{int(self.case_count)}"
        case = Case(
            id=case_id,
            submitter=gl.message.sender_address,
            property_desc=property_desc,
            deposit_cents=deposit_cents,
            lease_terms_url=lease_terms_url,
            lease_terms_text=lease_terms_text,
            evidence_url=evidence_url,
            evidence_text=evidence_text,
            landlord=landlord_addr,
            tenant=tenant_addr,
            status="OPEN",
            verdict_band="",
            return_percent=u256(0),
            deductions_json="",
            rationale="",
            created_ts=self._now(),
            arbitrated_ts=u256(0),
        )
        self.cases[case_id] = case
        self.case_ids.append(case_id)
        self.case_count = self.case_count + u256(1)
        return case_id

    # ------------------------------------------------------------------
    # Arbitrate a rental deposit case by consensus
    # ------------------------------------------------------------------
    @gl.public.write
    def arbitrate_case(self, case_id: str) -> dict:
        case = self._get_case(case_id)
        if case.status != "OPEN":
            raise gl.vm.UserError(
                f"{ERROR_EXPECTED} Case is not open: {case.status}"
            )

        lease_terms_url = case.lease_terms_url
        lease_terms_text = case.lease_terms_text
        evidence_url = case.evidence_url
        evidence_text = case.evidence_text
        property_desc = case.property_desc
        deposit_cents = int(case.deposit_cents)

        def leader_fn() -> dict:
            material_parts = []
            if len(lease_terms_url) > 0:
                material_parts.append(self._fetch_page(lease_terms_url))
            if len(lease_terms_text) > 0:
                material_parts.append(lease_terms_text)
            lease_material = "\n\n".join(material_parts)

            evidence_parts = []
            if len(evidence_url) > 0:
                evidence_parts.append(self._fetch_page(evidence_url))
            if len(evidence_text) > 0:
                evidence_parts.append(evidence_text)
            evidence_material = "\n\n".join(evidence_parts)

            prompt = f"""You are arbitrating a rental deposit return dispute. Judge ONLY from the lease terms and the evidence below; do not assume facts that are not in them. The deposit is {deposit_cents} cents. Decide how much of the deposit the tenant should get back: full_return (the property was returned in good condition and the lease allows no deductions - return 100%), partial_return (some deductions are justified by documented damage or unpaid amounts - return a percentage of the deposit), or no_return (the damage or unpaid amounts equal or exceed the deposit - return 0%). Weigh documented damage with repair costs, unpaid rent or bills, cleaning costs the lease actually allows, normal wear and tear (which is NOT deductible), and whether each claimed deduction is backed by the evidence. Give a return_percent 0-100 that matches the verdict band, a deductions list (strings naming each justified deduction, empty if none), and a one-paragraph rationale. Respond with JSON only, nothing else:
{{"verdict_band": "<full_return|partial_return|no_return>", "return_percent": <0-100>, "deductions": ["<deduction>"], "rationale": "<one paragraph>"}}
Property: {property_desc}
Lease terms:
{lease_material}
Evidence:
{evidence_material}"""
            raw = gl.nondet.exec_prompt(prompt, response_format="json")
            return self._parse_arbitration(raw)

        def validator_fn(leaders_res: gl.vm.Result) -> bool:
            if not isinstance(leaders_res, gl.vm.Return):
                return self._handle_leader_error(leaders_res, leader_fn)
            try:
                mine = leader_fn()
            except gl.vm.UserError:
                return False
            except Exception:
                return False
            leader_data = leaders_res.calldata
            if not isinstance(leader_data, dict):
                return False
            # Agreement rule: the verdict band must match EXACTLY and
            # the return_percent must agree within +/-15 points.
            # Deductions and rationale may differ.
            if leader_data.get("verdict_band") != mine.get("verdict_band"):
                return False
            leader_pct = leader_data.get("return_percent")
            mine_pct = mine.get("return_percent")
            if leader_pct is None or mine_pct is None:
                return False
            if abs(int(leader_pct) - int(mine_pct)) > 15:
                return False
            return True

        result = gl.vm.run_nondet(leader_fn, validator_fn)

        case.verdict_band = result["verdict_band"]
        case.return_percent = u256(result["return_percent"])
        case.deductions_json = json.dumps(result["deductions"])
        case.rationale = result["rationale"]
        case.status = "ARBITRATED"
        case.arbitrated_ts = self._now()
        self.cases[case_id] = case
        return {
            "verdict_band": case.verdict_band,
            "return_percent": case.return_percent,
            "deductions": result["deductions"],
            "rationale": case.rationale,
        }

    # ------------------------------------------------------------------
    # Contract owner closes a case (OPEN or ARBITRATED)
    # ------------------------------------------------------------------
    @gl.public.write
    def close_case(self, case_id: str) -> None:
        case = self._get_case(case_id)
        if gl.message.sender_address != self.owner:
            raise gl.vm.UserError(
                f"{ERROR_EXPECTED} Only the owner can close a case"
            )
        if case.status == "CLOSED":
            raise gl.vm.UserError(f"{ERROR_EXPECTED} Case is already closed")
        if case.status == "WITHDRAWN":
            raise gl.vm.UserError(f"{ERROR_EXPECTED} Case was withdrawn")

        case.status = "CLOSED"
        self.cases[case_id] = case

    # ------------------------------------------------------------------
    # The submitter withdraws their own open case
    # ------------------------------------------------------------------
    @gl.public.write
    def withdraw_case(self, case_id: str) -> None:
        case = self._get_case(case_id)
        if gl.message.sender_address != case.submitter:
            raise gl.vm.UserError(
                f"{ERROR_EXPECTED} Only the submitter can withdraw a case"
            )
        if case.status != "OPEN":
            raise gl.vm.UserError(
                f"{ERROR_EXPECTED} Only an open case can be withdrawn: {case.status}"
            )

        case.status = "WITHDRAWN"
        self.cases[case_id] = case

    # ------------------------------------------------------------------
    # Views
    # ------------------------------------------------------------------
    @gl.public.view
    def get_case(self, case_id: str) -> dict:
        return self._case_to_dict(self._get_case(case_id))

    @gl.public.view
    def list_cases(self) -> dict:
        return {
            "cases": [
                self._case_to_dict(self.cases[cid]) for cid in self.case_ids
            ]
        }

    @gl.public.view
    def get_case_count(self) -> u256:
        return self.case_count
