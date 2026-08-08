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


def wait_for(index, predicate, seconds: int = 60) -> int:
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


def get_pc() -> Pinecone:
    global _PC
    if _PC is None:
        if not PINECONE_API_KEY:
            raise RuntimeError("PINECONE_API_KEY is missing.")
        _PC = Pinecone(api_key=PINECONE_API_KEY)\

    return _PC


def ensure_index(index_name: str = INDEX_NAME):
    """
    Create an index if doesn't exist already.
    """

    pc = get_pc()
    if not pc.has_index(index_name):
        pc.create_index(
            name=index_name,
            metric=INDEX_METRIC,
            dimension=EMBED_DIM,
            vector_type="dense",
            spec=ServerlessSpec(region=INDEX_REGION, cloud=INDEX_CLOUD),
        )

    desc = pc.describe_index(name=index_name)
    assert desc.dimension == EMBED_DIM, \
          f"index '{index_name}' has dim {desc.dimension}, config says {EMBED_DIM}"
    assert desc.metric == INDEX_METRIC, \
        f"index '{index_name}' uses metric {desc.metric}, config says {INDEX_METRIC}"


    return pc.Index(index_name)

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





