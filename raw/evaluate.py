"""Step 8.1 — the measuring stick, written BEFORE the thing it measures.

  BM25 (8.2), RRF (8.3) and reranking (8.4) are three separate claims that
  retrieval got better. Without a number, "better" is a vibe you cannot debug:
  you will not know whether hybrid helped, hurt, or did nothing at all — and
  reranking especially can quietly make things WORSE while feeling smarter.

  So this lands first and produces the dense-only BASELINE the next three steps
  have to beat.

  Three design decisions worth defending:

  1. GOLD IS KEYED ON TEXT, NOT ON CHUNK IDs.
     `01_AWS_Global_Infrastructure.md#7` is not a stable name — it moves the
     instant you touch MAX_TOKENS or OVERLAP_TOKENS, and your whole eval set
     silently rots. "42U" never moves. A hit is relevant if the chunk it
     returned CONTAINS the gold phrase.

  2. THE RETRIEVER IS A PARAMETER, NOT AN IMPORT.
     run() takes fn(query, k) -> list[Hit]. Today the only one is dense. In 8.2
     we pass bm25, in 8.3 hybrid, in 8.4 hybrid+rerank — one harness, four
     directly comparable numbers. If this file imported `retrieve` directly,
     you'd be copy-pasting the harness four times by Friday.

  3. QUERIES ARE TAGGED semantic / lexical.
     This is the whole THESIS of hybrid search: dense wins on paraphrase, BM25
     wins on rare exact tokens. A single aggregate average HIDES that. Split it
     and in 8.2 you will literally watch the mechanism work.
  """

from dataclasses import dataclass
from typing import Callable

from raw.config import (
    TOP_K,
    FETCH_K,
    RRF_K,
    RERANK_CANDIDATES
)
from raw.retrieval import Hit, retrieve, Retriever
from raw.rerank import hybrid_rerank


@dataclass(frozen=True)
class EvalQuery:
    query: str
    gold: tuple[str, ...]
    kind: str   # "semantic" / "lexical"


GOLD: list[EvalQuery] = [
    # ---- SEMANTIC: the question shares almost no vocabulary with the note.
    # Dense embedding's home turf. BM25 should do badly here — and that is the
    # point, not a bug.
    EvalQuery("how do I survive a data center catching fire?",
            ("(fire, power, flood)",
                "survive a data center failure",
                "Deploy across **multiple AZs**",
                ), "semantic"),
    EvalQuery("users in one city say my game lags, what should I deploy?",
            ("real-time gaming",
                "latency to users in a specific city",   # the Local Zone exam trigger
                ), "semantic"),
    EvalQuery("talking to a satellite without owning any antennas",
            ("satellite communications as a service",
                "communicate with a satellite without building infrastructure",
                "no antennas, no real-estate, no maintenance crew",
                ), "semantic"),
    EvalQuery("keeping customer information inside national borders",
            ("stay within specific borders",
                "The physical/geographic location where data and cloud resources reside",
                "some data must legally stay in a country",
                ), "semantic"),
    EvalQuery("I want cloud hardware physically in my own building",
            ("rack of AWS-built servers",
                "running **on-premises**",
                "**Outposts rack** | Full **42U** cabinet",
                "in your own data center",       # Topic 05's Outposts row
                ), "semantic"),

    EvalQuery("my reporting dashboard is hammering the database and slowing down checkout",
            ("offload read traffic",), "semantic"),
    EvalQuery("we have 80 terabytes on site and shipping it over the wire would take months",
            ("Storage Optimized = 80 TB",), "semantic"),
    EvalQuery("someone deleted a bucket last week and nobody knows who",
            ("audit of API calls",
                "API call history",
                ), "semantic"),
    EvalQuery("we can promise three years of steady usage and want the bill lower",
            ("commitment buys discount",), "semantic"),
    EvalQuery("batch jobs that can restart safely — make them as cheap as possible",
            ("spare capacity",), "semantic"),
    EvalQuery("stop any team in the org from turning on services we have not approved",
            ("maximum permissions for an entire account",), "semantic"),

    # ---- LEXICAL: rare exact tokens — region codes, units, numbers, jargon.
    # A 384-dim MiniLM vector SMEARS these: "42U" and "48U" land in nearly the
    # same place, and "ap-south-1" is mostly subword noise. An inverted index
    # nails them, because their IDF is enormous and they live in exactly one
    # short posting list.
    EvalQuery("42U", ("42U",), "lexical"),
    EvalQuery("what is ap-south-1", ("ap-south-1",), "lexical"),
    EvalQuery("1.75 inches", ("1.75 inches",), "lexical"),
    EvalQuery("Direct Connect 50 Mbps bandwidth tier", ("50 Mbps",), "lexical"),
    EvalQuery("carrier hotel", ("carrier hotel",), "lexical"),
    EvalQuery("us-west-2", ("us-west-2",), "lexical"),
    EvalQuery("48U rack height", ("48U",), "lexical"),
    EvalQuery("S3 Transfer Acceleration", ("S3 Transfer Acceleration",), "lexical"),
    EvalQuery("Route 53", ("Route 53",), "lexical"),
    EvalQuery("1 Gbps or 10 Gbps", ("1 Gbps or 10 Gbps",), "lexical"),

]

