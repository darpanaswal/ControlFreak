"""ControlFreak: claim-level falsification of interpretability papers.

Stages (each reads/writes files in one run directory per paper):

    extract    LLM: split the paper into atomic claims, each with its method families and claim types
    route      code: candidate risks per empirical claim, by claim type (library/taxonomy.yaml)
    retrieve   code: per candidate risk, the findings for the claim's method families (else its general controls)
    judge      LLM: one call per empirical claim, a status for every candidate risk
    aggregate  code: issues, recommended tests, library gaps, report

`--analysis` runs steps 1-4 (extract, route, retrieve, judge); `--report` also runs 5-6 (consolidate, aggregate).
The knowledge base lives in library/ (taxonomy.yaml + sources/*.yaml); `controlfreak library` validates it and
writes library/index.json. The instructions sent to the model are in prompts/ (see prompts/README.md).
"""

PIPELINE_VERSION = "controlfreak-1"
REPORT_SCHEMA_VERSION = "controlfreak-report-1"
