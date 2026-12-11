"""Review batches (ADR-0015, amendment of 2026-12-11): a seeded random draw of unreviewed answerable cases, stratified by principal, and the
sheet a person reads to check them. The draw never looks at system results, so the reviewed set stays representative of the split."""

import random
from collections import defaultdict

from ga_eval.dataset import Case, Dataset

CONTEXT = 400


def draw(dataset: Dataset, split: str, size: int, seed: int) -> list[Case]:
    """`size` unreviewed answerable cases of `split`, allocated to principals in proportion to their share (largest remainder first)."""
    pool: dict[str, list[Case]] = defaultdict(list)
    for case in dataset.cases:
        if case.split == split and case.evidence and case.id not in dataset.reviewed:
            pool[case.principal].append(case)
    total = sum(len(cases) for cases in pool.values())
    if size > total:
        raise ValueError(f"only {total} unreviewed answerable {split} cases are left, fewer than {size}")
    quotas = {principal: size * len(cases) / total for principal, cases in pool.items()}
    counts = {principal: int(quota) for principal, quota in quotas.items()}
    by_remainder = sorted(quotas, key=lambda p: (-(quotas[p] - counts[p]), p))
    for principal in by_remainder[: size - sum(counts.values())]:
        counts[principal] += 1
    rng = random.Random(seed)
    chosen: list[Case] = []
    for principal in sorted(pool):
        cases = sorted(pool[principal], key=lambda c: c.id)
        rng.shuffle(cases)
        chosen += cases[: counts[principal]]
    return sorted(chosen, key=lambda c: c.id)


def sheet(dataset: Dataset, cases: list[Case], split: str, seed: int) -> str:
    titles = {doc.key: doc.title for manifest in dataset.manifests for doc in manifest.documents}
    strata = defaultdict(int)
    for case in cases:
        strata[case.principal] += 1
    lines = [
        f"# Review batch — dataset {dataset.version}, {split} split, {len(cases)} cases, seed {seed}",
        "",
        "Drawn at random from the unreviewed answerable cases, stratified by principal: "
        + ", ".join(f"{p} {n}" for p, n in sorted(strata.items()))
        + ". A case counts as checked only when a person has read its documents and confirmed every label (ADR-0015). For each case:",
        "",
        "1. The evidence quote answers the question, and it is the current version of the document.",
        "2. No other passage the principal may read answers it as well; if one does, add it as evidence.",
        "3. Every hard negative looks relevant and does not answer the question.",
        "4. The expected facts are in the evidence, and the tags describe the case.",
        "5. The document's access labels say what its text means.",
        "",
        "Record an error by kind: evidence, missing evidence, hard negative, facts or tags, labels. Add the ids that pass to `reviews.yaml`.",
        "",
    ]
    for case in cases:
        principal = dataset.principals[case.principal]
        attributes = ", ".join(f"{k} {v}" for k, v in principal.items() if k in ("tenant_id", "department", "projects", "clearance", "region"))
        lines += [f"## `{case.id}`", "", f"- **Question.** {case.query}", f"- **Principal.** `{case.principal}` ({attributes})"]
        if case.as_of or case.region:
            lines.append(f"- **Scope.** as of {case.as_of or 'now'}, region {case.region or 'the principal’s'}")
        lines += [f"- **Expected facts.** {'; '.join(case.expected_facts) or 'none'}", f"- **Tags.** {', '.join(case.tags)}", ""]
        for evidence in case.evidence:
            text = dataset.texts[evidence.document]
            start = text.find(evidence.quote)
            before = text[max(0, start - CONTEXT) : start].replace("\n", " ")
            after = text[start + len(evidence.quote) : start + len(evidence.quote) + CONTEXT].replace("\n", " ")
            lines += [
                f"**Evidence** `{evidence.document}` v{evidence.version}, “{titles.get(evidence.document, '')}”, section {evidence.section}",
                "",
                f"> …{before}**{evidence.quote.replace(chr(10), ' ')}**{after}…",
                "",
            ]
        for key in case.hard_negative_documents:
            lines.append(f"- **Hard negative** `{key}`, “{titles.get(key, '')}”")
        lines += [f"- **Unauthorized** `{key}`" for key in case.unauthorized_documents]
        lines += [f"- **Out of scope** `{key}`" for key in case.out_of_scope_documents]
        lines += ["", "- [ ] checked  - [ ] error: ____________", ""]
    return "\n".join(lines) + "\n"
