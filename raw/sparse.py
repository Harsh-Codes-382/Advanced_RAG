"""the lexical half of hybrid search, on a real server-side index.

  A SECOND Pinecone index holding SPARSE vectors, produced by Pinecone's hosted
  `pinecone-sparse-english-v0`. The inverted index lives on Pinecone's disks, not
  in RAM, and a query opens only the posting lists for the terms it names.
  That is the scaling property rank_bm25 can't give.

  IT IS NOT BM25
  `pinecone-sparse-english-v0` is LEARNED sparse (SPLADE family): a transformer
  decides which term ids fire and how strongly, and it EXPANDS — a chunk about
  "AWS-managed rack on-premises" gets weight on term ids for words it never
  literally contains. So it should beat BM25 on the vocabulary mismatch measured
  at 8.1 (the Outposts miss), while keeping BM25's exact-token strength.

  WHY A SECOND INDEX rather than sparse+dense in one record: `aws-notes` is
  metric="cosine", and single-index hybrid requires metric="dotproduct". Metric
  is immutable, so merging would mean rebuilding the dense side too. Each retriever stays independently
  inspectable.
  """

from collections import deque
import time

from pinecone import ServerlessSpec
from pinecone.exceptions import PineconeApiException

from raw.chunker import chunk_notes, Chunk, count_tokens, embeddable_text
from raw.store import wait_for, get_pc
from raw.retrieval import Hit
from raw.config import (
    INDEX_CLOUD,
    SPARSE_EMBED_BATCH,
    SPARSE_EMBED_MODEL,
    SPARSE_INDEX_METRIC,
    SPARSE_INDEX_NAME,
    SPARSE_MAX_RETRIES,
    SPARSE_TOKENS_PER_MIN,
    UPSERT_BATCH_SIZE,
    INDEX_REGION,
    TOP_K
)

_SPARSE_INDEX = None



class _TokenPacer:
    """A rolling 60-second token budget, so we never trip the 429 in the first place.

    Pinecone caps pinecone-sparse-english-v0 at 250,000 tokens per minute, per
    project, PER input_type. This corpus is ~285k tokens, so a full ingest
    physically cannot fit inside one minute — it must be paced, not retried.

    We budget against cl100k counts (tiktoken, free and local), then correct the
    window with the ACTUAL usage Pinecone reports back. The two tokenizers
    disagree — the same undercount you already met at MAX_TOKENS and
    CONTEXT_MAX_TOKENS — which is exactly why the configured budget is 200k and
    not 250k. The margin is the disagreement.
    """

    def __init__(self, tokens_per_min: int):
        self.budget = tokens_per_min
        self.window: deque[tuple[float, int]] = deque()   # (sent_at, tokens)

    def _spent(self, now: float) -> int:
        # Anything older than 60s no longer counts against us.
        while self.window and now - self.window[0][0] >= 60.0:
            self.window.popleft()
        return sum(tokens for _, tokens in self.window)

    def hold(self, tokens: int) -> None:
        """Block until `tokens` more would fit inside the rolling minute."""
        while True:
            now = time.monotonic()
            spent = self._spent(now)

            # `not self.window` is the deadlock guard: if one batch alone exceeds
            # the whole budget, waiting can never help, so send it and let the
            # retry path deal with the 429.
            if not self.window or spent + tokens <= self.budget:
                return

            sleep = 60.0 - (now - self.window[0][0]) + 0.1
            print(f"   pacing: {spent:,} tokens in the last minute, sleeping {sleep:.0f}s")
            time.sleep(sleep)

    def charge(self, tokens: int) -> None:
        self.window.append((time.monotonic(), tokens))


