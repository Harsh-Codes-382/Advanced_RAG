from app.chunker import chunk_notes, load_notes, count_tokens
from app.config import MAX_TOKENS, OVERLAP_TOKENS

EXPECTED_FILES = 1
EXPECTED_CHARS = 18300

notes = load_notes()
chunks = chunk_notes()
by_source = {s: [c for c in chunks if c.source == s] for s in notes}

# 1 — the corpus actually loaded
assert len(notes) == EXPECTED_FILES, f"loaded {len(notes)} notes, expected {EXPECTED_FILES}: {list(notes)}"
total = sum(len(t) for t in notes.values())
assert total == EXPECTED_CHARS, f"corpus is {total} chars, expected {EXPECTED_CHARS}"
assert chunks, "no chunks produced"

# 2 — the token budget is respected
for c in chunks:
    assert c.n_token <= MAX_TOKENS, f"{c.source}[{c.index}] is {c.n_token} tokens > {MAX_TOKENS}"

# 3 — offsets are exact
for c in chunks:
    assert notes[c.source][c.start:c.end] == c.text, f"offset drift at {c.source}[{c.index}] ({c.start}:{c.end})"

# 4 — nothing at either end is lost
for source, text in notes.items():
    cs = by_source[source]
    assert cs[0].start == 0, f"{source} starts at {cs[0].start}, not 0"
    assert text[cs[-1].end:].strip() == "", f"{source} has unchunked content after {cs[-1].end}"


# 5 — the walk sits in the narrow band between stalling and skipping
for source, cs in by_source.items():
    for prev, nxt in zip(cs, cs[1:]):
        assert nxt.start > prev.start, f"{source}[{nxt.index}] did not advance past [{prev.index}]"
        assert nxt.start < prev.end, f"{source}[{nxt.index}] does not overlap [{prev.index}]"

# 6 — indices are gapless per file
for source, cs in by_source.items():
    assert [c.index for c in cs] == list(range(len(cs))), f"{source} indices not gapless: {[c.index for c in cs]}"

# 7 — no blank chunks
for c in chunks:
    assert c.text.strip(), f"{c.source}[{c.index}] is blank"

ns = sorted(c.n_token for c in chunks)
ov = [count_tokens(p.text[n.start - p.start:]) for cs in by_source.values() for p, n in zip(cs, cs[1:])]
print(f"OK  {len(chunks)} chunks from {len(notes)} file(s), {total} chars")
print(f"    tokens  min {ns[0]}  median {ns[len(ns)//2]}  max {ns[-1]}")
print(f"    overlap min {min(ov)}  max {max(ov)}  (target {OVERLAP_TOKENS})")

