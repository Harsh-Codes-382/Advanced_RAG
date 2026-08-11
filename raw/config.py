from pathlib import Path
import os
from dotenv import load_dotenv

load_dotenv()

# Secrets
PINECONE_API_KEY=os.getenv("PINECONE_API_KEY")
ANTHROPIC_API_KEY=os.getenv("ANTHROPIC_API_KEY")

# Corpus — now lives at the project root, shared with the LangChain rebuild in lc/
NOTES_DIR = (Path(__file__).parent.parent / "notes")

# chunking
TOKENIZER_ENCODER = "cl100k_base"
MAX_TOKENS = 201
OVERLAP_TOKENS = 40

# Embedding
EMBED_MODEL_NAME='all-MiniLM-L6-v2'
EMBED_DIM = 384
EMBED_MAX_SEQ = 256

# pinecone index
INDEX_NAME = "aws-notes"
INDEX_METRIC = "cosine"
INDEX_CLOUD = "aws"
INDEX_REGION = "us-east-1"
UPSERT_BATCH_SIZE = 100

# Pinecone Sparse (lexical) Indexe
SPARSE_INDEX_NAME = "aws-notes-sparse"
SPARSE_INDEX_METRIC = "dotproduct"                  # sparse REQUIRES dotproduct
SPARSE_EMBED_MODEL = "pinecone-sparse-english-v0"
SPARSE_EMBED_BATCH = 96                             # max inputs per embed call
SPARSE_TOKENS_PER_MIN = 200_000    # Pinecone caps this model at 250k/min; margin
                                     # absorbs cl100k-vs-Pinecone tokenizer drift
SPARSE_MAX_RETRIES = 5


RRF_K = 1      # rank constant: higher = agreement matters more than any single #1
FETCH_K = 50    # candidates pulled from EACH retriever before fusing


# retrieval
TOP_K = 5


# Reranking — cross-encoder (step 8.4)
RERANK_MODEL = "BAAI/bge-reranker-base"   # ~0.3B params, XLM-RoBERTa-base encoder.
                                        # fp16 ≈ 0.6GB — still comfortable on the 4GB card
                                        # with MiniLM (80MB) resident in the same process.

RERANK_MAX_LENGTH = 512   # tokens for the PAIR (query + chunk together), not each.
                        # Anything past this is dropped SILENTLY — no warning, no error.
RERANK_BATCH = 16         # pairs per forward pass
RERANK_CANDIDATES = 25    # how deep into the fused pool the reranker gets to look


# LLM Model
GEN_MODEL = "claude-haiku-4-5"
GEN_MAX_TOKENS = 1024
CONTEXT_MAX_TOKENS= 2000


EMBED_HEADING_PREFIX = True

