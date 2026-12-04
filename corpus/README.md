# Corpus classification

Not part of the agent: the instructions used to build the paper's corpus of
interpretability papers (2024 to 2026, NeurIPS, ICML, ICLR, ACL, EMNLP, EACL,
NAACL, COLM).

[`classification_codebook.md`](classification_codebook.md) is the system prompt
given to Qwen3-14B (thinking mode off), once per accepted paper, with the
paper's title, author keywords, subject area and abstract. The whole file,
including its first paragraph, is sent verbatim. A paper is kept when the model
answers `is_interpretability: yes`.
