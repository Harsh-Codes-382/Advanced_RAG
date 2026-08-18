# Advanced RAG

A RAG pipeline I built from scratch in plain Python to actually understand the
retrieval layer, not just wire a framework together. The corpus is my own AWS
notes (24 markdown files). Everything runs against Pinecone.

The point of the project wasn't "build a chatbot" — it was to measure what each
retrieval step is actually worth, on a fixed gold set, before believing it helps.

## The finding

The reranker's value tracks chunk size.

- With ~200-token chunks (my default), the cross-encoder reranker *hurts*:
  0.652 vs 0.726 MRR. The fused hybrid results were already good enough that
  re-ordering them mostly did damage.
- With ~64-token chunks (one table row each), the reranker *wins*:
  0.679 vs 0.629. Small chunks make the first-pass ranking noisier, and that's
  where a reranker earns its keep.

So "add a reranker" is not free advice. It depends on what your chunks look
like. On this corpus, at my chunk size, the right move was to leave it off.

## Best config

Hybrid retrieval (dense + BM25 fused with RRF), heading prefix on embeddings,
`RRF_K = 1`, reranker off.

- 2075 chunks
- MRR 0.726, hit@5 0.81
- measured on a hand-written gold set of ~20 questions (`raw/evaluate.py`)

Gold is keyed on text the answer must contain, not on chunk IDs, so re-chunking
doesn't invalidate the eval.

## Layout

- `raw/` — the real project. Custom chunker, embedder (all-MiniLM-L6-v2, 384d),
  BM25 sparse, RRF hybrid fusion, cross-encoder reranker (bge-reranker-base,
  off by default), generation (claude-haiku-4-5), and the eval harness.
- `lc/` — a partial LangChain version (dense retrieval + generation) that reuses
  the `raw/` types. Left unfinished on purpose: once the custom pipeline was
  measured and understood, re-building hybrid/rerank in a framework would only
  re-teach concepts I'd already proven out. Kept as a reference, not a parity target.

## Two decisions worth knowing about

- `TABLE_ROW_CHUNKS` (config): I tried splitting markdown tables one chunk per
  row. It regressed the fused pipeline (0.726 -> 0.629) — the tiny rows flooded
  the candidate pool and crowded out the prose that answers. Kept as a toggle
  because it's the evidence for the finding above, but it's off.
- `CLAUDE_TOKEN_SAFETY = 1.35` (config): the context budget counts tokens with
  cl100k (OpenAI's tokenizer) but the text goes to Claude, which runs 1.10-1.32x
  higher on this corpus. The 1.35 factor inflates the local count so the budget
  errs long instead of overflowing. Measured, not guessed — and calibrated to
  *this* corpus and claude-haiku-4-5, so it'd need re-measuring if either changes.

## Running it

Set the keys in `.env` (Pinecone + Anthropic), then:

    python -m raw.ingestion      # chunk + embed + upsert (use --fresh to rebuild)
    python -m raw.evaluate       # run the gold set, print hit@k / MRR per retriever
    python -m raw.generate       # answer a query end to end

## What I deliberately didn't do

- No reranker in the default path (see the finding).
- No LangChain parity (see `lc/`).
- No more tuning. The stopping point was set before the last round of
  experiments, and 0.726 / 0.81 met it.
