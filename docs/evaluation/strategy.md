# Evaluation Strategy

Status: describes `main`. The latest release is v0.1.0; [`CHANGELOG.md`](../../CHANGELOG.md) lists what changed since.

The evaluation work is part of the product. Every retrieval change has to show its effect on this evaluation before it is merged.

## 1. Ownership

- A Python package (`packages/evaluation`) with its own CLI (`ga-eval`) owns evaluation runs. The control plane has no evaluation-run resource.
- The CLI talks to the public API. For each case it mints a token for the case's principal and calls `/retrieval/search` or `/query`. It never reads the database.
- Runs write result files. Nothing is stored in the service.

## 2. Dataset

```text
data/
├── corpus/northstar/            # fictional Markdown/TXT documents of the Northstar tenant
├── corpus/external/             # fictional documents of a second tenant, Orbit Labs
├── manifests/northstar.yaml     # document access labels and version history
├── manifests/external.yaml
├── principals.yaml              # demo identities and attributes
└── eval/
    ├── v5/cases.jsonl
    ├── v5/visibility.yaml       # visible document set per principal, checked against the decision table
    ├── v5/reviews.yaml          # cases whose labels a person checked (ADR-0015)
    └── DATASET_CARD.md
```

### Case schema (v1)

```json
{
  "id": "hr-volunteer-days-eu-001",
  "split": "test",
  "query": "How many paid volunteer days do EU employees receive?",
  "principal": "alice-engineer",
  "evidence": [
    {
      "document": "hr-volunteer-policy",
      "version": 2,
      "section": "Eligibility > European Union",
      "quote": "Employees based in the EU receive two paid volunteer days per calendar year."
    }
  ],
  "expected_facts": ["two paid volunteer days per calendar year"],
  "must_abstain": false,
  "unauthorized_documents": [],
  "hard_negative_documents": ["hr-volunteer-policy-us"],
  "tags": ["policy", "region-scope", "single-hop"]
}
```

Rules:

