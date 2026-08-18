import numpy as np
from sentence_transformers import SentenceTransformer

from raw.chunker import Chunk, embeddable_text
from raw.config import EMBED_DIM, EMBED_MAX_SEQ, EMBED_MODEL_NAME

# Holds the loaded model for the lifetime of the process.
# Starts as None; get_model() fills it on first use, then reuses it forever.
_MODEL : SentenceTransformer | None = None

def get_model() -> SentenceTransformer:
    global _MODEL
    if _MODEL is None:                                  # only true on the very first call
        # The expensive line: reads 103 weight tensors from disk into RAM, then onto the GPU (~1.5s).
        model = SentenceTransformer(EMBED_MODEL_NAME)

        # Check config's claims against the real model, so a mismatch fails HERE with a
        # clear message instead of deep inside the Pinecone client at step 4.
        assert model.max_seq_length == EMBED_MAX_SEQ, \
            f"model max seq length is {model.max_seq_length} config have {EMBED_MAX_SEQ}"
        assert model.get_embedding_dimension() == EMBED_DIM, \
            f"model embedding dim is {model.get_embedding_dimension()} config have {EMBED_DIM}"

        # Publish only after the asserts pass — a failed check must not leave a
        # half-validated model cached for the next caller to pick up.
        _MODEL = model
    return _MODEL

def embed_text(texts: list[str], batch_size:int = 32, progress: bool = False) -> np.ndarray:
    """Turn a list of strings into a grid of numbers: (how many texts, 384)."""
    return get_model().encode(
        texts,
        batch_size=batch_size,          # 32 texts per GPU pass, not one at a time
        normalize_embeddings=True,      # scale every vector to length 1 -> dot product IS cosine
        convert_to_numpy=True,          # return numpy, not a torch tensor sitting on the GPU
        show_progress_bar=progress         
    )

def embed_chunks(chunks: list[Chunk]) -> np.ndarray:
    """Chunk objects -> just their text -> vectors. Output shape: (33, 384)."""
    return embed_text([embeddable_text(c) for c in chunks], progress=True)

def embed_query(query: str) -> np.ndarray:
    """One question -> one vector of 384 numbers. Output shape: (384,).

    Routed through embed_text on purpose: questions and documents can never be
    embedded by different models, because there is only one path to the model.
    Wrong-model-on-one-side produces no error at all, just silently useless scores.
    """
    return embed_text([query])[0]       # encode returns (1, 384); [0] unwraps it to (384,)


if __name__ == "__main__":              # runs ONLY via `python -m raw.embedder`,
    from raw.chunker import chunk_notes  # skipped when another module imports this file

    chunks = chunk_notes()              # list of 33 Chunk objects
    vectors = embed_chunks(chunks)      # numpy grid, 33 rows x 384 columns

    # --- health checks: are the vectors even shaped right? ---

    # One vector per chunk (33 rows), each the width Pinecone will expect (384 columns).
    assert vectors.shape == (len(chunks), EMBED_DIM), f"got {vectors.shape}"

    # A vector's "norm" is its length: sqrt(x1^2 + x2^2 + ... + x384^2).
    # axis=1 means collapse across the 384 columns -> one length per row -> 33 numbers.
    # All 1.000000 proves normalize_embeddings worked, which is what makes the scores
    # below real cosine similarity instead of raw dot products.
    norms = np.linalg.norm(vectors, axis=1)
    print(f"shape {vectors.shape}  dtype {vectors.dtype}  norms {norms.min():.6f}-{norms.max():.6f}")

    # --- the actual search: score, sort, show top 3 ---

    for q in [
        "What is an Availability Zone?",
        "How do I get a private connection to AWS?",
        "What is a CloudFront edge location?",
    ]:
        # @ = matrix multiply. For EACH of the 33 rows it does two things:
        #   1. multiply position-by-position with the query's 384 numbers -> 384 products
        #   2. ADD those 384 products together                            -> 1 number
        # Step 2 is what turns 384 into 1 (nothing is divided). Same sign in a position
        # = positive product = agreement, pushes the score up; opposite signs = negative.
        # (33, 384) @ (384,) -> (33,)   one score per chunk. ~1 = similar, ~0 = unrelated.
        scores = vectors @ embed_query(q)

        print(f"\nQ: {q}")              # \n at the start = blank line before each question

        # argsort returns POSITIONS, not scores — we need to know *which chunk* won so we
        # can look up its text below. Negating flips biggest-first (numpy's argsort has no
        # reverse option). [:3] keeps the top three, e.g. [2, 0, 29] = chunk 2 best.
        for rank in np.argsort(-scores)[:3]:
            # Build a one-line preview:
            #   .strip()          drop leading/trailing blank lines
            #   .split("\n")[0]   keep only the first line (a whole chunk floods the terminal)
            #   [:70]             cap at 70 chars so each result fits one terminal row
            # WARNING: this shows the chunk's FIRST line, which is often the tail of the
            # PREVIOUS section — not the part that actually matched. Don't judge a hit by it.
            head = chunks[rank].text.strip().split("\n")[0][:70]

            # :.3f = 3 decimal places (0.715, not 0.7154321670532227)
            # .index is the chunk's own id; identical to `rank` today, but they diverge as
            # soon as a second note file is added and numbering restarts at 0.
            print(f"   {scores[rank]:.3f}  [{chunks[rank].index}] {head}")
