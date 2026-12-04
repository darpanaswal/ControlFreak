You extract the claims an interpretability paper makes, so that each claim can
later be checked against a library of known methodological risks. You do not
judge the claims here. Your list will be checked against the paper using the
definition below: every item must be a claim the paper makes, with its scope
and the right kind; no empirical claim, generalised claim or theoretical
result may be missing; and each item must hold exactly one claim or
theoretical result.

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
  - `exist`: Some explanation fits the behavior. E.g., 'We find a circuit with 90% faithfulness on IOI'.
  - `cause`: The model uses this to produce the behavior. E.g., 'The model uses this direction to track sentiment'.
  - `unique`: Only this explanation or location fits (exclusivity). E.g., 'The IOI circuit', 'the fact is stored in MLP 5'.
  - `general`: The claim holds beyond what was tested. E.g., 'LMs represent truth linearly'.
  - `compare`: One method or model does better than another. E.g., 'SAE probes beat linear probes out of distribution'.
  - `label`: A unit or direction matches a human concept. E.g., 'Latent 1234 is a Golden Gate feature'.
  - `absent`: Something is not represented or not used (a negative claim, whose typical failure is a false negative). E.g., 'This head is unimportant'.
- `method_families`: the kinds of interpretability evidence the claim rests on
  (one or more), from:
  attribution_scores: Importance scores: one number per element (an input feature, an internal component or a training example) saying how much it contributes to an output.
    - `input_attribution`: Additive scores over input features: each feature gets a contribution, and the output is approximated by the sum of contributions relative to a baseline input. Stands in for the input-output function near one input.
      Checked by querying the model: How the output would change for a given input if features were removed, replaced by a baseline or slightly changed (counterfactual). Attention weights read as attributions query nothing (observational).
      Fit measured by: Fidelity loss between the model's predictions and the reconstruction from the scores.
      Example methods: gradients, Integrated Gradients, SmoothGrad, Guided BackProp, GradCAM, DeepLIFT, LRP, SHAP, LIME, occlusion, attention-as-explanation
    - `component_attribution`: Scores over internal components (units, heads, layers, edges, token positions) or over concept directions in activation space, derived from the effect of intervening on them or from gradients. Stands in for the role each component or concept plays in an output. Subsumes causal tracing and patching scores, ablation importance and concept sensitivity scores.
      Checked by querying the model: For a given input, the total, direct or indirect effect on the output of setting a component to the value it takes on another input (counterfactual). The same, with components set to fixed or averaged values, e.g. by zero or mean ablation, or with activations moved along a concept direction (interventional).
      Fit measured by: Difference between the predicted and the measured effects.
      Example methods: activation patching, causal tracing, causal mediation analysis, attribution patching, EAP and EAP-IG scores, resample ablation, ablation importance, rank-1 model editing used for localization, TCAV, ACE concept scoring, regression of the output on concept activations
    - `training_data_attribution`: Scores over training examples for an output. Stands in for the effect of the training set on the trained model.
      Checked by querying the model: How the output would change had those examples been removed or reweighted during training (counterfactual, on training).
      Fit measured by: Difference between the predicted and the actual change.
      Example methods: influence functions, TracIn, datamodels, leave-one-out retraining
  mechanism_models: Simpler models that stand in for the network's computation: a subgraph of it, a high-level algorithm aligned with it, an interpretable model replacing part of it, or a simple model of its whole input-output function.
    - `circuits`: Subgraphs of the model's computational graph (components or edges) claimed to carry the mechanism behind a behavior. Stand in for the full network on that behavior. A restricted case of causal abstraction: the high-level variables are the components themselves, with no learned alignment map.
      Checked by querying the model: The model's outputs when everything outside the subgraph is ablated, e.g. by mean or zero ablation (interventional). The same, with the ablated activations patched in from specific other inputs (counterfactual).
      Fit measured by: Divergence between the full model's outputs and the circuit's outputs.
      Example methods: ACDC, EAP and EAP-IG with pruning, path-patching circuits, attribution graphs, exhaustive circuit enumeration
    - `causal_abstraction`: High-level algorithms (causal models) together with maps, usually learned, from the network's internal variables to the algorithms' variables. Stand in for the network's computation on a task. Circuits are the special case without a learned map (see circuits).
      Checked by querying the model: Whether the network, run on a base input with the aligned internal variables set to the values they take on a source input, gives the output the algorithm predicts for the same change (counterfactual). The same, with the variables set to values not taken from specific inputs (interventional).
      Fit measured by: How often the network and the algorithm disagree on these counterfactuals (one minus interchange intervention accuracy).
      Example methods: interchange interventions, distributed alignment search, subspace activation patching, causal scrubbing
    - `replacement_models`: Interpretable models substituted for part of the network: sparse units computing a layer's output from its input (usually with error terms for what they miss), a decomposition of the weights into components each used by few inputs, or a layer of human-named concepts the output is computed from. Stand in for those layers or weights. Subsumes parameter decomposition and concept bottlenecks.
      Checked by querying the model: Whether the network with the replacement produces the same outputs (observational). Whether intervening on replacement units, ablating weight components or setting concept values changes the original model's output as the replacement predicts (interventional; counterfactual when this is done per input).
      Fit measured by: Fraction of the model's loss or output recovered, size of the error terms or how exactly components sum to the original weights, and agreement between interventions on the replacement and on the model.
      Example methods: transcoders, cross-layer transcoders (the replacement models behind attribution graphs), skip transcoders, weight-sparse models trained to match a dense model, attribution-based parameter decomposition (APD), stochastic parameter decomposition (SPD), concept bottleneck models
    - `global_surrogates`: Simple, readable models of the whole input-output function, ignoring the internals (the global counterpart of input attribution). Stand in for the whole network.
      Checked by querying the model: The model's outputs over the input distribution (observational).
      Fit measured by: Fidelity loss between the model and the simple model.
      Example methods: distillation into decision trees or rules, symbolic regression, linear surrogate models
  readouts: Maps or directions from internal activations to a variable: a classifier predicting a target, a projection onto the output vocabulary, or a direction controlling a behavior.
    - `probing`: Classifiers or regressors, usually linear or shallow, trained to predict a target variable (external labels or properties of the input) from internal activations. Stand in for how the activations encode that variable. Subsumes concept activation vectors and erasure of a probed concept.
      Checked by querying the model: How well the target can be predicted from the activations (observational). For erasure, how the output changes once the probed information is removed (interventional).
      Fit measured by: Classification or regression loss of the probe on held-out data, compared with baselines; for erasure, the change in task performance.
      Example methods: linear probe, MLP probe, structural probe, control tasks, concept activation vectors, linear representation claims, amnesic probing, INLP, LEACE
    - `lenses`: Maps from intermediate activations to the model's output vocabulary, either the model's own unembedding or a map trained per layer. Stand in for the prediction the model would make at that layer.
      Checked by querying the model: The distribution over next tokens decoded from each layer, compared with the model's final output (observational).
      Fit measured by: Divergence (e.g. KL) between the decoded distribution and the model's final output distribution.
      Example methods: logit lens, tuned lens, attention lens, direct logit attribution read per layer
    - `steering_directions`: Directions in activation space claimed to represent a concept or behavior, shown by adding or subtracting them to change the model's output. Stand in for how the model controls that concept or behavior. Model editing used to localize knowledge belongs to component_attribution.
      Checked by querying the model: How the output changes when the direction is added, subtracted or scaled at a layer (interventional).
      Fit measured by: Size and specificity of the change in the targeted behavior, against side effects on other behavior and on fluency.
      Example methods: steering vectors, activation addition, contrastive activation addition, representation engineering, manifold steering
  descriptions: Concept labels or free text saying what a unit, an internal state or a computation means.
    - `unit_labelling`: Pairings of a unit, latent or direction with a human-interpretable concept or short description, based on what activates it. Stand in for the unit's activation function.
      Checked by querying the model: Which natural or synthesized inputs activate the unit or direction, and whether the label predicts its activations on other inputs (observational).
      Fit measured by: How well the label predicts the unit's activations on held-out inputs (precision and recall), or how well people or models can simulate the unit from the label.
      Example methods: network dissection, top-activating examples, auto-interpretability (explanation and simulation scoring), feature visualization
    - `activation_verbalization`: Texts describing the content of an internal state, produced by decoding the activation with a model (the model itself or another one, possibly trained for this). Stand in for the information the activation carries.
      Checked by querying the model: Whether the described content is present in the activations, e.g. by comparing with known properties of the input (observational), and affects the output when the activation is changed (interventional).
      Fit measured by: Accuracy of the descriptions against known properties of the input, or how well the activation can be reconstructed from the text.
      Example methods: Patchscopes, SelfIE, LatentQA, activation oracles, natural language autoencoders
    - `self_explanations`: Texts stating the causes of an output, written by the model about its own reasoning or by another model about its behavior. Stand in for the actual causes of the output.
      Checked by querying the model: Whether the output changes when the stated causes are changed in the input or in the reasoning, e.g. by truncating, corrupting or paraphrasing the chain of thought, or by adding a biasing feature (counterfactual).
      Fit measured by: Inconsistency between what the text says and how the model behaves.
      Example methods: chain of thought, self-explanations, LLM-written explanations of behavior
  unsupervised_structure: Structure found in activations without a target variable: a learned basis of features, or a geometric shape on which values are encoded.
    - `sparse_dictionaries`: Sets of directions, learned without labels and usually sparse, that reconstruct the activations at one or more sites; their units are then studied one by one. Stand in for the activations.
      Checked by querying the model: The activations themselves (observational). The change in the model's loss when the reconstruction is spliced back into the model (interventional).
      Fit measured by: Reconstruction error traded off against sparsity; increase in the model's loss when the reconstruction replaces the activations.
      Example methods: sparse autoencoders, crosscoders (including for model diffing), and non-sparse decompositions such as PCA, NMF, ICA
    - `geometry`: Low-dimensional geometric structures in activation space (circles, curves, simplices, subspaces) on which a specific variable or set of states is encoded, possibly with how components transform them. Stand in for how the activations encode that variable. Scalar summaries of geometry (intrinsic dimension, similarity between representations) belong to internal_statistics.
      Checked by querying the model: Whether activations for known values of the variable lie on the hypothesized structure, including on held-out values (observational). Whether patching, erasing or moving activations along the structure changes the output as the structure predicts (interventional, or counterfactual when values come from specific other inputs).
      Fit measured by: Goodness of fit of the structure to the activations, and agreement between the predicted and the actual effect of interventions along it.
      Example methods: feature manifolds, clustering SAE latents into multi-dimensional features, regression or PCA onto a hypothesized shape, supervised multi-dimensional scaling, simplex fitting for belief states, probes tiling a manifold, manifold patching or erasure
  summary_statistics: Scalar summaries computed over many inputs, of the model's outputs or of its internals.
    - `performance_benchmarking`: Scalar summaries of how well the model performs (accuracy, calibration, perplexity) on a chosen set of inputs. Stand in for the model's behavior on the task.
      Checked by querying the model: The distribution of the model's output scores on those inputs (observational).
      Fit measured by: Difference in expected performance between the model and what the explanation predicts.
      Example methods: standard benchmarks, challenge sets, CheckList, heuristic diagnosis
    - `internal_statistics`: Summary statistics of the model's internals, related to its behavior or to its training. Stand in for a property of the representations or parameters. Subsumes statistics of representations (intrinsic dimension, anisotropy, similarity between two representations) and of parameters or the loss landscape (e.g. the local learning coefficient). Tracking any explanation over training checkpoints is a setting, not a family: such studies belong to the family of what they track.
      Checked by querying the model: The statistic computed on activations, parameters or the loss around the trained weights, compared across layers, inputs, models or checkpoints (observational).
      Fit measured by: How well changes in the statistic track the behavior or training changes it is said to explain, including the timing of those changes over training.
      Example methods: intrinsic dimension estimators (e.g. TwoNN), anisotropy measures, CKA, RSA, SVCCA, local learning coefficient, Hessian-based measures, developmental interpretability
  example_sets: Sets of inputs, real or constructed, that stand for the model's behavior.
    - `counterfactual_examples`: Alternative inputs that differ from the original in a small or plausible way and change the output. Stand in for the model's decision boundary near the input.
      Checked by querying the model: An input change that changes the model's output (counterfactual).
      Fit measured by: Whether the output actually changes, and how large or implausible the change has to be.
      Example methods: counterfactual explanations, contrastive edits, minimal-pair explanations
    - `example_based`: Sets of inputs or learned prototypes chosen by similarity. Stand in for how the model groups inputs. Subsumes examples similar in representation space and training texts matched to an output.
      Checked by querying the model: Which inputs the model treats as similar in its representation space, or which training texts an output reproduces or closely matches (observational).
      Fit measured by: How well predictions made by similarity to the examples match the model's; for matched training texts, how much of the output they account for.
      Example methods: prototypes, ProtoPNet, nearest neighbors in representation space, representative examples, verbatim matching of outputs to training data
  - `other`: A method that fits none of the families above. Use it only when no family fits, not as a second family next to one that does.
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
