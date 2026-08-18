from dataclasses import dataclass
from pathlib import Path
import tiktoken
import re
from raw.config import (
    NOTES_DIR,
    TOKENIZER_ENCODER,
    MAX_TOKENS,
    OVERLAP_TOKENS,
    EMBED_MODEL_NAME,
    EMBED_HEADING_PREFIX,
    TABLE_ROW_CHUNKS
)
from transformers import AutoTokenizer

_ENCODER = tiktoken.get_encoding(TOKENIZER_ENCODER)

_EMBED_TOKENIZER = AutoTokenizer.from_pretrained(f"sentence-transformers/{EMBED_MODEL_NAME}")

# "## 2. Availability Zones" -> group(1)="##", group(2)="2. Availability Zones"
#   \s+   forces a space, so "#hashtag" is NOT a heading
#   .*?   lazy, so the trailing "#*" can strip closing hashes ("## Foo ##")
_HEADING = re.compile(r"^(#{1,6})\s+(.*?)\s*#*\s*$")


# ```bash or ~~~   — needed because a shell "# comment" inside a fence
# looks exactly like an h1 to the regex above.
_FENCE = re.compile(r"^\s*(```|~~~)")

# --- 9.3 table detection ------------------------------------------------------
# Any line that opens with a pipe. Cheap first filter; on its own it also matches
# ASCII diagrams, so a real table is only confirmed by _TABLE_SEP on the NEXT line.
_PIPE_ROW = re.compile(r"^\s*\|")

# The separator under a header: "|---|---|", "| :--- | ---: |", "|:-:|:-:|".
# Must contain at least one dash and end on a pipe, which is what separates it
# from a data row (a data row's cells contain letters, so the class rejects it).
_TABLE_SEP = re.compile(r"^\s*\|[\s:|-]*-[\s:|-]*\|\s*$")


@dataclass(frozen=True)
class Chunk:
    text: str
    source: str
    index: int
    start: int
    end: int
    n_token: int
    heading: str = ""


def _fence_mask(units: list[str]) -> list[bool]:
    """True for every line inside a ``` / ~~~ fence, INCLUDING the delimiters.

    Needed twice over: inside a fence a bash `# comment` reads as an h1, and a
    row of an ASCII diagram reads as a table row. One mask serves both.
    """
    mask: list[bool] = []
    in_fence = False

    for unit in units:
        if _FENCE.match(unit):
            mask.append(True)               # the delimiter belongs to the fence
            in_fence = not in_fence
        else:
            mask.append(in_fence)

    return mask


def _heading_trails(units: list[str], fenced: list[bool]) -> list[str]:
    """For every line, the heading trail in force AT that line.

    Returns a list the same length as `units`, e.g.
        "Billing, Pricing & Support > 10. Service Level Agreements"

    State is a level -> text dict, not a stack: a new "## X" replaces the old h2
    AND clears every deeper level (h3, h4...) in one step. A stack would need a
    pop-loop and gets the "h1 then h3 then h2" case wrong.
    """
    trails: list[str] = []
    levels: dict[int, str] = {}

    for unit, is_fenced in zip(units, fenced):
        if not is_fenced:
            m = _HEADING.match(unit)
            if m:
                level = len(m.group(1))                              # "###" -> 3
                levels = {k: v for k, v in levels.items() if k < level}   # drop deeper
                levels[level] = m.group(2).strip()

        # appended AFTER the update on purpose: a chunk that STARTS on "## X"
        # should be labelled X, not the previous section.
        trails.append(" > ".join(levels[k] for k in sorted(levels)))

    return trails


def _table_blocks(units: list[str], fenced: list[bool]) -> list[tuple[int, int]]:
    """Half-open (start, end) line ranges for every markdown table.

    A table is a pipe-line whose NEXT line is a separator row; it then runs until
    the first line that is not a pipe-line. `start` is the header, `start + 1` is
    always the separator, and `start + 2 : end` are the data rows.

    A header+separator with no data rows underneath is NOT returned — there is
    nothing to split, so it falls through to the normal prose packer instead of
    silently vanishing.
    """
    blocks: list[tuple[int, int]] = []
    i, n = 0, len(units)

    while i < n - 1:
        is_table_head = (
            not fenced[i] and _PIPE_ROW.match(units[i])
            and not fenced[i + 1] and _TABLE_SEP.match(units[i + 1])
        )

        if is_table_head:
            j = i + 2
            while j < n and not fenced[j] and _PIPE_ROW.match(units[j]):
                j += 1

            if j > i + 2:                   # at least one data row
                blocks.append((i, j))
                i = j
                continue

        i += 1

    return blocks