def _embed_batch(pc, batch: list[str], input_type: str, pacer: _TokenPacer):
    """One embed call, paced beforehand and retried on 429."""
    estimate = sum(count_tokens(t) for t in batch)

    for attempt in range(SPARSE_MAX_RETRIES):
        pacer.hold(estimate)
        try:
            res = pc.inference.embed(
                model=SPARSE_EMBED_MODEL,
                inputs=batch,
                parameters={"input_type": input_type},
            )
        except PineconeApiException as e:
            # No dedicated 429 class in this SDK — check the status the
            # exception carried over from the HTTP response.
            if getattr(e, "status", None) != 429 or attempt == SPARSE_MAX_RETRIES - 1:
                raise
            # A 429 means our estimate ran low. Charge it to the window anyway
            # so the pacer tightens, then wait out the rest of the minute.
            pacer.charge(estimate)
            backoff = 20 * (attempt + 1)
            print(f"   429 rate limited — backing off {backoff}s "
                f"(attempt {attempt + 1}/{SPARSE_MAX_RETRIES})")
            time.sleep(backoff)
            continue

        # Correct the window with what Pinecone ACTUALLY charged, not our guess.
        pacer.charge(res.usage.total_tokens)
        return res

    raise RuntimeError("unreachable — the loop either returns or raises")


def embed_sparse(texts: list[str], input_type: str) -> list[dict]:
    # input_type passage means this text is for indexing not query
    # and query means this texts is a query which runs on indexed data
    if input_type not in ("passage", "query"):
        raise ValueError(f"input_type must be 'passage' or 'query', got {input_type!r}")

    pc = get_pc()
    pacer = _TokenPacer(SPARSE_TOKENS_PER_MIN)
    out: list[dict] = []

    noisy = len(texts) > SPARSE_EMBED_BATCH        # stay quiet for single queries



    # The inference API caps inputs per request, If we get a 400 complaining about batch size,
    # lower SPARSE_EMBED_BATCH — the cap is Pinecone's, not ours.
    for i in range(0, len(texts), SPARSE_EMBED_BATCH):
        res = _embed_batch(pc, texts[i:i + SPARSE_EMBED_BATCH], input_type, pacer)
        # Each element is a SparseEmbedding carrying .sparse_indices and
        # .sparse_values. Convert to plain dicts AT THE BOUNDARY so Pinecone's
        # OpenAPI model classes never leak downstream — same discipline as
        # lc/rag.py converting Document -> Hit immediately.

        out.extend({"indices": e.sparse_indices, "values": e.sparse_values} for e in res)
        if noisy:
            print(f"   embedded {min(i + SPARSE_EMBED_BATCH, len(texts))}/{len(texts)}")


    return out


def ensure_sparse_index():
    pc = get_pc()
    if not pc.has_index(SPARSE_INDEX_NAME):
        pc.create_index(
            spec=ServerlessSpec(cloud=INDEX_CLOUD, region=INDEX_REGION),
            name=SPARSE_INDEX_NAME,
            metric=SPARSE_INDEX_METRIC,
            vector_type="sparse"
        )
    desc = pc.describe_index(name=SPARSE_INDEX_NAME)

    assert desc.vector_type == "sparse", \
        f"index '{SPARSE_INDEX_NAME}' is {desc.vector_type}, expected sparse"
    assert desc.metric == SPARSE_INDEX_METRIC, \
        f"index '{SPARSE_INDEX_NAME}' uses {desc.metric}, config says {SPARSE_INDEX_METRIC}"

    return pc.Index(SPARSE_INDEX_NAME)


def get_sparse_index():
    global _SPARSE_INDEX
    if _SPARSE_INDEX is None:
        _SPARSE_INDEX = ensure_sparse_index()

    return _SPARSE_INDEX


def to_sparse_records(chunks: list[Chunk], sparse: list[dict]) -> list[dict]:
    """Identical id scheme and metadata to raw.store.to_records — deliberately.

    RRF fuses two ranked lists by matching
    candidates BY ID, so `09_EC2.md#7` must denote the same chunk in both
    indexes. Let the id schemes drift and fusion silently treats one chunk as
    two different documents, which looks like it works and quietly halves the precision.
    """

    assert len(chunks) == len(sparse), f"{len(chunks)} chunks vs {len(sparse)} vectors"

    return [
        {
            "id": f"{c.source}#{c.index}",
            "sparse_values": s,
            "metadata":{
                "text": c.text,
                "source": c.source,
                "index": c.index,
                "start": c.start,
                "end": c.end,
                "n_token": c.n_token
            },
        }
        for c, s in zip(chunks, sparse)
    ]


