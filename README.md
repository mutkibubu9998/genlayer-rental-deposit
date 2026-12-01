# RentalDeposit — Rental Deposit Return Arbitration by GenLayer Consensus

A standalone GenLayer Intelligent Contract that arbitrates rental
deposit returns: anyone submits a deposit case (a property
description, the deposit amount in cents, the lease terms as a URL
and/or text, the evidence as a URL and/or text, and the landlord and
tenant addresses), and anyone can trigger arbitration. The leader
fetches the lease terms and evidence pages (when URLs are given) and
an LLM decides how much of the deposit must be returned, returning
strict JSON: a verdict band (`full_return`, `partial_return`, or
`no_return`), a return percent 0–100, a list of deductions, and a
rationale.

**Deployed on StudioNet (fee-charging Studio v0.123 / Consensus v0.6):**
DEPLOYED + VERIFIED 2026-12-01 ~09:35 Dhaka — contract
0x5c1e6d434BAF6fD9B6A472A7A59B00761996Ed12, tx
0x16e722f078095d71985a792c1007cfde3829aa07a1cf8e796cbd61edeabf1386, consensus ACCEPTED (3/5 validators AGREE, 2 idle), receipt
FINALIZED. Schema verified (7 methods), `get_case_count` = 0.
Deploy went through the local forward proxy (127.0.0.1:18080) — see
Deploy section.

## How it works

1. **Anyone submits a deposit case** (`submit_case`): property
   description, deposit in cents, lease terms URL and/or text,
   evidence URL and/or text, landlord and tenant addresses. At
   least one lease source AND at least one evidence source are
   required; URLs must be http(s); the deposit must be > 0; the
   landlord and tenant must differ.
2. **Anyone triggers arbitration** (`arbitrate_case`). The leader
   fetches the lease terms and evidence pages (when URLs are given)
   and an LLM decides the deposit return, returning the verdict
   band, the return percent, the deductions, and the rationale.
3. **Validators independently re-fetch the same pages and re-run
   the same judgment.** The custom comparative validator accepts
   the arbitration only on an exact verdict-band match with the
   return percent within +/-15 points — no single leader can set
   an outcome alone. Deductions and rationale may differ.
4. **The contract owner can close a case** (`close_case`),
   from OPEN or ARBITRATED state. **The submitter can withdraw
   their own open case** (`withdraw_case`).

No money moves in this contract at all: no GEN transfers, no
payments, no payable methods, no escrow. The arbitration is
advisory and on-record only — the same contract serves any rental
deposit case because the lease terms, the evidence, the property,
and the parties are per-case inputs, not hard-coded prompts.

## State machine

```
OPEN ──arbitrate_case (consensus arbitration)──▶ ARBITRATED
  │                                                │
  ├──────────────close_case────────────────────────┘──▶ CLOSED
  │
  └──────────────withdraw_case (submitter)─────────────▶ WITHDRAWN
```

(close_case is owner-only and works from OPEN or ARBITRATED;
withdraw_case is submitter-only and works from OPEN only.)

## Why this is a reusable primitive, not a thin LLM wrapper

- The case, the arbitration, and the state transition are all
  on-chain and gated by independent validator re-verification of
  the same lease and evidence pages — the LLM never decides alone.
- Equivalence is comparative on the decision fields (verdict band
  exact match AND return percent within +/-15); deductions and
  rationale may differ.
- The contract validates each LLM answer (verdict band one of the
  three allowed values, percent an integer 0–100, deductions a
  list of at most 10, all present, with key aliases) — invalid LLM
  output is an LLM error, not a stored arbitration.
- Error classification follows the GenLayer convention
  (`[EXPECTED]` / `[EXTERNAL]` / `[TRANSIENT]` / `[LLM_ERROR]`) so
  validators compare failure paths correctly.
- The contract is generic: one deployment serves any rental
  deposit arbitration.

## Contract methods

| Method | Type | Description |
|---|---|---|
| `submit_case(property_desc, deposit_cents, lease_terms_url, lease_terms_text, evidence_url, evidence_text, landlord, tenant)` | write | Submit a deposit case for arbitration (anyone), returns `case_N` |
| `arbitrate_case(case_id)` | write | Consensus deposit-return arbitration, returns verdict band + return percent + deductions + rationale |
| `close_case(case_id)` | write | Owner closes a case |
| `withdraw_case(case_id)` | write | Submitter withdraws their own open case |
| `get_case(case_id)` | view | Full case record |
| `list_cases()` | view | All cases |
| `get_case_count()` | view | Number of cases |

## Tests

```bash
# Direct mode (fast, in-memory; leader only, mocked web/LLM)
.venv/bin/python -m pytest tests/direct/ -v

# Integration (GLSim, full leader + validator consensus)
.venv/bin/glsim --port 4000 --validators 5
.venv/bin/gltest tests/integration/ -v -s --network localnet
```

(The project venv is shared with the peer-review project
`~/workspace/genlayer/peer-review/.venv` — same toolchain
genlayer-py 0.19.0 / genlayer-test 0.30.0; see `requirements.txt`.)

