"""
Product summary service
Summarizes the text of every extracted document in groups that fit the chat
model, then merges the group summaries into one product summary.
"""
from typing import Any, Dict, List, Tuple

from langchain_core.messages import SystemMessage, HumanMessage

from app.services.extraction import TextChunker
from app.services.llm_config import get_chat_model

# Characters of documentation sent in one model call. The configured chat model
# (openai/gpt-4o-mini, 128k-token context) holds about 400k characters, so this
# leaves room for the prompt and the reply.
SUMMARY_CALL_CHARS = 100_000
# Characters one upload may summarize in total. This keeps the model cost of a
# very large upload bounded. Any document text beyond it is reported to the
# caller in the summary, never dropped without a word.
SUMMARY_MAX_CHARS = 400_000

SEPARATOR = "\n\n---\n\n"

SYSTEM_PROMPT = """You are an expert product manager analyzing product documentation.
Given the following extracted content from PRDs, Figma exports, or screenshots, produce a comprehensive product summary.

Your summary should include:
1. Product purpose and value proposition (1-2 sentences)
2. Target users/audience
3. 3-5 main features or capabilities
4. Key metrics or success criteria (if mentioned)

Also extract:
- A concise title for the product
- 3-5 relevant tags/keywords
- A confidence score (0.0-1.0) based on how complete the documentation is

Format your response as follows:
TITLE: [Product title]
SUMMARY: [4-6 sentence summary]
TAGS: [comma-separated tags]
CONFIDENCE: [0.0-1.0]"""

PARTIAL_PROMPT = """You are an expert product manager reading one part of a product documentation set.
Record what this part says on these points:
1. Product purpose and value proposition
2. Target users/audience
3. Main features or capabilities
4. Key metrics or success criteria (if mentioned)

Write plain prose of at most 200 words. Keep every product fact that this part holds, including the name of the document it came from. Do not add facts that this part does not hold."""


def _block(piece: Dict[str, str]) -> str:
    return f"[{piece['filename']}]\n{piece['content']}"


def _split_documents(documents: List[Dict[str, Any]]) -> List[Dict[str, str]]:
    """Return the text of each document as pieces no larger than one model call."""
    chunker = TextChunker(chunk_size=SUMMARY_CALL_CHARS, chunk_overlap=0)
    pieces: List[Dict[str, str]] = []
    for doc in documents:
        if "error" in doc:
            continue
        for chunk in chunker.chunk_text(doc.get("content") or ""):
            pieces.append({
                "filename": doc.get("filename", "Unknown"),
                "content": chunk["content"],
            })
    return pieces


def _apply_budget(pieces: List[Dict[str, str]]) -> Tuple[List[Dict[str, str]], List[str], bool]:
    """Keep the leading pieces that fit the total budget and name the rest."""
    kept: List[Dict[str, str]] = []
    used = 0
    cut_at = len(pieces)
    for index, piece in enumerate(pieces):
        size = len(_block(piece)) + len(SEPARATOR)
        if used + size > SUMMARY_MAX_CHARS:
            cut_at = index
            break
        kept.append(piece)
        used += size

    dropped = pieces[cut_at:]
    kept_names = {piece["filename"] for piece in kept}
    omitted_files = [
        name for name in dict.fromkeys(piece["filename"] for piece in pieces)
        if name not in kept_names
    ]
    return kept, omitted_files, bool(dropped)


def _batch_blocks(blocks: List[str], max_chars: int) -> List[List[str]]:
    """Group blocks so that each group fits one model call."""
    batches: List[List[str]] = []
    current: List[str] = []
    size = 0
    for block in blocks:
        if current and size + len(block) + len(SEPARATOR) > max_chars:
            batches.append(current)
            current = []
            size = 0
        current.append(block)
        size += len(block) + len(SEPARATOR)
    if current:
        batches.append(current)
    return batches


async def _invoke(model: Any, system_prompt: str, user_prompt: str) -> str:
    response = await model.ainvoke([
        SystemMessage(content=system_prompt),
        HumanMessage(content=user_prompt),
    ])
    return response.content if isinstance(response.content, str) else str(response.content)


async def summarize_documents(documents: List[Dict[str, Any]]) -> Dict[str, Any]:
    """
    Summarize the text of every extracted document.

    The returned summary carries `truncated` and `omitted_files` so that a
    caller can see when part of the upload did not reach the model.
    """
    pieces = _split_documents(documents)
    kept, omitted_files, truncated = _apply_budget(pieces)
    blocks = [_block(piece) for piece in kept]
    model = get_chat_model()
    batches = _batch_blocks(blocks, SUMMARY_CALL_CHARS)

    if len(batches) <= 1:
        content = SEPARATOR.join(blocks)
        response_text = await _invoke(
            model, SYSTEM_PROMPT, f"Here is the product documentation:\n\n{content}"
        )
    else:
        partials: List[str] = []
        for batch in batches:
            partials.append(await _invoke(
                model,
                PARTIAL_PROMPT,
                "Part of the product documentation:\n\n" + SEPARATOR.join(batch),
            ))

        while (
            len(partials) > 1
            and sum(len(part) + len(SEPARATOR) for part in partials) > SUMMARY_CALL_CHARS
        ):
            groups = _batch_blocks(partials, SUMMARY_CALL_CHARS)
            if len(groups) >= len(partials):
                break
            partials = [
                await _invoke(
                    model,
                    PARTIAL_PROMPT,
                    "Partial summaries of the product documentation:\n\n" + SEPARATOR.join(group),
                )
                for group in groups
            ]

        response_text = await _invoke(
            model,
            SYSTEM_PROMPT,
            "Here are partial summaries of the product documentation, each document named in brackets:"
            f"\n\n{SEPARATOR.join(partials)}",
        )

    summary = parse_summary_response(response_text)
    summary["truncated"] = truncated
    summary["omitted_files"] = omitted_files
    return summary


def parse_summary_response(response_text: str) -> Dict[str, Any]:
    """Parse the LLM response into structured summary"""
    lines = response_text.strip().split('\n')

    title = "Product Summary"
    content = ""
    tags = []
    confidence = 0.8

    current_section = None
    summary_lines = []

    for line in lines:
        line = line.strip()
        if line.startswith("TITLE:"):
            title = line.replace("TITLE:", "").strip()
        elif line.startswith("SUMMARY:"):
            current_section = "summary"
            summary_lines.append(line.replace("SUMMARY:", "").strip())
        elif line.startswith("TAGS:"):
            current_section = "tags"
            tags_str = line.replace("TAGS:", "").strip()
            tags = [t.strip() for t in tags_str.split(",") if t.strip()]
        elif line.startswith("CONFIDENCE:"):
            current_section = "confidence"
            try:
                confidence = float(line.replace("CONFIDENCE:", "").strip())
            except ValueError:
                confidence = 0.8
        elif current_section == "summary" and line:
            summary_lines.append(line)

    content = " ".join(summary_lines)

    # Fallback if parsing failed
    if not content:
        content = response_text

    return {
        "title": title,
        "content": content,
        "tags": tags[:5],  # Limit to 5 tags
        "confidence": min(max(confidence, 0.0), 1.0)  # Clamp between 0 and 1
    }
