"""One command to rebuild the index from everything in notes/.

added a note      -> plain run
edited a note     -> --fresh
deleted a note    -> --fresh, definitely

"""


import argparse
import time
from collections import Counter

from raw.chunker import chunk_notes
from raw.embedder import embed_chunks
from raw.store import ensure_index, upsert_chunk
from raw.config import INDEX_NAME, NOTES_DIR, UPSERT_BATCH_SIZE

def _wait_for(index, predicate, seconds: int = 60) -> int:
    """Poll describe_index_stats until predicate(count) holds. Returns the count.

    Pinecone is eventually consistent in BOTH directions — upsert and delete
    each return before the change is visible to queries. Skip this and
    `raw.evaluate` run straight after ingestion reads a half-built index and
    reports recall numbers that are pure fiction.
    """
    for _ in range(seconds):
        count = index.describe_index_stats().total_vector_count
        if predicate(count):
            return count
        time.sleep(1)
    return index.describe_index_stats().total_vector_count

def ingest(fresh: bool = False, upsert_batch_Size: int = UPSERT_BATCH_SIZE) -> int:
    # Make Chunks of Notes
    chunks = chunk_notes(notes_dir=NOTES_DIR)
    if not chunks:
        raise SystemExit(f"no chunks produced — is {NOTES_DIR} empty?")

    per_source = Counter(c.source for c in chunks)
    print(f"chunked {len(per_source)} notes -> {len(chunks)} chunks")
    for source, n in sorted(per_source.items()):
        print(f"   {n:>4}  {source}")

    # Embedd the chunks into Vector DB
    print(f"\nembedding {len(chunks)} chunks ...")

    t0 = time.perf_counter()
    vectors = embed_chunks(chunks=chunks)
    print(f"   {vectors.shape}  in {time.perf_counter() - t0:.1f}s")

    index = ensure_index(index_name=INDEX_NAME)

    # Upsert the Embeddings based on fresh

    if fresh:
        # Means delete all previous data from VectorDb
        before = index.describe_index_stats().total_vector_count
        print(f"\n--fresh: deleting {before} existing vectors")

        # Delete all data
        index.delete(delete_all=True)

        left = _wait_for(index, lambda c: c == 0)
        if left:
            print(f"   WARNING: {left} vectors still present after delete")


    # Now Upserting the Chunks embeddings
    t0 = time.perf_counter()
    sent = upsert_chunk(index=index, chunks=chunks, batch_size=UPSERT_BATCH_SIZE, vectors=vectors)
    print(f"\nupserted {sent} vectors into '{INDEX_NAME}' in {time.perf_counter() - t0:.1f}s")

    # Now wait a little bit since pinecone is eventual Consistent
    total = _wait_for(index, lambda c: c >= sent)
    if total < sent:
        print(f"   WARNING: index reports {total}, expected >= {sent}")

    stats = index.describe_index_stats()
    print(f"index now holds {stats.total_vector_count} vectors, dim {stats.dimension}")
    return sent



if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="rebuild the Pinecone index from notes/")
    ap.add_argument("--fresh", action="store_true",
                    help="wipe the index before upserting (after editing/deleting a note)")
    
    args = ap.parse_args()

    ingest(fresh=args.fresh)


    # Prove it is actually queryable before trusting the next eval run.
    from raw.retrieval import retrieve

    q = "What is an Availability Zone?"
    print(f"\nsmoke test — {q}")
    for rank, h in enumerate(retrieve(q, top_k=3), start=1):
        head = h.text.strip().split("\n")[0][:66]
        print(f"   #{rank} {h.score:.3f}  {h.id}  {head}")