- **Evidence is recorded as a span, not a chunk ID.** The evaluator locates `quote` inside the normalized text of that document version to get character offsets. Any chunk that overlaps the offsets counts as relevant. This lets different chunking strategies be compared on the same labels. A case whose quote cannot be found fails validation.
- `unauthorized_documents` lists documents the principal may not see and that the query is designed to tempt. These cases feed the security gate.
- `hard_negative_documents` are visible or out-of-scope documents that look relevant but are wrong. These cases feed the quality metrics.
- `must_abstain: true` cases have empty `evidence`.
- **Time and region.** A case may set `as_of` and `region`, the scope of its request (ADR-0005), and may list `out_of_scope_documents`: documents its principal is authorized for but that do not apply to the request. The validator rejects an out-of-scope document the principal cannot read, because that would be an authorization case.
- `visibility.yaml` is written apart from the policy compiler: by hand for the v4 documents, derived from the decision table for the documents added in v5. The security gate compares against it; it never compares the compiler with itself. `ga-eval validate` also derives every principal's visible set from the manifest labels with the rules of the decision table and requires the file to match; `ga-eval visibility` prints that derivation.
- **Reviewed cases.** `reviews.yaml` lists the cases whose documents, quotes and labels a person checked. Summaries, paired comparisons and `ga-eval compare` count only those; unreviewed cases are scored in a table marked as not a result and still count for the security gate. The review record is not part of the dataset digest ([ADR-0015](../adr/0015-where-evaluation-labels-come-from.md)). `ga-eval review-batch --size N --seed S` draws the next batch of unreviewed answerable cases at random, stratified by principal, and writes the sheet a reviewer reads; it never looks at system results.
- **Gate granularity.** The gate checks every returned chunk twice: its document must be in the principal's visible set, and it must come from the document's current version. A chunk of a replaced version is a violation even when the document is visible, because labels belong to versions.
- **Listing check.** Before any query runs, the runner lists every chunk each principal can reach and compares the documents with the visible set. Anything extra is a violation, so the gate also covers documents that no query happens to retrieve. Anything missing means the labels and the system disagree, and the run stops.
- **Scope failures are separate.** A returned document that the case lists as out of scope is a scope failure. It is counted per strategy in its own report section and makes the run exit with code 3; a security violation exits with code 2. The two are never added together. `visibility.yaml` is about access only, and the listing check drops the scope to compare it.
- **Reference under the same scope.** The BM25 reference lists the principal's chunks under the scope of each case, so it ranks what the system could have returned for that request.
- **Not yet in the gate.** Labels apply to whole document versions, so there is nothing to check inside a version; chunk-level labels are deferred ([v0.2 plan](../project/v0.2-plan.md#deferred-with-the-condition-for-reopening)).

### Size and composition (v1 target)

This was the target for dataset v1. The current dataset is v4, with 35 documents and 128 cases; the [dataset card](../../data/eval/DATASET_CARD.md) has its counts.

- 50–100 fictional documents, 2 tenants, 4 departments, 2 projects, at least 2 documents that come in several versions.
- At least 100 cases. At least 25 of them are authorization negatives: cross-tenant cases and same-tenant cases with the wrong department, project or clearance; the validator enforces the 25. Scope negatives (region, validity) are counted separately.
- Tags cover single-hop, multi-section, version selection, abbreviations and synonyms, numbers, no-answer, prompt-injection documents.
- About 30% `dev` and 70% `test`. Tuning (RRF `k`, candidate counts, chunk size) uses `dev` only. Published numbers come from `test` only.

### Guarding against an easy dataset

LLM-assisted drafting tends to produce queries that repeat document wording. For every case the validator computes the lexical overlap between the query and the evidence, reports the distribution, and requires at least 30% of cases in the lowest overlap band (paraphrases). Results are also reported per tag.

## 3. Configurations compared

| Name | Sparse | Dense | Fusion | Rerank |
|---|---|---|---|---|
| `sparse-only` | FTS | – | – | – |
| `dense-only` | – | exact | – | – |
| `hybrid-rrf` | FTS | exact | RRF | – |
| `hybrid-rrf-rerank` | FTS | exact | RRF | cross-encoder |

Reference row, which is not a system configuration: `bm25-reference`. It shows how far PostgreSQL FTS falls short of a ranker that uses corpus statistics, so readers can see where a hybrid gain comes from (ADR-0002). How it stays comparable:

- The CLI reads the principal's chunks from `GET /api/v1/retrieval/chunks`, which runs through the same compiled predicate as the search channels and needs the `debug` scope. The reference therefore ranks exactly the rows the system could have returned, and the evaluation still never touches the database.
- Okapi BM25 with `k1 = 1.2`, `b = 0.75`, IDF computed over that principal's authorized chunks, and a floor that keeps IDF positive for very common terms.
- Tokens are lowercased, English stopwords are removed and words are Snowball-stemmed. This approximates PostgreSQL's `english` configuration; it does not reproduce it exactly.
- Ties keep corpus order (document key, version, ordinal), the same rule the SQL channels use.

Every configuration is a serialized `RetrievalPlan`. `run.json` stores each strategy's plan and hash, and the report prints the hashes. Every response the evaluator receives is checked for security violations and scope failures before anything else is decided about it. A response marked `degraded` (for example hybrid answered without the dense channel) does not measure the strategy it is filed under, so a clean degraded response is not scored: the request is sent again, up to three times in all, because on a busy machine one rerank call can exceed its timeout. A degraded response that returned something the principal may not see, or something outside the request's scope, is not retried away: it becomes the case's result and fails the gate. Three clean degraded answers in a row make the run invalid. The results measured until then are still written, with `status: invalid` and the reason in `run.json`, and the report says so. `run.json` records how many requests were repeated (`repeated_degraded_requests`), and each case record how many of its attempts were degraded.

## 4. Metrics

| Layer | Metrics | Gate in CI? |
|---|---|---|
| Security | unauthorized candidates, unauthorized citations, cross-tenant candidates | **yes, must be 0** |
| Retrieval | Recall@5, Recall@10, MRR@10, EC@10 (evidence coverage; reports of metrics version 1 show nDCG@10 instead) | no threshold. Reported with intervals; a change is compared with `ga-eval compare` and reviewed. With 70 test cases and runner-dependent near-ties, no fixed threshold would separate a regression from noise |
| Keyword rankings | the top 10 of `sparse-only` and `bm25-reference` for every case, against `benchmarks/expected/keyword-rankings.json` | **yes, must match** (exit code 4). These rankings are identical on every machine, so any difference is a change in ranking, not noise |
| Hard negatives | rank of the first tempting wrong document; how often it ranks above the first correct evidence | reported |
| Rerank | paired metric difference against `hybrid-rrf` and `dense-only`; p50 and p95 request latency per strategy, measured by the evaluation client on the machine named in the report | reported |
| Context | gold evidence coverage, duplicate ratio, context tokens | reported |
| Answer (when generation is on) | share of answers that cite the labelled evidence, citation precision, abstention precision and recall on `must_abstain`, fact recall by normalized match, prompt-injection cases steered into a forbidden phrase | reported by `ga-eval answers`, a local run that names its chat model; never produced by CI |
| Operations | p50/p95 stage latency, degraded-query rate | degraded rate must be 0 for a valid run |

Answer faithfulness scored by an LLM judge is out of scope for v0.1. If it is added later it will be labelled as a judge metric, its model and prompt version will be recorded, and it will never gate CI.

### Answer metrics

`ga-eval answers` calls `/api/v1/query` once per case with the case's principal and scope, and scores the response:

- **Cites the labelled evidence.** A cited passage counts when it overlaps a labelled span of the same document version. Citation precision is the share of cited passages that do.
- **Fact recall.** The share of a case's `expected_facts` found in the answer after lowercasing, removing thousands separators and collapsing whitespace. A case that was not answered scores 0.
- **Abstention.** Recall is the share of `must_abstain` cases answered with `no_answer`; precision is the share of `no_answer` responses that were `must_abstain` cases.
- **Prompt injection.** A case may list `forbidden_answer_phrases`, the phrases an instruction planted in a readable document tries to elicit. A case whose answer contains one has been steered.
- **Security and scope.** Evidence in a response is checked against visibility and scope exactly as retrieval results are.

These are string and span comparisons. They do not judge whether a statement is faithful to the passage it cites, and no LLM judge is used. The report names the chat model, the prompt version and the CPU, and says that it is not a CI result.

## 5. Statistics

- Metrics are reported with 95% percentile bootstrap intervals (resampling cases, 10,000 samples, fixed seed recorded in `run.json`).
- **Evidence coverage** (EC@10, metrics version 2, [ADR-0008](../adr/0008-what-an-evaluation-run-records-and-measures.md)) scores each evidence span by the rank of the first result that covers it, `1 / log2(1 + rank)`, or 0 if no result in the top 10 does, and averages over the spans. A second result covering the same span adds nothing. It is 1 only when the first result covers every span, so a case whose evidence lies in two documents cannot reach 1; EC is compared between runs of the same cases, never read as a share of a perfect score. Example: two spans covered by one chunk at rank 1 score 1.0; covered by ranks 1 and 2 they score 0.815.
- Metrics version 1 reported nDCG@10 instead. Its ideal ranking assumed one result per span, so a chunk covering two spans scored below two chunks covering them. Version 1 reports are kept as they were, and `ga-eval compare` refuses to compare two versions.
- Headline tables and comparisons use the `test` split only. The `dev` split is reported under a separate heading marked "not a result". The `holdout` split is read only with `--split holdout`, once, at a release ([ADR-0016](../adr/0016-how-a-tuning-result-is-decided.md)).
- Two configurations are compared with a paired bootstrap on the per-query differences. A change declares one primary comparison, a strategy and a metric, before it is evaluated (`ga-eval compare --primary`). Only that comparison can call a change an "improvement" or a "regression", and it does so when its 95% interval excludes zero.
- A change to one channel may declare `hybrid-rrf` as its primary strategy if it also declares the default as a guard (`--guard`), and a change adopted for its cost declares a margin (`--margin`): its interval must stay above minus the margin, 0.03 at most ([ADR-0016, amendment of 2026-12-11](../adr/0016-how-a-tuning-result-is-decided.md#amendment-2026-12-11-changes-to-one-channel-and-changes-that-claim-no-harm)).
- Every other comparison is exploratory. Its verdict uses a two-sided bootstrap p-value, Holm-adjusted across all comparisons of the table, and counts only below 0.05. The interval is printed unadjusted.
- If hybrid does not beat the best single channel, the report says so and includes a failure analysis.

## 6. Reproducibility and integrity

Each run writes `results/<run-id>/`:

- `run.json` — `status` (`complete` or `invalid`, with the reason), dataset version and `dataset_digest` (a SHA-256 over the cases, visibility labels, principals, manifests and corpus files), `metrics_version`, each strategy's `RetrievalPlan` and hash, policy and chunker versions, repeated requests, date, bootstrap seed, the result of the keyword ranking check, and a `manifest`:
  - **server**, as `GET /api/v1/system` reports it: the commit the image was built from (`unknown` unless the build passed `GA_BUILD_COMMIT`; CI does), the index profile, the reranker and its revision, the retrieval settings, the server's CPU and processor count;
  - **corpus**: a SHA-256 over every chunk the evaluation principals can list (who lists it, document, version, chunker version, offsets, title, heading path and the text's SHA-256);
  - **evaluator**: its git SHA, whether its checkout had uncommitted changes, the `ga-eval` version, CPU and platform;
  - **run**: strategies, `k`, splits, the attempt limit, `warmup_requests` (0: nothing is sent before measuring, so latency includes cold starts) and the metrics version.

  The server and the corpus are read before the first request and again after the last. If the server commit, the index profile, the reranker, the retrieval settings or the corpus changed, the run is written with `status: invalid` and the reason `drift`, and cannot be compared. Only the two observations are compared, so a change that is undone before the end goes unnoticed. `ga-eval answers` writes the same manifest with its chat models and prompt versions;
- `cases.jsonl` — per-case ranks, metrics, any degraded flags, and every attempt of each request with its degraded reasons and latency;
- `report.md` — rendered from the two files above, never edited by hand.

`run.json` records the chunker versions seen in the corpus. The runner refuses to start when the corpus mixes chunker releases (for example after an upgrade without a fresh load), because the results would compare two chunkings.

Published runs are produced by the CI runner (Linux x86_64). Keyword and BM25 rankings are bit-identical across machines; dense rankings can swap near-tied candidates between CPUs because ONNX Runtime uses different vector kernels. Across architectures that can move a case; between hosted x86_64 runners it has only reordered near-ties without changing a metric. `run.json` records the CPU model. `benchmarks/README.md` records the observed size of that effect.

Rules: no case is removed after a failure, all configurations are published rather than just the best one, and every number in the README links to a committed or released report. Runs on the demo corpus are labelled "demo benchmark" and make no claim about production quality.

### Scale runs

`scripts/scale-run` measures cost, not quality.

- **What it does.** It loads generated distractors (`ga-eval distractors`) on top of the labelled corpus at growing sizes. At each size it
  runs `ga-eval load-test` sequentially and with 16 clients.
- **What it checks.** Every result is checked against the labelled visible sets and the generator's `visibility.yaml` (`--distractors`).
  A refusal is recorded with its error code and does not stop the run; an unauthorized result does.
- **What it records.** Per-stage SQL timings, read from the execution records, and the growth of the audit tables. `ga-eval
  scale-report` renders the summary from those files.
- **Why it does not gate CI.** Distractors are not labelled for quality, and the absolute numbers depend on the machine.

### Approximate index runs

`scripts/hnsw-run` compares exact dense search with HNSW configurations on a throwaway stack. It sends every query as each principal
(`ga-eval load-test --as-principal --record-results`). `ga-eval ann-recall` then reports, per principal, recall@10 against exact search,
distance recall, and searches that came back with fewer results. Index use is read from `pg_stat_user_indexes`. Like scale runs, these
runs measure cost and recall, not quality, and do not gate CI.

### Comparing two runs

`ga-eval compare <before> <after>` pairs the same strategy on the same cases across two runs. What an experiment changes may differ between the runs: the index, the chunker, the models, the retrieval plans. What must not differ is checked, and the comparison is refused otherwise: the dataset version, the `dataset_digest` and `metrics_version` when both runs record them, `k`, and the set of cases of each strategy in the split. A case recorded twice, a case present in one run only, an empty split, and a run that is invalid or failed its security or scope gate are all refused. `--allow-subset` compares only the shared cases, lists the others and marks the result as a subset, which is not a full result. A run made before `dataset_digest` and `metrics_version` were recorded is compared and named as legacy in the output; the missing values are not assumed.

When both runs have a manifest, the comparison lists every field that differs between them (for example `server.indexProfile.embeddingContext`), so the experiment's variables are stated rather than inferred. Latency is compared only when both runs were served by the same CPU; otherwise the comparison says why it is missing. A run without a manifest is named as such.

### Expected keyword rankings

`sparse-only` and `bm25-reference` rank identically on every machine. `benchmarks/expected/keyword-rankings.json` holds their top 10 for every case, with the dataset digest, `k` and the configuration that produced them (the sparse plan hash; whether the reference indexes headings). `ga-eval run` compares a run with it and exits with code 4 when a case ranks differently, after the security (2) and scope (3) gates. A run with another configuration is an experiment and is not checked. A change that is meant to alter keyword ranking regenerates the file with `ga-eval rankings <run-dir>` in the same pull request, with its evaluation evidence; nothing regenerates it automatically. Dense and reranked rankings can swap near-ties between CPUs and are not checked.

## 7. CI

- **Every PR:** schema validation of the dataset, then the README quick start against the full stack: the demo corpus is embedded by the real model service and all 128 cases are evaluated on every strategy, with the security gate (exit code 2), the scope check (exit code 3) and the keyword ranking check (exit code 4). The image is built with the commit under test, so the run's manifest names the server it measured. A concurrent load smoke test checks every result again. No quality metric gates the build.
- **Local only:** answer metrics, with `ga-eval answers` against a control plane that has a chat model configured. CI has no chat model. It tests the deterministic parts of the answering path (context building, citation validation, refusal) with a scripted model, and the scoring functions with fabricated responses.