def isRelevant(hit: Hit, eq: EvalQuery) -> bool:
    text = hit.text.lower()
    return any(t.lower() in text for t in eq.gold)


def verify_gold(eqs: list[EvalQuery] = GOLD) -> None:
    """Fail loudly if a gold phrase exists in no chunk.
      """

    from raw.chunker import chunk_notes

    corpus = [t.text.lower() for t in chunk_notes()]

    for e in eqs:
        for g in e.gold:
            assert any(g.lower() in t for t in corpus), \
                f"gold phrase absent from every chunk: {g!r}  (query: {e.query!r})"

            

@dataclass(frozen=True)
class QueryResult:
    eq: EvalQuery
    rank: int | None

def run(fn: Retriever, eqs: list[EvalQuery] = GOLD, k: int = TOP_K) -> list[QueryResult]:
    results: list[QueryResult] = []
    for eq in eqs:
        hits = fn(eq.query, k)
        rank = next((i for i, h in enumerate(hits, start=1) if isRelevant(h, eq)), None)
        results.append(QueryResult(eq, rank))
    return results

def summarize(results: list[QueryResult]) -> tuple[float, float]:
    """(hit_rate@k, MRR@k).

    hit_rate = did the right chunk appear ANYWHERE in top-k. This is what the
    generator cares about: if the chunk isn't in the context, no amount of
    prompting saves the answer.
    MRR = 1/rank of the first relevant hit, averaged. This is what RERANKING
    moves. A step can leave hit_rate flat and still be a real win by dragging
    the right chunk from #4 to #1 — MRR is the only metric that sees it.
    """
    if not results:
        return 0.0, 0.0
    n = len(results)
    hit = sum(1 for r in results if r.rank is not None) / n
    mrr = sum(1 / r.rank for r in results if r.rank is not None) / n
    return hit, mrr


def report(name: str, results: list[QueryResult], k: int = TOP_K) -> None:
    print(f"\n{'=' * 72}\n  {name}   (k={k}, {len(results)} queries)\n{'=' * 72}")

    for r in results:
        mark = f"#{r.rank}" if r.rank else "MISS"
        flag = " " if r.rank == 1 else ("." if r.rank else "✗")
        print(f"  {flag} {mark:>5}  [{r.eq.kind:<8}] {r.eq.query[:52]}")

    # The per-kind split is the whole reason this harness exists. Watch the
    # `lexical` row in 8.2 and the `semantic` row stay put — that is hybrid
    # search proving itself instead of you taking its word for it.
    print()
    for kind in ("semantic", "lexical"):
        subset = [r for r in results if r.eq.kind == kind]
        h, m = summarize(subset)
        print(f"  {kind:<9}  hit={k} {h:.2f}   MRR {m:.3f}   ({len(subset)} q)")

    h, m = summarize(results)

    print(f"  {'OVERALL':<9}  hit={k} {h:.2f}   MRR {m:.3f}")


def compare(name_a: str, a: list[QueryResult], name_b: str, b: list[QueryResult]) -> None:
    """Per-query diff between two retrievers. The aggregate is the headline;
    this is the story. A step that lifts MRR overall while wrecking three
    semantic queries is not a step you want, and only this view says so.
    """
    print(f"\n{'=' * 72}\n  {name_a}\n    ->  {name_b}\n{'=' * 72}")
    for ra, rb in zip(a, b):
        assert ra.eq is rb.eq, "result lists must come from the same GOLD, in order"
        # reciprocal rank, with MISS as 0 — the same quantity MRR averages, so
        # "better/worse" here means exactly what it means in the summary.
        sa = 1 / ra.rank if ra.rank else 0.0
        sb = 1 / rb.rank if rb.rank else 0.0
        mark = "WORSE" if sb < sa else ("better" if sb > sa else "")
        pa = f"#{ra.rank}" if ra.rank else "MISS"
        pb = f"#{rb.rank}" if rb.rank else "MISS"
        print(f"  {pa:>5} -> {pb:>5}  {mark:<7} [{ra.eq.kind:<8}] {ra.eq.query[:44]}")


if __name__ == "__main__":
    verify_gold()

    k = TOP_K

    from raw.store import ensure_index
    from raw.sparse import search as sparse_search
    from raw.hybrid import hybrid

    stats = ensure_index().describe_index_stats()
    assert stats.total_vector_count > 0, "index is empty — run `python -m raw.store` first"


    dense  = run(lambda q, kk: retrieve(query=q, top_k=kk), k=k)
    sparse = run(lambda q, kk: sparse_search(query=q, top_k=kk), k=k)
    fused  = run(lambda q, kk: hybrid(q, kk), k=k)
    reranked = run(lambda q, kk: hybrid_rerank(q, kk), k=k)


    report("BASELINE — dense only", dense, k=k)
    report("SPARSE only", sparse, k=k)
    report(f"HYBRID — RRF_K={RRF_K}, fetch_k={FETCH_K}", fused, k=k)
    report(f"HYBRID + RERANK — bge-reranker-base, {RERANK_CANDIDATES} candidates", reranked, k=k)

    compare("hybrid", fused, "hybrid + rerank", reranked)

    for rk in (1, 5, 10, 20, 60):
        report(f"HYBRID — RRF_K={rk}", run(lambda q, kk: hybrid(q, kk, rank_constant=rk), k=k), k=k)











