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

# 9.3 — split markdown tables one chunk per ROW, header repeated, instead of
# packing 15 unrelated rows into one 201-token blob. A toggle so the A/B needs
# no code edit, same as EMBED_HEADING_PREFIX below.
# ⚠️ Flipping this CHANGES CHUNK COUNT AND IDS -> requires `--fresh` re-ingest.
#
# MEASURED FALSE 2026-08-12. True gives 3163 chunks (1698 table rows, median 64
# tokens) and REGRESSES hybrid@RRF_K=1 from 0.726 to 0.629 MRR / 0.81 to 0.71
# hit@5: the small rows flood the candidate pool and crowd out the prose that
# answers. It DID fix dense's lexical weakness (0.653 -> 0.800) but sparse
# already scored 1.000 there, so the fused pipeline gained nothing.
# Kept as a toggle because it is also the evidence for the project's headline
# result: with 64-token rows the cross-encoder WINS (0.679 vs 0.629), with
# 200-token blobs it LOSES (0.652 vs 0.726). Reranker value tracks chunk size.
TABLE_ROW_CHUNKS = False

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

# ⚠️ build_context() budgets in cl100k (tiktoken), which is OPENAI's tokenizer —
# but the text is sent to Claude. So the guard was measuring the wrong ruler and
# erring OPTIMISTIC: it would admit more context than it believed.
#
# MEASURED on this corpus against claude-haiku-4-5's count_tokens endpoint
# (24 chunks spread across all 24 notes):
#     claude/cl100k  min 1.098 · med 1.147 · p95 1.236 · max 1.322
# so 1.35 covers the observed worst case with margin. Derived, not guessed —
# same reasoning as MAX_TOKENS = 201.
#
# Inflating a cheap local count is the right trade here: the honest fix would be
# to call count_tokens per block, but that is a network round-trip per query for
# a tripwire that never fires (worst case at TOP_K=5 is ~1100 of 2000).
CLAUDE_TOKEN_SAFETY = 1.35


EMBED_HEADING_PREFIX = True

