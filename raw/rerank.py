"""the cross-encoder stage.

    Embeddings were computed at INDEX time, when the query did not exist yet.
    MiniLM had to squash each chunk into 384 numbers that would have to work for
    every question we might ever ask. That compression is lossy, and no amount of
    fusing two lossy rankings undoes it.

    A cross-encoder does not compress. It takes the PAIR (query, chunk), glues them
    into one sequence, and runs attention across both — so "42U" in the query can
    attend directly to "1.75 inches" in the chunk. Nothing is precomputed.

    THAT IS ALSO WHY IT CANNOT REPLACE RETRIEVAL. The score only exists for a pair,
    so there is nothing to index: ranking the whole corpus means one forward pass
    per chunk, per query. The funnel is not an optimisation, it is the only way to
    use this model at all — cheap retrievers cut 1M -> 50, this cuts 25 -> 5.
"""

from sentence_transformers import CrossEncoder

from raw.retrieval import Hit
from raw.hybrid import hybrid
from raw.config import (
    RERANK_BATCH,
    RERANK_MAX_LENGTH,
    RERANK_MODEL,
    RERANK_CANDIDATES,
    FETCH_K,
    TOP_K
)

from dataclasses import replace

_RERANKER: CrossEncoder | None = None


def get_reranker() -> CrossEncoder:
    global _RERANKER
    if _RERANKER is None:
        model = CrossEncoder(
            RERANK_MODEL,
            max_length=RERANK_MAX_LENGTH,
            # fp16 halves both the weights and the activations. On a 4GB card that
            # is the difference between comfortable and OOM once MiniLM, torch's
            # CUDA context and this model are all resident at once.
            model_kwargs={"torch_dtype": "float16"},
        )
        # device is auto-detected; assert it rather than trust it, because CPU
        # inference here is ~20x slower and shows up only as "eval feels slow".
        assert str(model.device).startswith("cuda"), f"reranker on {model.device}, expected cuda"
        _RERANKER = model
    return _RERANKER


def score_pairs(query: str, texts: list[str]) -> list[float]:
    """(query, chunk) pairs -> one relevance number each. Order is preserved.

    WHAT THE NUMBER IS NOT: a probability, a percentage, or comparable across
    queries. sentence-transformers puts a sigmoid on single-label cross-encoders
    by default, so these land in 0..1 and LOOK calibrated. They are not. 0.83 on
    one query and 0.83 on another mean nothing to each other, and there is no
    threshold worth setting.

    WHAT IT IS: a valid ordering WITHIN one query's candidate set. That is the
    only claim the model makes, and it is the only one this pipeline needs.
    """
    return get_reranker().predict(
        [(query, t) for t in texts],
        batch_size=RERANK_BATCH,
        convert_to_numpy=True,
    ).tolist()


def rerank(query: str, hits: list[Hit], top_k: int = TOP_K) -> list[Hit]:
    """Reorder a candidate list. Never fetches, never adds — REORDER ONLY.

    That constraint is the whole contract. A chunk absent from `hits` is
    unreachable no matter how relevant it is, which is why RERANK_CANDIDATES
    (how deep the pool goes) matters more than any property of the model.
    Recall is decided upstream; this stage can only spend it well.
    """
    if not hits:
        return []

    scores = score_pairs(query, [h.text for h in hits])

    # id as tiebreak, same reason as hybrid.rrf: ties are real (the sigmoid
    # saturates — you just saw two probes land on 0.0001), and without it the
    # order falls back to pool order, making eval runs irreproducible.
    order = sorted(zip(scores, hits), key=lambda p: (-p[0], p[1].id))

    # The score's MEANING changes again: RRF ~0.03 in, cross-encoder 0..1 out.
    # Third distinct scale this Hit has carried — cosine, then RRF, now this.
    return [replace(h, score=s) for s, h in order[:top_k]]


def hybrid_rerank(
    query: str,
    top_k: int = TOP_K,
    candidates: int = RERANK_CANDIDATES,
    fetch_k: int = FETCH_K,
) -> list[Hit]:
    """The full funnel, in the Retriever shape evaluate.run() expects.

    1M chunks -> fetch_k each from dense and sparse -> RRF fuses to `candidates`
    -> cross-encoder cuts to top_k. Three narrowings, each model applied only
    where its cost is affordable.

    NOTE WHAT THIS DOES TO RRF'S JOB. Fusion no longer has to get the ORDER
    right — it only has to get the right chunk somewhere into `candidates`.
    Its job downshifted from ranking to recall, which is precisely why crude,
    magnitude-blind rank fusion is good enough here.
    """
    return rerank(query, hybrid(query, top_k=candidates, fetch_k=fetch_k), top_k=top_k)


def explain(query: str, top_k: int = TOP_K, candidates: int = RERANK_CANDIDATES) -> None:
    """Show the MOVEMENT — which chunk the reranker dragged up, and from where.

    This is the diagnostic that makes 8.4c's MRR number legible. A win shows up
    here as a large positive `move` on the chunk that turns out to be correct;
    "no change" means the reranker agreed with fusion and earned nothing.
    """
    pool = hybrid(query, top_k=candidates)
    was = {h.id: i for i, h in enumerate(pool, start=1)}      # position BEFORE
    final = rerank(query, pool, top_k=top_k)

    print(f"\nQ: {query}")
    print(f"   pool: {len(pool)} candidates from hybrid -> top {top_k}")
    print(f"\n   {'#':>2}  {'ce':>8}  {'was':>4}  {'move':>5}   id")
    for now, h in enumerate(final, start=1):
        delta = was[h.id] - now
        arrow = f"{delta:+d}" if delta else "—"
        print(f"   {now:>2}  {h.score:8.4f}  {was[h.id]:>4}  {arrow:>5}   {h.id}")



if __name__ == "__main__":
    import sys
    from raw.chunker import chunk_notes

    tok = get_reranker().tokenizer

    # Permanent guard: runs over the WHOLE corpus now, not one query's pool.
    # A single chunk over the limit is a silent scoring failure.
    worst = max(len(tok("a query of roughly typical length here", c.text)["input_ids"])
                for c in chunk_notes())
    assert worst <= RERANK_MAX_LENGTH, f"longest pair is {worst} tokens > {RERANK_MAX_LENGTH}"
    print(f"truncation guard: worst pair {worst}/{RERANK_MAX_LENGTH} tokens — clear")

    for q in sys.argv[1:] or [
        "carrier hotel",                                       # sparse #1, dense #4
        "users in one city say my game lags, what should I deploy?",  # dense #1, sparse MISS
        "I want cloud hardware physically in my own building",  # both MISSED at 8.3
    ]:
        explain(q)