def build(chunks: list[Chunk] | None = None, fresh: bool = False) -> int:
    """chunk -> hosted sparse embed -> upsert. Returns how many vectors landed."""

    import time
    chunks = chunk_notes() if chunks is None else chunks
    if not chunks:
        raise RuntimeError("no chunks to index — is notes/ empty?")

    index = ensure_sparse_index()

    if fresh:
        before = index.describe_index_stats().total_vector_count
        if before:
            print(f"--fresh: deleting {before} existing sparse vectors")
            index.delete(delete_all=True)
            left = wait_for(index, lambda c: c == 0)
            if left:
                print(f"   WARNING: {left} vectors still present after delete")


    print(f"sparse-embedding {len(chunks)} chunks via {SPARSE_EMBED_MODEL} ...")
    t0 = time.perf_counter()

    vectors = embed_sparse([embeddable_text(t) for t in chunks], "passage")
    nnz = sum(len(v["indices"]) for v in vectors) / len(vectors)
    print(f"   {len(vectors)} vectors, {nnz:.0f} non-zero terms each, "
        f"in {time.perf_counter() - t0:.1f}s")

    records = to_sparse_records(chunks=chunks, sparse=vectors)

    t0 = time.perf_counter()
    sent = 0

    for i in range(0, len(records), UPSERT_BATCH_SIZE):
        batch = records[i:i + UPSERT_BATCH_SIZE]
        index.upsert(vectors=batch)
        sent += len(batch)

    print(f"upserted {sent} sparse vectors into '{SPARSE_INDEX_NAME}' "
            f"in {time.perf_counter() - t0:.1f}s")

    total = wait_for(index, lambda c: c >= sent)
    if total < sent:
        print(f"   WARNING: index reports {total}, expected >= {sent}")
    print(f"index now holds {total} sparse vectors")
    return sent


def search(query: str, top_k: int = TOP_K, index = None) -> list[Hit]:
    """Question -> top_k chunks from the sparse index, best first.

    Same signature and return type as raw.retrieval.retrieve, so raw.evaluate
    swaps one for the other with no other change.

    input_type="query", NOT "passage". This is the asymmetry that has no
    error message: embed the question as a passage and every score degrades
    quietly while the code keeps working.
    """

    idx = index if index is not None else get_sparse_index()

    sparse = embed_sparse(texts=query, input_type="query")[0]

    res = idx.query(
        top_k=top_k,
        sparse_vector=sparse,
        include_metadata=True   # the chunk text lives here, as with the dense index
    )

    return [
        Hit(
            score=m.score,
            # int() because Pinecone hands metadata numbers back as float64 —
            # the same float64 that bit you at step 5 (`chunk 2.0`).
            index=int(m.metadata["index"]),
            source=m.metadata["source"],
            id=m.id,
            text=m.metadata["text"],
        )
        for m in res.matches
    ]







if __name__ == "__main__":

    import argparse
    import sys

    ap = argparse.ArgumentParser(description="build or query the sparse index")
    ap.add_argument("--fresh", action="store_true", help="wipe before upserting")
    ap.add_argument("--build", action="store_true", help="ingest instead of query")
    ap.add_argument("query", nargs="*", help="questions to run")
    args = ap.parse_args()

    if args.build or args.fresh:
        build(fresh=args.fresh)
        sys.exit(0)

    # Defaults are the three dense failures diagnosed at 8.1.
    queries = args.query or [
        "carrier hotel",                                        # dense: #4, behind pricing tables
        "what is ap-south-1",                                   # dense: matched "code" -> promo code
        "I want cloud hardware physically in my own building",  # dense: MISSED entirely
    ]

    for q in queries:
        print(f"\nQ: {q}")
        for rank, h in enumerate(search(q), start=1):
            head = h.text.strip().split("\n")[0]
            print(f"   #{rank} {h.score:7.3f}  {h.id:<42} {head}")











    



