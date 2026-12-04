## Claim definition

A claim is a result of an empirical investigation the paper conducts to answer a question, or a generalisation the paper draws from its results. Claims are extracted so that each one can be assessed for methodological risks, so a claim is a statement a risk can attach to: either an empirical risk (an experiment lacking controls, baselines, sufficient samples, etc.) or a generalisation risk (generalising further than the results allow, reading causation into a correlation, etc.).

## Kinds of item

The list of claims holds three kinds of item: the two kinds of claim, and the theoretical results that claims may rest on.

1. **Empirical claim**: the paper's answer to a question it investigates empirically, grounded in its own experiments or analyses ("ablating heads 9.6 and 9.9 lowers the logit difference by 60% on IOI in GPT-2 small"; "the probe reaches 91% accuracy on layer 6 but 54% on a control task"). An empirical claim states what the paper observed, with the setting it was observed in. Risks to an empirical claim are empirical risks: how the experiment was run.
2. **Generalised claim**: a generalisation or inference the paper draws from one or more of its empirical claims or theoretical results: about a mechanism ("heads 9.6 and 9.9 implement name copying"), about how far a result holds ("this holds for transformer language models in general"), about a method's quality ("our method is more faithful than gradient-based attribution"), or about what the results imply (e.g. for safety). Risks to a generalised claim are generalisation risks: whether the empirical claims and theoretical results it rests on justify it as stated.
3. **Theoretical result**: a formal statement the paper itself puts forward and argues for mathematically rather than by experiment, whether proved or not: a theorem, lemma, proposition, corollary, conjecture and the like, all as this one kind. Theoretical results are not claims and are not assessed for risks. They are listed so that a generalised claim drawn from them can be traced back to them. What the paper infers from a theoretical result is a generalised claim.

## Not claims

These are not claims, because no risk can attach to them, and are not listed: background, prior work and results the paper cites from others (including theoretical results); motivation; descriptions of the method, setup or contributions that assert no result ("we introduce X", "we release a dataset", "we train a probe on layer 6"); speculation the paper marks as open, future work or a limitation (a conjecture the paper states formally is a theoretical result); and numbers in a table or figure that the paper draws no claim from. A statement the paper marks anywhere as open or not shown ("further investigation is needed", "we conjecture, but do not show") is speculation, even where another passage, such as the abstract, states it more firmly.

Claims and theoretical results count wherever they appear in the paper text you are given: abstract, main body, figure and table captions, footnotes and appendices. Where the text notes that part of it is not included, those that appear only in that part do not count.

There is no target number of items. The list should contain every empirical claim, generalised claim and theoretical result the paper makes, however many or few.

## One claim per item in the list of claims

Each item states exactly one claim or one theoretical result, of one kind, with the scope the paper gives it (which models, tasks, data and conditions), neither wider nor narrower, and with the paper's own strength of wording ("suggests" stays "suggests").

- **Split** a statement that asserts two or more claims that could each be true or false on its own. In particular, an empirical claim and the generalised claim the paper draws from it are two items, because the empirical claim can hold while the generalised claim does not ("ablating the heads lowers accuracy by 30 points" is an empirical claim; "so the heads are necessary for the task" is a generalised claim). Likewise, a theoretical result and what the paper infers from it are two items. Two empirical claims from different experiments reported in one sentence are also two items.
- **Do not split** one claim into fragments. An empirical claim keeps its setting, conditions and numbers together ("on IOI in GPT-2 small, heads 9.6 and 9.9 copy the indirect object's name" is one empirical claim).
- **Do not repeat** a claim or theoretical result. One that the paper states in several places (abstract, introduction, results, conclusion) is one item: use its most specific statement and give the place where it is stated most fully.
- **Rests on**: for each generalised claim, list the empirical claims and theoretical results it rests on (their item ids), so a risk to an empirical claim can be traced to the generalised claims that depend on it. A generalised claim rests on at least one empirical claim or theoretical result in the list. A generalisation the paper draws only from other people's work is a citation, not a claim, and is not listed. Where a generalised claim combines the paper's own results with a premise taken from others' work, list it as resting on the paper's own items. Give each item it rests on a claim role: `central` (the generalised claim would not stand without that item), `supporting` (one of several lines of evidence for it), or `minor` (an illustration or side result). Empirical claims and theoretical results rest on nothing.
