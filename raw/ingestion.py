"""One command to rebuild the index from everything in notes/.

added a note      -> plain run
edited a note     -> --fresh
deleted a note    -> --fresh, definitely

"""


import argparse
import time
from collections import Counter

from raw.chunker import chunk_notes, embeddable_text, count_embed_tokens
from raw.embedder import embed_chunks
from raw.store import ensure_index, upsert_chunk, wait_for
from raw.config import INDEX_NAME, NOTES_DIR, UPSERT_BATCH_SIZE, EMBED_MAX_SEQ
from raw.sparse import  build as build_sparse


def ingest(fresh: bool = False, sparse: bool = False, upsert_batch_Size: int = UPSERT_BATCH_SIZE) -> int:
    # Make Chunks of Notes
    chunks = chunk_notes(notes_dir=NOTES_DIR)
    if not chunks:
        raise SystemExit(f"no chunks produced — is {NOTES_DIR} empty?")

    # Here we are checking if any chunk size is greater than 254 max Token cap for this embedding model
    limit = EMBED_MAX_SEQ - 2
    widest_n, widest = max(
        ((count_embed_tokens(embeddable_text(c)), c) for c in chunks),
        key=lambda pair: pair[0],
    )
    assert widest_n <= limit, (
        f"{widest.source}#{widest.index} is {widest_n} wordpiece tokens with its "
        f"heading prefix, over the {limit} usable — lower MAX_TOKENS in config.py"
    )
    print(f"widest embeddable text: {widest_n}/{limit} wordpiece  ({widest.source}#{widest.index})")


    if sparse:
        print()
        build_sparse(chunks=chunks, fresh=fresh)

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
        if before:
            print(f"\n--fresh: deleting {before} existing vectors")

            # Delete all data
            index.delete(delete_all=True)

            left = wait_for(index, lambda c: c == 0)
            if left:
                print(f"   WARNING: {left} vectors still present after delete")


    # Now Upserting the Chunks embeddings
    t0 = time.perf_counter()
    sent = upsert_chunk(index=index, chunks=chunks, batch_size=upsert_batch_Size, vectors=vectors)
    print(f"\nupserted {sent} vectors into '{INDEX_NAME}' in {time.perf_counter() - t0:.1f}s")

    # Now wait a little bit since pinecone is eventual Consistent
    total = wait_for(index, lambda c: c >= sent)
    if total < sent:
        print(f"   WARNING: index reports {total}, expected >= {sent}")

    stats = index.describe_index_stats()
    print(f"index now holds {stats.total_vector_count} vectors, dim {stats.dimension}")
    return sent



if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="rebuild the Pinecone index from notes/")
    ap.add_argument("--fresh", action="store_true",
                    help="wipe the index before upserting (after editing/deleting a note)")
    ap.add_argument("--no-sparse", action="store_true",
                    help="build only the dense index (skip ~2 min of paced embedding)")
    
    args = ap.parse_args()

    ingest(fresh=args.fresh, sparse=not args.no_sparse)


    # Prove it is actually queryable before trusting the next eval run.
    from raw.retrieval import retrieve

    q = "What is an Availability Zone?"
    print(f"\nsmoke test — {q}")
    for rank, h in enumerate(retrieve(q, top_k=3), start=1):
        head = h.text.strip().split("\n")[0][:66]
        print(f"   #{rank} {h.score:.3f}  {h.id}  {head}")

