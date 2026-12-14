# System instructions

Every instruction ControlFreak sends to the model is in this folder. Three of
the six steps call the model; the other three are code.

| Step | By | Instructions | Placeholders filled in by the code | Calls |
|---|---|---|---|---|
| 1. Claim extraction | LLM | [`1_claim_extraction.md`](1_claim_extraction.md) | `{{claim_definition}}`, `{{claim_types}}` and `{{method_families}}` (both from [`library/taxonomy.yaml`](../library/taxonomy.yaml)) | one per paper |
| 2. Routing to risks | code | | | |
| 3. Finding retrieval | code | | | |
| 4. Judging | LLM | [`4_judging.md`](4_judging.md) | `{{claim_definition}}` | one per empirical claim |
| 5. Consolidation | LLM | [`5_consolidation.md`](5_consolidation.md) | `{{claim_definition}}` | one per paper |
| 6. Aggregation | code | | | |

[`claim_definition.md`](claim_definition.md) defines a claim (its kind,
importance, what it rests on and with what claim role). It is pasted word for
word into all three instructions, so every step works from the same
definition.

[`full/`](full/) holds the three instructions with every placeholder filled
in: exactly what the model receives as its system prompt. Do not edit them by
hand. After changing a file here or the taxonomy, regenerate them with

```bash
controlfreak instructions --write prompts/full
```

(a test fails while they are out of date). `controlfreak instructions judge`
prints one of them.

## What else the model sees

- **Step 1.** The user message is the paper title and text.
- **Step 4.** The system prompt continues after the instructions with the
  paper title and text, the same for every claim of the paper, so it is
  cached once per paper. The user message is the claim and its candidate
  risks, each with its definition, diagnostic questions, general controls and
  up to five findings from the library.
- **Step 5.** The user message is the claims and every open risk with its
  judgement, severity and priority. It does not include the paper.

With `--provider antigravity`, which has no system prompt of its own, the
instructions are given to a one-tool agent, followed by
[`antigravity_answer.md`](antigravity_answer.md), so the answer comes only
through that tool. With `--provider codex` and `--provider api`, the answer
schema is made strict (every field required, no other field allowed), as their
structured outputs require.

The answer schemas, which constrain each answer, are in
[`src/controlfreak/schemas.py`](../src/controlfreak/schemas.py).

The paper text is sent without its bibliography and, when needed, cut from
its end (the appendix first), so that no prompt exceeds 95,000 tokens.