def _segments(units: list[str], blocks: list[tuple[int, int]]) -> list[tuple[str, int, int]]:
    """The line stream cut into alternating ("prose"|"table", start, end) runs.

    Splitting first, then packing each run separately, is what keeps the prose
    packer below byte-identical to the pre-9.3 version — it just gets handed
    shorter ranges. It also means overlap never straddles a table boundary,
    which is correct: half a table is not useful context for the prose above it.
    """
    segments: list[tuple[str, int, int]] = []
    pos = 0

    for start, end in blocks:
        if start > pos:
            segments.append(("prose", pos, start))
        segments.append(("table", start, end))
        pos = end

    if pos < len(units):
        segments.append(("prose", pos, len(units)))

    return segments


def count_tokens(text: str) -> int:
    return len(_ENCODER.encode(text))


def count_embed_tokens(text: str) -> int:
    """MiniLM wordpiece — the tokenizer that actually truncates at index time.
    add_special_tokens=False: body only; CLS/SEP are budgeted inside MAX_TOKENS."""
    return len(_EMBED_TOKENIZER.encode(text, add_special_tokens=False))



def load_notes(nodes_dir: Path = NOTES_DIR) -> dict[str, str]:
    notes = {}
    for path in sorted(nodes_dir.glob('*.md')):
        notes[path.name] = path.read_text(encoding="utf-8")
    return notes


def _pack_prose(
    units: list[str],
    unit_tokens: list[int],
    offsets: list[int],
    trails: list[str],
    source: str,
    lo: int,
    hi: int,
    max_token: int,
    overlap_token: int,
    chunks: list[Chunk],
    index: int,
) -> int:
    """The original greedy line packer, now bounded to units[lo:hi].

    Unchanged in behaviour — every `len(units)` became `hi` and every `0` became
    `lo`. Returns the next free chunk index so the caller can keep numbering
    continuous across prose and table runs.
    """
    i = lo
    prev_stripped = chunks[-1].text.strip() if chunks else None

    while i < hi:
        # Extend window till its in max token budget
        j, total_chunk_token = i, 0
        while j < hi and (total_chunk_token + unit_tokens[j] <= max_token or i == j):
            total_chunk_token += unit_tokens[j]
            j += 1

        # Join the text under this chunk
        joined_text = "".join(units[i:j])
        stripped = joined_text.strip()

        # The overlap backup can land so that the next window covers the SAME
        # content lines as the one just emitted, differing only in leading
        # whitespace — measured at 39 pairs (1.8%) on this corpus. It happens
        # when the tokens after units[i] total less than overlap_token, so the
        # backup loop walks all the way down to `k <= i` and gets forced to i+1.
        #
        # Worse than wasteful: two ids holding identical text each earn their own
        # RRF vote, so a duplicate crowds a genuinely different chunk out of the
        # top-5. Skipping the emit also keeps `index` dense.
        if stripped and stripped != prev_stripped:
            start = offsets[i]
            chunks.append(
                Chunk(
                    text=joined_text,
                    source=source,
                    index=index,
                    start=start,
                    end=start+len(joined_text),
                    n_token=total_chunk_token,
                    heading=trails[i]
                )
            )
            index += 1
            prev_stripped = stripped

        # Terminate if we reached the end
        if j >= hi:
            break

        # Go backward till overlap allows
        k, back = j, 0
        while k > i and back < overlap_token:
            k -= 1
            back += unit_tokens[k]

        if k <= i:
            k = i+1

        i = k

    return index


def _pack_table(
    units: list[str],
    offsets: list[int],
    trails: list[str],
    source: str,
    lo: int,
    hi: int,
    chunks: list[Chunk],
    index: int,
) -> int:
    """One chunk per DATA ROW, with the header row repeated on top.

    This is the whole point of 9.3. A cheat-sheet table packed 15 rows to a chunk
    produces one averaged vector covering 15 unrelated services, which sits close
    to no query at all — measured as semantic MRR stuck at ~0.47 while lexical
    scored a perfect 1.000. One row per chunk makes each row its own retrievable
    fact, and repeating the header is what keeps it readable: "Read Replicas |
    Performance / read scaling | ..." means nothing without "| Feature | Purpose |".

    ⚠️ The SEPARATOR row is deliberately dropped. It is pure noise to the
    embedder — "|---|---:|:--|" can cost 15+ wordpiece tokens on a wide table,
    which is real dilution on a 40-token chunk. The result is two pipe-lines
    rather than a renderable table; the generator reads that fine.

    ⚠️ `text` is SYNTHESISED here, so unlike every prose chunk it is no longer a
    verbatim slice of the source file. start/end therefore point at the DATA ROW
    only. Nothing reads them back as a slice today (they are metadata-only, see
    store.to_records / sparse.to_sparse_records) — but do not start.
    """
    header = units[lo].rstrip("\n")

    for r in range(lo + 2, hi):             # lo = header, lo + 1 = separator
        row = units[r]
        if not row.strip():
            continue

        text = f"{header}\n{row.rstrip()}\n"

        chunks.append(
            Chunk(
                text=text,
                source=source,
                index=index,
                start=offsets[r],
                end=offsets[r] + len(row),
                n_token=count_embed_tokens(text),
                heading=trails[r]
            )
        )
        index += 1

    return index


