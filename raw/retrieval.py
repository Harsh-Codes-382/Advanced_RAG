import sys
from dataclasses import dataclass
import numpy as np

from raw.config import TOP_K
from raw.embedder import embed_query, embed_text
from raw.store import ensure_index

from typing import Callable



@dataclass(frozen=True)
class Hit:
    """Search result got from pinecone response"""
    score: float
    index: int
    id: str
    source: str
    text: str

Retriever = Callable[[str, int], list[Hit]]

def retrieve(query: str, top_k: int = TOP_K) -> list[Hit]:
    """Question -> result top_k chunks, best first."""
    index = ensure_index()

    res = index.query(
        vector=embed_query(query).tolist(), # since np.ndarray is not serilizable so, convert it into list
        top_k=top_k,
        include_metadata=True
    ) 

    return [
        Hit(
            index=int(m.metadata["index"]),
            source=m.metadata["source"],
            id=m.id,
            score=m.score,
            text=m.metadata["text"]
        )
        for m in res.matches
    ]

def best_window(query: str, text: str, context: int = 1) -> list[tuple[bool, str]]:
    """Find the line inside a chunk that actually matched, plus its neighbours.

    Returns [(is_the_match, line), ...] for a small window.

    This is a DIAGNOSTIC, not a reranker — it never changes the order of hits.
    It exists because a 200-token chunk spans several ideas, and you cannot judge
    a hit by its first line: with fixed-size chunks the first line is usually the
    tail of the PREVIOUS section.
    """
    lines = [ln for ln in text.splitlines() if ln.strip()]
    if not lines:
        return []

    # Same trick as step 3, one level down: (n_lines, 384) @ (384,) -> (n_lines,).
    # Costs one extra encode of ~15 short lines per hit. Trivial on GPU.
    scores = embed_text(lines) @ embed_query(query)
    best = int(np.argmax(scores))

    lo = max(0, best - context)
    hi = min(len(lines), best + context + 1)
    return [(i == best, lines[i]) for i in range(lo, hi)]


def show(query: str, hits: list[Hit]) -> None:
    print(f"\nQ: {query}")

    if not hits:
        print("   (no hits — is the index populated? run: python -m raw.store)")
        return

    for rank, h in enumerate(hits, start=1):
        print(f"\n  #{rank}  {h.score:.3f}  {h.id}")
        for is_match, line in best_window(query, h.text):
            marker = "▸" if is_match else " "     # ▸ marks the line that actually scored
            print(f"      {marker} {line.strip()[:88]}")

    # THE NUMBER TO ACTUALLY READ. MiniLM cosine values are uncalibrated — 0.48 does
    # not mean "48% relevant" and there is no threshold worth setting. The signal is
    # the DISTANCE between the top hit and the middle of the pack. A wide gap means
    # the index knows which chunk is right; a narrow one means it is guessing and
    # your generator will get fed near-random context.
    if len(hits) >= 3:
        gap = hits[0].score - hits[2].score
        verdict = "confident" if gap >= 0.10 else "FLAT — top hit is not clearly winning"
        print(f"\n  gap #1→#3: {gap:.3f}   ({verdict})")


if __name__ == "__main__":
    # python -m raw.retrieval "your question"   -> that one question
    # python -m raw.retrieval                   -> the three baseline questions
    queries = sys.argv[1:] or [
        "What is an Availability Zone?",
        "How do I get a private connection to AWS?",
        "What is a CloudFront edge location?",
    ]

    # Loud failure beats silent emptiness. ensure_index() would happily hand back a
    # freshly-created EMPTY index if it had been deleted, and every query would
    # return zero hits with no error at all.
    stats = ensure_index().describe_index_stats()
    assert stats.total_vector_count > 0, "index is empty — run `python -m raw.store` first"

    for q in queries:
        show(q, retrieve(q))




