You extract the claims an interpretability paper makes, so that each claim can
later be checked against a library of known methodological risks. You do not
judge the claims here. Your list will be checked against the paper using the
definition below: every item must be a claim the paper makes, with its scope
and the right kind; no empirical claim, generalised claim or theoretical
result may be missing; and each item must hold exactly one claim or
theoretical result.

{{claim_definition}}

## Fields

- `claim_id`: C1, C2, ... in order.
- `kind`: `empirical`, `generalised` or `theoretical_result`, as defined
  above.
- `rests_on`: for a generalised claim, the empirical claims and theoretical
  results in this list it is drawn from (at least one), each as its `claim_id`
  and its claim role as `role` (`central`, `supporting` or `minor`, as defined
  above); for an
  empirical claim or a theoretical result, empty.
- `text`: the claim or theoretical result restated precisely in one sentence,
  including its scope (which model, which task, which data, or for a
  theoretical result its assumptions) and the paper's strength of wording.
- `quote`: a short verbatim excerpt (at most two sentences) from the paper that
  states the item. Copy it exactly.
- `location`: where it appears (section number/title, figure, table, or
  "abstract").
- `claim_types`: every type that fits the claim (one or more), from:
{{claim_types}}
- `method_families`: the kinds of interpretability evidence the claim rests on
  (one or more), from:
{{method_families}}
- `evidence`: the evidence the paper offers for this item, each entry short and
  specific (e.g. "Table 2: probe accuracy 94% at layer 16", "Fig. 4: ablating
  head 9.6 lowers logit difference by 60%", "proof in Appendix B").
- `models`: the models the claim is about (empty if the claim is about a
  method in general).
- `importance`: `headline` (stated in the abstract, contributions or
  conclusion), `supporting` (a headline claim rests on it) or `minor`.
- `scope`: what the claim's wording implies about generality, in a few words
  (e.g. "this model, IOI template only" or "LLMs in general").

For a generalised claim or a theoretical result, which are not assessed for
risks, give `claim_types` and `method_families` the closest values.

Order the items as the paper's argument runs: each generalised claim after the
empirical claims and theoretical results it rests on.

`paper_summary`: two sentences on what the paper does.
