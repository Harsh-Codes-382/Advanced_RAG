from dataclasses import dataclass
from pathlib import Path
import tiktoken
from raw.config import (
    NOTES_DIR,
    TOKENIZER_ENCODER,
    MAX_TOKENS,
    OVERLAP_TOKENS,
    EMBED_MODEL_NAME
)
from transformers import AutoTokenizer

_ENCODER = tiktoken.get_encoding(TOKENIZER_ENCODER)

_EMBED_TOKENIZER = AutoTokenizer.from_pretrained(f"sentence-transformers/{EMBED_MODEL_NAME}")

@dataclass(frozen=True)
class Chunk:
    text: str
    source: str
    index: int
    start: int
    end: int
    n_token: int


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

    chunks: list[Chunk] = []
    i, index = 0, 0

    while i < len(units):
        # Extend window till its in max token budget
        j, total_chunk_token = i, 0
        while j < len(units) and (total_chunk_token + unit_tokens[j] <= max_token or i == j):
            total_chunk_token += unit_tokens[j]
            j += 1

        # Join the text under this chunk
        joined_text = "".join(units[i:j])

        if joined_text.strip():
            start = offsets[i]
            chunks.append(
                Chunk(
                    text=joined_text,
                    source=source,
                    index=index,
                    start=start,
                    end=start+len(joined_text),
                    n_token=total_chunk_token
                )
            )
            index += 1

        # Terminate if we reached the end
        if j >= len(units):
            break

        # Go backward till overlap allows
        k, back = j, 0
        while k > i and back < overlap_token:
            k -= 1
            back += unit_tokens[k]

        if k <= i:
            k = i+1

        i = k

    return chunks


def chunk_notes(notes_dir: Path = NOTES_DIR) -> list[Chunk]:
    chunks: list[Chunk] = []

    for source, text in load_notes(notes_dir).items():
        chunks.extend(chunk_text(text, source))

    return chunks



if __name__ == "__main__":
    chunks = chunk_notes()
    print(f"{len(chunks)} chunks")
    for c in chunks[:3]:
        print(f"\n--- [{c.index}] {c.source} chars {c.start}:{c.end} · {c.n_token} tok ---")
        print(c.text[:200])

