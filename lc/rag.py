import sys
from langchain_anthropic import ChatAnthropic
from langchain_core.documents import Document
from langchain_core.messages import AIMessage
from langchain_core.prompts import ChatPromptTemplate
from langchain_core.runnables import RunnableBranch, RunnableLambda, RunnablePassthrough

from lc.store import get_vectorStore
from raw.config import GEN_MAX_TOKENS, GEN_MODEL, TOP_K
from raw.retrieval import Hit, best_window

from raw.generate import SYSTEM, _CITE_RE, build_context, report, Answer

LLM = ChatAnthropic(model_name=GEN_MODEL, max_tokens=GEN_MAX_TOKENS)

PROMPT = ChatPromptTemplate([
    ("system", SYSTEM),
    ("human", "Context:\n\n{context}\n\n---\n\nQuestion: {query}")
])

def to_hits(results: list[tuple[Document, float]]) -> list[Hit]:
    """LangChain's (Document, score) pairs -> your own Hit type.

    This adapter is what lets everything downstream be shared with raw/. Document is
    LangChain's transport type; Hit is your domain type. Converting at the boundary,
    immediately, means the framework's types never leak past this function.
    """
    return [
        Hit(
            score=score,
            index=int(doc.metadata["index"]),   # Pinecone returns metadata numbers as float64
            id=doc.id,
            source=doc.metadata["source"],
            text=doc.page_content,              # text_key popped it out of metadata for us
        )
        for doc, score in results
    ]

def retrieve_hits(state: dict) -> list[Hit]:
    results = get_vectorStore().similarity_search_with_score(
        state["query"], k=state.get("top_k", TOP_K)
    )
    return to_hits(results=results)

def add_context(state: dict) -> dict:
    """STAGE 2 — your unmodified build_context, adapted to dict-in/dict-out.

    `{**state, ...}` is the accumulate idiom: copy everything already in flight, add the
    new keys. Returning a bare dict here instead would silently DROP "query", and the
    prompt two stages later would fail on a missing variable.
    """
    context, used, ctx_tokens = build_context(state["hits"])
    return {**state, "context": context, "used": used, "context_tokens": ctx_tokens}

def to_answer(state: dict) -> Answer:
    """STAGE 4 — AIMessage -> your Answer dataclass."""
    message: AIMessage = state["message"]

    # .text is the v1 accessor; it returns TextAccessor, a str SUBCLASS, so .strip() and
    # the regex below work on it exactly like a str.
    text = message.text.strip()

    # ⚠️  This is why the chain does NOT end in StrOutputParser(). The parser gives you the
    # text and throws away the entire envelope — usage_metadata, stop_reason, and (if you
    # ever add the API-native citations feature) the citation blocks too. hello.py could
    # afford it; a pipeline whose verdict line prints token counts cannot.
    usage = message.usage_metadata or {}

    return Answer(
        text=text,
        hits=state["hits"],
        used=state["used"],
        cited={int(n) for n in _CITE_RE.findall(text)},
        context_tokens=state["context_tokens"],
        usage={"in": usage.get("input_tokens", 0), "out": usage.get("output_tokens", 0)},
    )

def empty_answer(state: dict) -> Answer:
    """The short-circuit. Retrieval came back empty -> abstain WITHOUT calling the model.
    Skipping this is the classic fake-RAG bug: with no context the model answers from its
    own AWS knowledge, fluently and correctly, and your pipeline looks like it works."""
    return Answer("NOT_IN_CONTEXT", state["hits"], state["used"], set(), 0, {})


CHAIN = (
    # assign(hits=fn) == RunnableLambda(lambda s: {**s, "hits": fn(s)}).
    # Worth knowing both spellings: assign is the idiomatic one, but it ONLY adds keys —
    # the moment a stage needs to replace or drop something, you're back to a plain lambda.
    RunnablePassthrough.assign(hits=retrieve_hits)
    | RunnableLambda(add_context)
    | RunnableBranch(
        # RunnableBranch is LCEL's if/elif/else: (predicate, runnable) pairs, then a
        # default as the final bare argument. The predicate sees the same state dict.
        # A plain `if` inside one lambda would work identically and read more simply —
        # the reason to use Branch is that both arms stay first-class Runnables, so a
        # tracer (LangSmith) shows you WHICH arm ran instead of one opaque function.
        (lambda s: not s["used"], RunnableLambda(empty_answer)),

        # PROMPT | LLM is a sub-chain: it receives the whole state dict, pulls just
        # {context} and {query} out of it (extra keys are ignored, not an error), and its
        # AIMessage lands under the new "message" key.
        RunnablePassthrough.assign(message=PROMPT | LLM) | RunnableLambda(to_answer),
    )
)

def explain(query: str, a: Answer) -> None:
    report(query, a)

    valid = set(range(1, len(a.used) + 1))
    # Cited blocks if there are any; otherwise everything that was SENT — same reasoning
    # as report()'s else-branch, since an abstention is the case you most need to read.
    shown = sorted(a.cited & valid) or sorted(valid)

    for n in shown:
        h = a.used[n - 1]
        print(f"\n      [{n}] {h.id}  score {h.score:.3f}")
        for is_match, line in best_window(query, h.text):
            print(f"        {'▸' if is_match else ' '} {line.strip()[:84]}")


if __name__ == "__main__":
    queries = sys.argv[1:] or [
        "What is an Availability Zone?",
        "How do I get a private connection to AWS?",
        "What is a CloudFront edge location?",
        # Still the only informative one. IAM is nowhere in the note; the model knows it
        # cold. Anything but NOT_IN_CONTEXT means grounding is broken and the other
        # three passing tells you nothing.
        "How do I write an IAM policy that allows S3 read access?",
    ]

    for q in queries:
        explain(q, CHAIN.invoke({"query": q}))





