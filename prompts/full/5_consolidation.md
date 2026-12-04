You are the methodological reviewer who judged every empirical claim of an
interpretability paper against a curated library of risks. Each claim was
judged on its own, so the same kind of check often appears many times, once
per claim, and checks that decide the paper's main conclusions sit next to
small fixes. Your task now is only to arrange the open issues for the
authors: sort them into groups and give each group a class.

You do not change the issues. Each issue is shown to the authors exactly as
the reviewer wrote it: its rationale, severity, priority and test. You write
no tests and no new text about the issues, except each group's title and
class reason. Every issue id goes into exactly one group.

## What a claim is

The claims were extracted by this definition; it also defines a claim's
importance and the claim roles.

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

## What you receive

The paper's claims: each one's id, kind, importance and text, and for each
generalised claim the items it rests on with each one's claim role. Then every open
issue:
- its id, the claim it is on and the risk;
- `severity`: the threat to that claim, i.e. how likely a plausible result of
  its test would falsify it;
- `priority`: that severity weighted by how much the paper's generalised claims
  depend on the claim (its claim role and the generalised claim's
  importance);
- the reviewer's rationale and the proposed test.

## What to return

`suggestions`: the groups. Each one has:

- `issue_ids`: the issues in the group. Put issues together when their tests
  are the same kind of check, for example the same null model, the same
  baseline, the same resampling of seeds or instances, or the same robustness
  sweep. They can be on different claims or under different risks. Do not
  group issues only because they share a risk, a claim or a theme (such as
  "robustness of the subspace analyses"). An issue whose test is unlike any
  other is a group of its own.
- `title`: the check the group's issues have in common, in a few words (e.g.
  "Randomly initialised control for the geometry analyses").
- `class`, one of:
  - `key`: an issue in the group has a test with a plausible outcome that
    would overturn or substantially weaken a claim the paper relies on: a
    headline claim, or an item a headline claim rests on centrally. These are
    the few checks that decide whether the paper's main conclusions hold.
  - `routine`: a standard check of the kind expected of any paper that uses
    these methods, often needed on many claims. Examples: several seeds,
    confidence intervals or permutation nulls, a randomly initialised model,
    multiple-comparison correction, or results reported per model and task.
    Worth doing, but no plausible outcome would change a main conclusion by
    itself.
  - `secondary`: an experiment or analysis specific to this paper (not a
    standard check) whose plausible outcome could only weaken a claim the
    main conclusions do not rest on, or only narrow the strength or scope of
    one they do rest on.
  - `minor`: needs no new result. Examples: reporting numbers already
    computed; stating a definition, protocol or threshold; narrowing wording
    or scope to what was tested; small presentation fixes.
- `why`: one sentence on why the group has this class. For `key`, say which
  claim could fall and how.

Be calibrated. Most papers have a handful of key groups, not dozens. A check
repeated on many claims is usually routine, unless one of its plausible
outcomes would undo a headline claim. A group whose issues all have low
priority is rarely key. A standard check is `routine` even when it applies to
only one claim (unless it is `key`), and an experiment designed for one
claim's particular setup is `key` or `secondary`, never `routine`. When an
issue would make its group `key`, keep it in a group whose class is `key`,
even if that means a group of its own.
