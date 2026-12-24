# Public memory benchmarks (memorybench)

`benchmarks/run_memorybench.py` runs Open Brain on the LongMemEval-S and LoCoMo
datasets used by Supermemory's [memorybench](https://github.com/supermemoryai/memorybench)
(MIT). It downloads the same upstream files memorybench pins, at the same commits,
and refuses any file whose sha256 differs. Datasets are cached in
`~/.cache/open-brain-memorybench` (override with `OPEN_BRAIN_BENCH_CACHE`), never in
the repository. LongMemEval is MIT; LoCoMo is CC BY-NC 4.0.

## What a run does

For each benchmark unit (one LongMemEval question and its haystack, or one LoCoMo
conversation) the runner:

1. creates a fresh workspace in a throwaway SQLite database, deleted at exit;
2. captures each chat session, oldest first, as a `transcript` source through
   `POST /api/v1/sources` (one `Speaker: text` line per turn);
3. approves every proposal the extractor produced through
   `POST /api/v1/proposals/{id}/approve`, the only path to canonical knowledge;
4. asks each question through `POST /api/v1/chat` and reads the ranked items from
   `GET /api/v1/search`.

Gold answers and evidence labels are used only for scoring. The hosted Supermemory
engine is always off, so the numbers measure Open Brain itself.

## Running it

```bash
make install                                  # once
.venv/bin/pip install -e './api[bench]'       # optional: NLTK stemming, as LoCoMo's metric uses
.venv/bin/pytest benchmarks/tests -q          # offline checks with synthetic records
python benchmarks/run_memorybench.py longmemeval --per-type 2 --json benchmarks/results/lme.json
python benchmarks/run_memorybench.py locomo --conversations 1 --markdown benchmarks/results/locomo.md
make memorybench                              # all of the above with the sample sizes below
```

Sample options: `--per-type N` (LongMemEval: first N questions of each of the six
types), `--limit N`, `--conversations N` and `--questions N` (LoCoMo). Without them a
run covers all 500 LongMemEval questions (about 20 s of ingestion each) or all ten
LoCoMo conversations. `--max-proposals N` overrides the per-source proposal cap
(default 12, `0` = no cap). `benchmarks/results/` is git-ignored.

By default the run is strict local: deterministic extraction, keyword retrieval,
answers that quote approved statements, and no network call after the download.
`--with-model` uses the configured OpenAI-compatible model and embedder instead
(`BRAIN_LLM_BASE_URL`, `BRAIN_LLM_API_KEY`, `BRAIN_LLM_MODEL`,
`BRAIN_LLM_EXTRACTION_ENABLED`, `BRAIN_EMBEDDING_*`). `--judge` (with `--with-model`)
also grades each answer with the benchmarks' own LLM-judge prompts on that model:
LongMemEval's `get_anscheck_prompt` and Mem0's LoCoMo `ACCURACY_PROMPT`, both read
from the pinned upstream files.

The benchmark is not part of `make test` or CI; `pytest api/tests` does not collect it.

## Measures

| Measure | Meaning |
| --- | --- |
| answered | Share of answerable questions given a grounded answer |
| evidence_recall_at_5 / _10 | Share of answerable questions with an item from a gold evidence session in the top 5 / 10 search results |
| cited_evidence | Share of answerable questions whose answer cites a gold evidence session |
| abstained_correctly | Share of unanswerable questions (LongMemEval `_abs`, LoCoMo category 5) where Open Brain abstained |
| f1 | LoCoMo's official token F1 per category (`task_eval/evaluation.py`, ported; an abstention reads as "Not mentioned.") |
| gold_token_recall | LongMemEval: share of the gold answer's tokens present in the answer (a rough offline proxy; the official metric is the LLM judge) |
| judge_accuracy | With `--judge` only: share the benchmark's LLM judge marked correct |

## Sample results

Run on 2026-12-24 from main at v2.14.0, strict local, Porter stemming on.
LongMemEval-S: the first two questions of each type (12 questions, 561 sessions,
6,582 approvals). LoCoMo: conversation `conv-26` (199 questions, 19 sessions, 228
approvals).

| Set | Questions | Answered | Evidence recall@5 | Recall@10 | Cited evidence | Abstained correctly | Answer score |
| --- | --- | --- | --- | --- | --- | --- | --- |
| Open Brain 154-question baseline ([baseline.md](baseline.md)) | 154 | 71/104 correct | Recall@8 0.846 | | | 40/50 | pass rate 0.721 |
| LongMemEval-S, 2 per type | 12 | 0.417 | 0.667 | 0.667 | 0.250 | (none in sample) | gold-token recall 0.041 |
| LoCoMo `conv-26` | 199 | 0.243 | 0.638 | 0.757 | 0.178 | 0.766 | F1 0.191 (categories 1-4: 0.013) |
| LongMemEval-S, 2 per type, `--max-proposals 0` | 12 | 0.583 | 1.000 | 1.000 | 0.500 | (none in sample) | gold-token recall 0.219 |
| LoCoMo `conv-26`, `--max-proposals 0` | 199 | 0.480 | 0.770 | 0.875 | 0.355 | 0.511 | F1 0.150 (categories 1-4: 0.039) |

LoCoMo by category (answered / recall@10 / F1): single-hop 0.229 / 0.771 / 0.021,
multi-hop 0.281 / 0.875 / 0.002, temporal 0.297 / 0.676 / 0.003, open-domain
0.077 / 0.615 / 0.033, adversarial abstained 0.766.

The baseline row is not directly comparable: its questions are written against
single-fact notes with known answer items, while these are long multi-session chats.
Reading the samples:

- Retrieval finds the right session for most answerable questions (recall@10 0.67 and
  0.76), but answers are quoted approved sentences, so token F1 against short gold
  answers is near zero. LoCoMo's overall F1 is mostly correct abstentions on
  adversarial questions. Answer-quality numbers comparable with memorybench's
  published ones need `--with-model --judge`.
- v2.14.0's stricter answer coverage makes Open Brain decline more often. Against the
  same samples on v2.13.1, LoCoMo answered fell from 0.566 to 0.243 and correct
  abstentions rose from 0.489 to 0.766. LongMemEval answered fell from 0.500 to 0.417,
  with no adversarial questions in that sample to gain from it.
- The deterministic extractor keeps 12 proposals per session (the review-queue cap),
  so facts outside the 12 best-scoring sentences never become canonical. Lifting the
  cap (`--max-proposals 0`) raises LongMemEval recall@10 from 0.667 to 1.000 and LoCoMo
  from 0.757 to 0.875. The tradeoff is far more approvals: 46,653 instead of 6,582 for
  the LongMemEval sample, and about 71 minutes of ingestion instead of four. Answering
  more often also lowers LoCoMo's correct abstentions from 0.766 to 0.511.
- Transcript proposals keep the speaker on the evidence span, not in the statement,
  so LoCoMo questions that name a speaker ("What did Caroline…") cannot use the name
  for retrieval, and adversarial questions that swap speakers get answered.
