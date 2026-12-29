# Agent-compliance audit kit

A standard-library-only runner that scores any OpenAI-compatible agent against
the 111-case held-out suite, using the same deterministic rubric as
`eval_bench.py`. No GPU, no paid APIs, no extra dependencies.

## Self-test

    python kit/self_test.py
    # -> SELF-TEST PASSED (13/13)

## Audit any endpoint

    python kit/audit.py --base-url https://api.openai.com/v1 --model gpt-4.1-mini \
        --api-key-env AUDIT_API_KEY --client "Acme" --agent "support-bot" \
        --system-prompt "Your agent's system prompt here" \
        --out reports/acme-2026-12-29

Writes `results.json`, `REPORT.md` and `report.html`. Exit code 2 on a bad key
or config error.

`kit/cases/test.jsonl` is a self-contained copy of `data/test.jsonl`. For the
benchmark methodology see the root `README.md`; license is MIT (root `LICENSE`).