def chunk_text(
  text: str,
  source: str,
  max_token: str = MAX_TOKENS,
  overlap_token: str = OVERLAP_TOKENS
):
    units = text.splitlines(keepends=True)

    offsets = []
    pos = 0

    for unit in units:
        offsets.append(pos)
        pos += len(unit)

    unit_tokens = []
    for unit in units:
        unit_tokens.append(count_embed_tokens(unit))

    fenced = _fence_mask(units=units)
    trails = _heading_trails(units=units, fenced=fenced)

    blocks = _table_blocks(units=units, fenced=fenced) if TABLE_ROW_CHUNKS else []

    chunks: list[Chunk] = []
    index = 0

    for kind, lo, hi in _segments(units=units, blocks=blocks):
        if kind == "table":
            index = _pack_table(
                units=units, offsets=offsets, trails=trails, source=source,
                lo=lo, hi=hi, chunks=chunks, index=index,
            )
        else:
            index = _pack_prose(
                units=units, unit_tokens=unit_tokens, offsets=offsets, trails=trails,
                source=source, lo=lo, hi=hi, max_token=max_token,
                overlap_token=overlap_token, chunks=chunks, index=index,
            )

    return chunks


def chunk_notes(notes_dir: Path = NOTES_DIR) -> list[Chunk]:
    chunks: list[Chunk] = []

    for source, text in load_notes(notes_dir).items():
        chunks.extend(chunk_text(text, source))

    return chunks

def embeddable_text(chunk: Chunk) -> str:
    """The text handed to the EMBEDDER — deliberately NOT the same as chunk.text.

    chunk.text stays raw because eval matches gold phrases as substrings of
    the STORED text. Baking the heading into chunk.text would let a gold phrase
    that resembles a heading match across a whole section and inflate the metric
    instead of improving retrieval.
    """
    if not EMBED_HEADING_PREFIX or not chunk.heading:
        return chunk.text
    return f"{chunk.heading}\n\n{chunk.text}"



if __name__ == "__main__":
    chunks = chunk_notes()
    print(f"{len(chunks)} chunks   (TABLE_ROW_CHUNKS={TABLE_ROW_CHUNKS})")

    no_trail = sum(1 for c in chunks if not c.heading)
    print(f"{no_trail} ({no_trail/len(chunks):.1%}) with no heading trail")

    widths = [count_embed_tokens(embeddable_text(c)) for c in chunks]
    print(f"with prefix: max {max(widths)} wordpiece · {sum(w > 254 for w in widths)} over 254")

    # A row chunk is exactly two pipe-lines; anything else came from the prose
    # packer. Splitting the report is how you see 9.3 actually happened.
    def is_row(c: Chunk) -> bool:
        # Only meaningful when the splitter is ON — with it off, a 2-line chunk
        # opening on "|" is just where the prose packer happened to land.
        return (TABLE_ROW_CHUNKS
                and c.text.count("\n") == 2 and c.text.lstrip().startswith("|"))

    rows = [c for c in chunks if is_row(c)]
    prose = [c for c in chunks if not is_row(c)]
    for label, group in (("table-row", rows), ("prose", prose)):
        if group:
            w = sorted(count_embed_tokens(embeddable_text(c)) for c in group)
            print(f"{label:>10}: {len(group):>5} chunks · "
                  f"median {w[len(w)//2]:>3} · p95 {w[int(len(w)*0.95)]:>3} · max {w[-1]:>3} wordpiece")

    for c in chunks[:3]:
        print(f"\n--- [{c.index}] {c.source} chars {c.start}:{c.end} · {c.n_token} tok ---")
        print(f"heading: {c.heading or '(NONE)'}")
        print(c.text[:200])
