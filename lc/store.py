from langchain_huggingface import HuggingFaceEmbeddings
from langchain_pinecone import PineconeVectorStore

from raw.config import EMBED_MODEL_NAME, EMBED_DIM, EMBED_MAX_SEQ, TOP_K
from raw.store import ensure_index

_EMBEDDINGS: HuggingFaceEmbeddings | None = None
_STORE: PineconeVectorStore | None = None

def get_embeddings() -> HuggingFaceEmbeddings:
    global _EMBEDDINGS
    if _EMBEDDINGS is None:
        embeddings = HuggingFaceEmbeddings(
            model_name=EMBED_MODEL_NAME,
            encode_kwargs={"normalize_embeddings": True}
        )
        assert embeddings._client.max_seq_length == EMBED_MAX_SEQ, \
            f"model max seq is {embeddings._client.max_seq_length}, config says {EMBED_MAX_SEQ}"
        assert embeddings._client.get_embedding_dimension() == EMBED_DIM, \
            f"model dim is {embeddings._client.get_embedding_dimension()}, config says {EMBED_DIM}"

        _EMBEDDINGS = embeddings

    return _EMBEDDINGS



def get_vectorStore() -> PineconeVectorStore:
    global _STORE
    if _STORE is None:
        _STORE = PineconeVectorStore(
            embedding=get_embeddings(),
              # Passing `index=` (a pinecone Index object) instead of `index_name="aws-notes"`
                # is a deliberate choice. With index_name, langchain builds its OWN Pinecone
                # client and calls client.Index(name) — which skips ensure_index() entirely, and
                # with it the create-if-missing path AND the remote dimension/metric asserts that
                # caught nothing yet only because they've never had reason to fire.
                # This way the framework sits on top of your verified index, not beside it.
            index=ensure_index(),
            text_key="text"
        )
    return _STORE


if __name__ == "__main__":
    import sys
    query = " ".join(sys.argv[1:]) or "What are Regions ?"

    vc = get_vectorStore()
    results = vc.similarity_search_with_score(query, k=TOP_K)

    print(f"\nQ: {query}")
    for rank, (doc, score) in enumerate(results, start=1):
        # doc.id            -> "01_AWS_Global_Infrastructure.md#2" (your stable id, intact)
        # doc.page_content  -> the chunk text (popped OUT of metadata, so it's not in both)
        # doc.metadata      -> source/index/start/end/n_token — everything EXCEPT text.
        # int() on index for the same reason as raw/retrieval.py:31: Pinecone hands back
        # metadata numbers as float64, so it's 2.0, not 2.
        print(f"  #{rank}  {score:.3f}  chunk {int(doc.metadata['index'])}  {doc.id}")
        print(f"        {doc.page_content.strip().splitlines()[0][:80]}")

    if len(results) >= 3:
        gap = results[0][1] - results[2][1]
        print(f"\n  gap #1→#3: {gap:.3f}")