- Direct: 11 tests — submission + validation, text-only and
  URL-only submission, all three verdict bands, percent boundaries
  (0/1/99/100), LLM validation, close (owner-only), close after
  arbitration, withdraw (submitter-only, OPEN only).
- Integration: 6 tests — full submit → arbitrate partial flow,
  arbitrate full-return flow, arbitrate no-return flow, close
  owner-only + arbitrate of a closed case fails, withdraw
  submitter-only + arbitrate of a withdrawn case fails, arbitrate
  of an unsubmitted case fails.

## Toolchain note — StudioNet is Consensus v0.6 / Studio v0.123

StudioNet is on the v0.6 line (fee-charging). Fee-less deploys are
rejected with `FeeValueMustBeNonZero`, and the old runner hash
(`py-genlayer:1jb45aa8...`) is gone from GenVM v0.6.0. This project
uses:

- Runner: `py-genlayer:kzybg95x1gn21dw72m7hyg0maaap04n4nx55j9yt6fkdqxtz6bz0`
- genlayer-py 0.19.0 / genlayer-test 0.30.0, CLI 0.40.0.
- v0.4 SDK API changes applied to the contract: `import genlayer as gl`
  plus `from genlayer.storage import DynArray, TreeMap, allow`;
  `@allow` replaces `@allow_storage`; `gl.contract.Contract` replaces
  `gl.Contract`; `gl.vm.run_nondet` replaces `run_nondet_unsafe`;
  `gl.vm.UserError` carries `.data`, not `.message`.
- `genvm-lint` 0.11.0 (latest on PyPI) cannot validate the new runner
  (its SDK loader looks for a `.tar` runner that no longer exists):
  AST lint passes 3/3, SDK validation errors with E101. The direct +
  integration tests running on the real GenVM v0.6.0 runner are the
  effective validation until a newer linter ships. Note: on this VM the
  user-site `genvm-lint` lost its module path after a VM restart; run
  it as `PYTHONPATH=$HOME/.local/lib/python3.12/site-packages python3
  ~/.local/bin/genvm-lint check contracts/rentaldeposit.py`.
  The contract file is pure ASCII, verified with `file` before testing.
- Test-harness workarounds for this toolchain pair (documented in the
  test files): direct + GLSim LLM mocks must double-encode the JSON
  payload (the mock layer auto-parses JSON once, the SDK parses again);
  the integration conftest patches `make_calldata_object` to the legacy
  `{"method": ...}` shape because the GLSim bundled with genlayer-test
  0.30.0 rejects the `{"": ...}` shape with "No method in calldata".

## Deploy (StudioNet, Consensus v0.6 — fee-charging, 0 GEN still works)

Studio v0.123 charges protocol fees, but a 0-GEN account can still
deploy: Studio credits the fee shortfall before debiting it, and unused
budget is refunded at finalization. Every deploy must carry a fee
distribution. The deploy below uses the distribution from StudioNet's
own `sim_getFeeConfig` defaults, with `executionBudgetPerRound` raised
to 10x the floor: the floor budget (78,852,000,000,000) fails the deploy
(leader execution runs out of budget — the deploy consumes
78,999,000,000,000), while 788,520,000,000,000 succeeds (verified on
the TranslationCheck deploy 2026-11-25, the PeerReview deploy
2026-11-26, the ResumeScreen deploy 2026-11-27, the DisputeResolve
deploy 2026-11-28, the ContractReview deploy 2026-11-29 and the
JobPostCheck deploy 2026-11-30).

```bash
genlayer network set studionet
printf '%s\n' "$(cat ~/workspace/genlayer/.builder-account-password)" | genlayer deploy \
  --contract contracts/rentaldeposit.py \
  --fees '{"distribution":{"leaderTimeunitsAllocation":"100","validatorTimeunitsAllocation":"200","appealRounds":"0","executionBudgetPerRound":"788520000000000","executionConsumed":"0","totalMessageFees":"0","rotations":["0"],"maxPriceGenPerTimeUnit":"2","storageFeeMaxGasPrice":"300000000","receiptFeeMaxGasPrice":"300000000"}}'
```

> Note: pipe the password with a trailing newline (`printf '%s\n'`)
> — piping the file with `cat` alone (no newline) makes the CLI reject
> the password as invalid. The deploy was done with the CLI 0.40.0
> command shown here.

> Deploy note: the VM egress proxy is too slow (10–16s/request) for
> the CLI's 5s proxy-tunnel timeout, so direct deploys fail with
> `Connection to establish proxy tunnel timed out after 5000ms`
> reading the Studio chain id from https://studio.genlayer.com/api.
> Deploy through the local forward proxy
> (~/workspace/shot/forward.mjs, port 18080): start it with
> `node ~/workspace/shot/forward.mjs` and set HTTPS_PROXY /
> HTTP_PROXY / ALL_PROXY to http://127.0.0.1:18080 first.

`fee-profile.json` was generated by `gltest --fee-profile` against local
GLSim, but local GLSim has fees disabled so it measures all zeros; its
`deploy` entry was then set to the values that succeeded on StudioNet
(see above). Method entries remain the local (zero) measurements.

## License

MIT — see [LICENSE](LICENSE).
