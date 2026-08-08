"""Reciprocal Rank Fusion: one ranked list out of two incomparable ones.

dense and sparse fail on almost entirely different queries. 
~Sparse rescues dense on 4 of the 15, dense rescues sparse on 3, both already agree on 7. 
Fusion's job is to collect the wins without inheriting the losses.
"""     

from collections import defaultdict
from dataclasses import dataclass, replace

from raw.retrieval import Hit, retrieve
from raw.sparse import search as sparse_search
from raw.config import (
    RRF_K,
    FETCH_K,
    TOP_K
)

@dataclass(frozen=True)
class Fused:
    hit: Hit
    score: float    # the RRF score — not a cosine, not a dot product
    ranks: dict[str, int]    # retriever -> 1-based rank; absent = it never returned this


def rrf(rankings: dict[str, list[Hit]], rank_constant: int = RRF_K) -> list[Fused]:
    """score(d) = sum over retrievers of  1 / (rank_constant + rank_r(d))

    WHY RANKS AND NOT SCORES — the entire reason this algorithm exists.
    Dense returns cosine similarities in 0..1 (your top hits sit around 0.4-0.7).
    Sparse returns dot products with no upper bound (your top hits ran 4.9-9.9).
    Averaging them would let sparse outvote dense by an order of magnitude for
    no reason but units. Normalising instead (min-max, z-score) needs a
    calibration you do not have and which shifts per query. 
    Ranks are unit-free, so RRF sidesteps the problem
    rather than trying to solve it.

    WHAT rank_constant DOES — it damps how much the top rank dominates:

        k=0    rank1 = 1.0000, rank2 = 0.5000   -> #1 worth 2x #2, winner-takes-all
        k=60   rank1 = 0.0164, rank2 = 0.0161   -> nearly flat, AGREEMENT decides

    At k=60, two retrievers ranking a chunk #10 each (2/70 = 0.0286) BEATS one
    retriever ranking it #1 alone (1/61 = 0.0164). That is voting, not
    averaging, and it is the deliberate behaviour. 60 comes from Cormack et al.
    2009 and is the default in Elasticsearch's `rrf` retriever.

    THE COST OF THAT CHOICE, stated up front: a query only ONE retriever
    understands can have its correct chunk pushed below chunks both retrievers
    rank mediocrely. That is the specific risk to watch in the semantic row.

    A DOCUMENT MISSING FROM A LIST CONTRIBUTES NOTHING — it is not penalised.
    A retriever with no opinion abstains rather than voting against. That
    asymmetry is what makes RRF robust to one retriever being useless for a
    given query.
    """

    scores: dict[str, float] = defaultdict(float)
    ranks: dict[str, dict[str, int]] = defaultdict(dict)
    best: dict[str, Hit] = {}

    for name, hits in rankings.items():
        for position, h in enumerate(hits, start = 1):
            scores[h.id] += 1.0 / (rank_constant + position)
            ranks[h.id][name] = position
            # setdefault: whichever list saw it first supplies the Hit object.
            # Safe because both indexes store identical text and metadata — the
            # only thing that differs is `score`, which we overwrite anyway.

            best.setdefault(h.id, h)

    fused = [Fused(hit=best[sc_id], score=scores[sc_id], ranks=ranks[sc_id]) for sc_id in scores]

    # Sort by score, then by id. The id tiebreak is not cosmetic: ties are
    # common (a chunk seen only by dense at #3 scores exactly the same as one
    # seen only by sparse at #3), and without it the order would depend on dict
    # insertion order, making eval runs non-reproducible.
    fused.sort(key= lambda f: (-f.score, f.hit.id))

    return fused

def hybrid(query: str, top_k: int = TOP_K, fetch_k: int = FETCH_K, rank_constant: int = RRF_K) -> list[Hit]:
    """Question -> top_k chunks, fused from both indexes. Matches the Retriever shape.

    fetch_k IS THE KNOB THAT MATTERS, and it must be larger than top_k.
    Each retriever returns its own top fetch_k; only then do we fuse and cut to
    top_k. Fetch just 5 from each and a chunk dense ranks #12 while sparse ranks
    #3 can never be seen — yet that chunk is precisely what fusion exists to
    find. Over-fetching is nearly free: both indexes return top-50 for the same
    latency as top-5.
    """

    fused = rrf({
        "dense": retrieve(query, top_k=fetch_k),
        "sparse": sparse_search(query=query, top_k=fetch_k)
    }, rank_constant=rank_constant)

    # replace() gives a new frozen Hit with the RRF score swapped in — Hit is
    # frozen precisely so this can't be done by mutation. Note the score's
    # MEANING changed: ~0.03 here is a strong hit, not a weak one.

    return [replace(f.hit, score=f.score) for f in fused[:top_k]]


def explain(query: str, top_k: int = TOP_K, fetch_k: int = FETCH_K) -> None:
    """Show the vote: each finalist's rank in both pools, and its RRF score."""
    dense_hits = retrieve(query, top_k=fetch_k)
    sparse_hits = sparse_search(query, top_k=fetch_k)
    fused = rrf({"dense": dense_hits, "sparse": sparse_hits})

    overlap = len(dense_hits) + len(sparse_hits) - len(fused)
    print(f"\nQ: {query}")
    print(f"   pools: dense {len(dense_hits)}, sparse {len(sparse_hits)}, "
        f"union {len(fused)}, agreed on {overlap}")
    print(f"\n   {'#':>2}  {'rrf':>7}  {'dense':>5} {'sparse':>6}   id")
    for rank, f in enumerate(fused[:top_k], start=1):
        d = f.ranks.get("dense", "—")
        s = f.ranks.get("sparse", "—")
        print(f"   {rank:>2}  {f.score:.5f}  {str(d):>5} {str(s):>6}   {f.hit.id}")


if __name__ == "__main__":
    import sys

    queries = sys.argv[1:] or [
        "carrier hotel",                                        # sparse #1, dense #4
        "users in one city say my game lags, what should I deploy?",   # dense #1, sparse MISS
        "I want cloud hardware physically in my own building",  # both MISS — fusion can't fix this
    ]

    for q in queries:
        explain(q)








            




         