import re
import sys
from dataclasses import dataclass

from anthropic import Anthropic

from raw.chunker import count_tokens
from raw.retrieval import retrieve, Hit, Retriever
from raw.hybrid import hybrid
from raw.rerank import hybrid_rerank
from raw.config import (
    GEN_MAX_TOKENS,
    GEN_MODEL,
    ANTHROPIC_API_KEY,
    TOP_K,
    CONTEXT_MAX_TOKENS,
    CLAUDE_TOKEN_SAFETY
)


SYSTEM = """ You answer questions using ONLY the numbered context blocks provided.

Rules:
  - Every factual sentence must cite the block it came from, like [2]. Cite several as [1][3].
  - Never cite a block number that does not appear in the context.
  - If the context does not contain the answer, reply with NOT_IN_CONTEXT on the first line,
    then at most one sentence naming what is missing. Do not guess and do not partially answer..
  - Never use knowledge from outside the context, even when you are confident it is correct.
  - Be concise. Answer the question asked, nothing more."""


_CLIENT: Anthropic | None = None

# Matches [1], [12] — used to read back which blocks the model claims to have used.
_CITE_RE = re.compile(r"\[(\d+)\]")

def get_client() -> Anthropic:
    global _CLIENT
    if _CLIENT is None:
        if not ANTHROPIC_API_KEY:
            raise RuntimeError("ANTHROPIC_API_KEY is missing.")

        _CLIENT = Anthropic(api_key=ANTHROPIC_API_KEY)

    return _CLIENT

@dataclass(frozen=True)
class Answer:
    text: str
    hits: list[Hit] # what retrieval returned
    used: list[Hit] # what actually fit in the budget and was sent
    cited: set[int] # block numbers the model referenced
    context_tokens: int 
    usage: int  # in / out tokens from the API response



def build_context(hits: list[Hit], max_tokens: int = CONTEXT_MAX_TOKENS):
    blocks, used, total = [], [], 0

    for n, h in enumerate(hits, start=1):
        block = f"[{n}] (source: {h.source}, chunk {h.index})\n{h.text.strip()}"

        # count_tokens is cl100k (OpenAI); the block is sent to Claude, which runs
        # 1.10-1.32x higher on this corpus. Inflate so the budget errs long rather
        # than short — see CLAUDE_TOKEN_SAFETY in config.py for the measurement.
        cost = int(count_tokens(block) * CLAUDE_TOKEN_SAFETY)

        # `and used` guarantees at least one block always goes through, even if a
        # single chunk somehow exceeds the whole budget.
        if total + cost > max_tokens and used:
            break

        blocks.append(block)
        used.append(h)
        total += cost

    return "\n\n".join(blocks), used, total


def answer(query: str, top_k:int = TOP_K, retriever: Retriever = hybrid) -> Answer:
    hits = retriever(query, top_k)
    context, used, ctx_tokens = build_context(hits=hits)

    if not used:
        # Retrieval came back empty — never call the model with no context
        return Answer("NOT_IN_CONTEXT", hits, used, set(), 0, {})

    user_turn = f"Context:\n\n{context}\n\n---\n\nQuestion: {query}"

    resp = get_client().messages.create(
        model=GEN_MODEL,
        max_tokens=GEN_MAX_TOKENS,
        system=SYSTEM,
        messages=[{"role":"user", "content":user_turn}]
    )

    text = "".join(m.text for m in resp.content if m.type == "text").strip()

    return Answer(
        text=text,
        hits=hits,
        used=used,
        cited={int(n) for n in _CITE_RE.findall(text)},
        context_tokens=ctx_tokens,
        usage={"in": resp.usage.input_tokens, "out": resp.usage.output_tokens},
    )


def report(query: str, a: Answer) -> None:
    """Print the answer plus the three things that tell you whether to trust it."""
    print(f"\n{'=' * 78}\nQ: {query}\n{'=' * 78}")
    print(a.text or "[empty response]")

    abstained = a.text.strip().startswith("NOT_IN_CONTEXT")
    valid = set(range(1, len(a.used) + 1))

    # --- CHECK 1: citations that point at blocks we never sent. A fabricated
    # block number is proof the answer is invented, not retrieved.
    bogus = a.cited - valid
    # --- CHECK 2: a confident-looking answer with zero citations. The text may
    # be correct, but nothing ties it to the corpus — treat it as ungrounded.
    uncited = not abstained and not a.cited

    print(f"\n  context: {len(a.used)}/{len(a.hits)} chunks, {a.context_tokens} tok"
        f"   tokens: in={a.usage.get('in', 0)} out={a.usage.get('out', 0)}")

    if abstained:
        print("  verdict: ABSTAINED (correct iff the notes really lack this)")
    elif bogus:
        print(f"  verdict: ✗ BROKEN — cited nonexistent blocks {sorted(bogus)}")
    elif uncited:
        print("  verdict: ✗ UNGROUNDED — answered with no citations at all")
    else:
        print(f"  verdict: ✓ grounded in {sorted(a.cited)}")

    # Which chunk each citation resolves to — so you can go read it and confirm
    # the model didn't cite a block that says something else entirely.
    shown = sorted(a.cited & valid)
    if shown:
        for n in shown:
            h = a.used[n - 1]
            print(f"      [{n}] {h.id}  score {h.score:.3f}")
    else:
        # Nothing cited — print what was SENT instead. Otherwise an abstention can't be
        # attributed: retrieval fetched the wrong chunks (fix chunking/retrieval) vs
        # fetched the right ones and the fact isn't in the corpus (fix the notes).
        print("      context sent, nothing cited:")
        for n, h in enumerate(a.used, start=1):
            print(f"      [{n}] {h.id}  score {h.score:.4f}")




if __name__ == "__main__":
    from raw.retrieval import retrieve

    RETRIEVERS: dict[str, Retriever] = {
        "dense": retrieve,
        "hybrid": hybrid,
        "rerank": hybrid_rerank
    }

    argv = sys.argv[1:]

    name = "hybrid"
    if argv and argv[0] in RETRIEVERS:
              name, argv = argv[0], argv[1:]

    queries = argv or [
        "What is an Availability Zone?",
        "How do I get a private connection to AWS?",
        "What is a CloudFront edge location?",
        "How do I write an IAM policy that allows S3 read access?", # is currently not in notes so, should come abstained
    ]


    print(f"retriever: {name}")

    for q in queries:
        report(q, answer(query=q, retriever=RETRIEVERS[name]))













