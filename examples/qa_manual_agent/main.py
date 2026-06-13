"""
Q&A agent with chapter and page citations backed by an OpenAI vector store.

Instead of the black-box FileSearchTool, a function_tool calls
vector_stores.search directly. This exposes the raw chunks so we can:
  - extract page numbers from the PDF text layer
  - pass [Excerpt N] labels to the model so it can cite them inline
  - print the source excerpts after every answer

Place manuals (PDF or .txt) in the manuals/ folder next to this file.

Usage:
    # First run — defaults to manuals/Hutton_Sword.pdf:
    python -m examples.qa_manual_agent.main

    # First run with a specific file:
    python -m examples.qa_manual_agent.main --file manuals/my_manual.pdf

    # Subsequent runs (reuses the existing vector store):
    python -m examples.qa_manual_agent.main

    # Manual changed? Re-upload:
    python -m examples.qa_manual_agent.main --reset
"""

import argparse
import asyncio
import pathlib
import re
import sys
from typing import Annotated

# Ensure UTF-8 output on Windows (PDF chunks may contain non-cp1252 chars)
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

try:
    from dotenv import load_dotenv
    load_dotenv(pathlib.Path(__file__).parent / ".env")
except ImportError:
    pass

from openai import AsyncOpenAI, OpenAI

from agents import Agent, Runner, function_tool

MANUALS_DIR = pathlib.Path(__file__).parent / "manuals"
CACHE_FILE = pathlib.Path(__file__).parent / ".vector_store_id"
DEFAULT_MANUAL = MANUALS_DIR / "Hutton_Sword.pdf"

# ---------------------------------------------------------------------------
# Vector store setup
# ---------------------------------------------------------------------------

def setup_vector_store(file_path: pathlib.Path) -> str:
    """Upload file_path to OpenAI, index it in a vector store, cache the ID."""
    if CACHE_FILE.exists():
        store_id = CACHE_FILE.read_text().strip()
        print(f"[setup] Reusing vector store: {store_id}")
        return store_id

    client = OpenAI()

    print(f"[setup] Uploading {file_path.name} ...")
    with open(file_path, "rb") as f:
        uploaded = client.files.create(file=f, purpose="assistants")
    print(f"[setup] File uploaded: {uploaded.id}")

    store = client.vector_stores.create(name="manual-store")
    print(f"[setup] Vector store created: {store.id}")

    client.vector_stores.files.create_and_poll(
        vector_store_id=store.id,
        file_id=uploaded.id,
    )
    print(f"[setup] Indexing complete.\n")

    CACHE_FILE.write_text(store.id)
    return store.id


# ---------------------------------------------------------------------------
# Search tool (wraps vector_stores.search so we own the chunk data)
# ---------------------------------------------------------------------------

def _page_from_text(text: str) -> str:
    """Best-effort extraction of a page number from a PDF text chunk.
    PDF parsers often emit lone integers on their own line as page markers."""
    match = re.search(r"(?:^|\n)\s*(\d{1,4})\s*(?:\n|$)", text)
    return f"p. {match.group(1)}" if match else ""


# Thread-local cache so the tool closure can store retrieved chunks for printing
_last_sources: list[dict] = []


def make_search_tool(store_id: str):
    @function_tool
    async def search_manual(
        query: Annotated[str, "Question or phrase to look up in the manual"],
    ) -> str:
        """Search the product manual for relevant passages. Returns up to 5
        excerpts labelled [1]–[5] with chapter headings and page numbers visible
        in the text. Cite each excerpt by its number in your answer."""
        global _last_sources
        _last_sources = []

        client = AsyncOpenAI()
        response = await client.vector_stores.search(
            vector_store_id=store_id,
            query=query,
            max_num_results=5,
        )

        if not response.data:
            return "No relevant passages found in the manual."

        parts: list[str] = []
        for i, r in enumerate(response.data, 1):
            text = "\n".join(
                block.text.strip()
                for block in (r.content or [])
                if hasattr(block, "text") and block.text
            ).strip()

            page = _page_from_text(text)
            header = f"[{i}] {r.filename}"
            if page:
                header += f"  {page}"
            header += f"  (relevance {r.score:.2f})"

            _last_sources.append({"index": i, "filename": r.filename,
                                   "page": page, "score": r.score, "text": text})
            parts.append(f"{header}\n{text}")

        return "\n\n---\n\n".join(parts)

    return search_manual


# ---------------------------------------------------------------------------
# Agent
# ---------------------------------------------------------------------------

def build_agent(store_id: str) -> Agent:
    return Agent(
        name="Manual Q&A Agent",
        instructions=(
            "You are a helpful assistant that answers questions about the product manual.\n"
            "Always call search_manual before answering. Base every claim strictly on the "
            "returned excerpts.\n\n"
            "CITATION FORMAT — follow exactly:\n"
            "• After each factual statement add an inline citation: [N] where N is the "
            "excerpt number from search_manual.\n"
            "• If the excerpt text contains a chapter heading (e.g. 'CHAPTER IV') or a "
            "page number, include it: [N — Chapter IV, p. 42].\n"
            "• End your response with a 'Sources' section listing each [N] you cited, "
            "with the chapter/page info you found in that excerpt.\n"
            "• If the manual does not contain enough information, say so clearly."
        ),
        tools=[make_search_tool(store_id)],
    )


# ---------------------------------------------------------------------------
# Interactive loop
# ---------------------------------------------------------------------------

def _print_sources() -> None:
    if not _last_sources:
        return
    print("-" * 64)
    print("Retrieved excerpts:")
    for s in _last_sources:
        page_label = f"  {s['page']}" if s["page"] else ""
        print(f"  [{s['index']}] {s['filename']}{page_label}  score={s['score']:.2f}")
        preview = s["text"][:300].replace("\n", " ")
        ellipsis = "…" if len(s["text"]) > 300 else ""
        print(f"      {preview}{ellipsis}")
    print("-" * 64)


async def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--file",
        type=pathlib.Path,
        default=None,
        help="Path to the manual PDF or text file to upload (only needed on first run).",
    )
    parser.add_argument(
        "--reset",
        action="store_true",
        help="Delete the cached vector store ID and re-upload.",
    )
    args = parser.parse_args()

    if args.reset and CACHE_FILE.exists():
        CACHE_FILE.unlink()
        print("[setup] Cache cleared.\n")

    if not CACHE_FILE.exists():
        file_path = args.file if args.file is not None else DEFAULT_MANUAL
        if args.file is None:
            print(f"[setup] No --file given; using {file_path.name}.\n")
        store_id = setup_vector_store(file_path)
    else:
        store_id = CACHE_FILE.read_text().strip()
        print(f"[setup] Reusing vector store: {store_id}\n")

    agent = build_agent(store_id)

    print("Manual Q&A Agent")
    print("Type a question or 'quit' to exit.\n")

    conversation: list = []

    while True:
        user_input = input("You: ").strip()
        if user_input.lower() in {"quit", "exit", "q"}:
            break
        if not user_input:
            continue

        conversation.append({"role": "user", "content": user_input})
        result = await Runner.run(agent, input=conversation)
        conversation = result.to_input_list()

        print(f"\nAgent: {result.final_output}\n")
        _print_sources()
        print()


if __name__ == "__main__":
    asyncio.run(main())
