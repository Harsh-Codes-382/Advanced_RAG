import time
import numpy as np
from pinecone import Pinecone, ServerlessSpec

from raw.chunker import Chunk
from raw.config import (
    PINECONE_API_KEY,
    INDEX_CLOUD,
    INDEX_METRIC,
    INDEX_NAME,
    INDEX_REGION,
    UPSERT_BATCH_SIZE,
    EMBED_DIM
)

_PC: Pinecone | None = None

def get_pc() -> Pinecone:
    global _PC
    if _PC is None:
        if not PINECONE_API_KEY:
            raise RuntimeError("PINECONE_API_KEY is missing.")
        _PC = Pinecone(api_key=PINECONE_API_KEY)\

    return _PC


def ensure_index():
    """
    Create an index if doesn't exist already.
    """

    pc = get_pc()
    if not pc.has_index(INDEX_NAME):
        pc.create_index(
            name=INDEX_NAME,
            metric=INDEX_METRIC,
            dimension=EMBED_DIM,
            spec=ServerlessSpec(region=INDEX_REGION, cloud=INDEX_CLOUD),
        )

    desc = pc.describe_index(name=INDEX_NAME)
    assert desc.dimension == EMBED_DIM, \
          f"index '{INDEX_NAME}' has dim {desc.dimension}, config says {EMBED_DIM}"
    assert desc.metric == INDEX_METRIC, \
        f"index '{INDEX_NAME}' uses metric {desc.metric}, config says {INDEX_METRIC}"

    # pc.Index (capital I) is the long-stable spelling; the lowercase pc.index alias
    # only exists on pinecone >= 8. langchain-pinecone caps us at 7.x, so use this one.
    return pc.Index(INDEX_NAME)

def to_records(chunks: list[Chunk], vectors: np.ndarray) -> list[dict]:
    """ Zip the chunks & its vectors into dict pinecone wants in that way"""

    assert len(chunks) == vectors.shape[0], \
        f"{len(chunks)} chunks vs {vectors.shape[0]} vectors"

    return [
        {
            "id":f"{c.source}#{c.index}",
            "values": v.tolist(), # so, json can seriallize this for pinecone
            "metadata": {
                "text":c.text,
                "source":c.source,
                "index":c.index,
                "start":c.start,
                "end":c.end,
                "n_token":c.n_token
            }      
        }
        for c,v in zip(chunks, vectors)
    ]

def upsert_chunk(index, chunks: list[Chunk], vectors: np.ndarray, batch_size: int = UPSERT_BATCH_SIZE) -> int:
    """Push everything up in batches. Returns how many vectors were sent."""
    records = to_records(chunks=chunks, vectors=vectors)

    sent = 0
    for i in range(0, len(records), batch_size):
        batch = records[i:i + batch_size]
        index.upsert(vectors=batch)
        sent += len(batch)

    return sent

if __name__ == "__main__":
    from raw.embedder import embed_chunks, embed_query
    from raw.chunker import chunk_notes

    chunks = chunk_notes()
    vectors = embed_chunks(chunks)

    index = ensure_index()

    sent = upsert_chunk(index, chunks=chunks, vectors=vectors)

    print(f"upserted {sent} vectors into {INDEX_NAME} index")

    # Just polling because Pinecone is eventual Consistent
    for _ in range(15):
        stats = index.describe_index_stats()
        if stats.total_vector_count >= sent:
            break
        time.sleep(1)
    print(f"index reports {stats.total_vector_count} vectors, dim {stats.dimension}")

    q = "What is an Availability Zone?"
    res = index.query(
        vector=embed_query(q).tolist(),
        top_k=3,
        include_metadata=True        
    )

    print(f"\nQ: {q}")
    for m in res.matches:
        head = m.metadata["text"].strip().split("\n")[0][:70]
        print(f"   {m.score:.3f}  {m.id}  {head}")







