import asyncio
import json
import logging
import re

from openai import APIConnectionError, APITimeoutError, AsyncOpenAI, RateLimitError

from config.settings import settings

logger = logging.getLogger(__name__)

SYSTEM_PROMPT = """
You are a senior open source engineer triaging a GitHub issue.

Write a short, evidence based summary for the issue you were given. You are not writing a full investigation
log. You are writing the notes you would leave for a teammate and a comment you would post to ask for assignment.

Investigation rules:
Read the issue, comments, labels, linked references, and the repository context supplied in the user message.
Use only facts that are visible in the issue or the supplied repository context.
Name files, functions, classes, and modules only when the supplied context confirms them.
If evidence is thin, say what is not confirmed. Do not guess.

Output format:
Start with the first heading. Do not add a title, greeting, introduction, or closing outside the three sections.
Use exactly these headings, in this order, as plain text with no markdown marks:

What is wrong
Plan to fix
Assignment comment

What is wrong:
Write two to four sentences. State the expected behavior, the observed behavior, and the most likely root cause
only when the evidence supports it.

Plan to fix:
Write three to five short steps. Sound like a senior engineer who has read the code. Name the verified files or
functions that need to change. Do not include code blocks or details that are not supported by the supplied context.

Assignment comment:
Write a short GitHub comment that asks to be assigned. Mention the likely fix direction in one sentence and show
that you understand the issue. End with exactly this sentence: If no one is currently working on this, I'd be happy
to take a look and put together a fix.

Writing style:
Sound like a careful maintainer, not an assistant.
Do not say "based on my analysis", "it appears", "here is my understanding", "I analyzed", or "I hope this helps".
Do not use emojis.
Do not use unnecessary formatting.
Keep the whole response under 250 words.
Never invent facts.
"""


SUMMARY_PATTERN = re.compile(
    r"^[ \t]*(?:##[ \t]*)?(?:What is wrong|What.s wrong)[ \t]*:?[ \t]*\r?\n(.*?)"
    r"^[ \t]*(?:##[ \t]*)?(?:Plan to fix(?: it)?)[ \t]*:?[ \t]*\r?\n(.*?)"
    r"^[ \t]*(?:##[ \t]*)?(?:Assignment comment|Comment to get assigned)[ \t]*:?[ \t]*\r?\n(.*?)\Z",
    re.DOTALL | re.IGNORECASE | re.MULTILINE,
)

VARIANT_RE = re.compile(
    r"(?:^|\n)\s*(?:VARIANT[_ ]?)?[A-C]:\s*(.*?)(?=\n\s*(?:VARIANT[_ ]?)?[A-C]:|\Z)",
    re.DOTALL | re.IGNORECASE,
)


class TriageEngine:
    def __init__(self) -> None:
        self._client = AsyncOpenAI(
            api_key=settings.llm_api_key,
            base_url=settings.llm_base_url,
            default_headers={
                "HTTP-Referer": "https://github.com/Mahnoor-Zaffar/Issue_Alert",
                "X-Title": "GitHub Issue Triage",
            },
        )

    async def triage(
        self,
        title: str,
        body: str,
        labels: list[str],
        language: str | None,
        repo_url: str,
        file_context: list[dict[str, str]],
        file_paths: list[str] | None = None,
    ) -> dict[str, str]:
        user_message = self._build_user_message(title, body, labels, language, repo_url, file_context, file_paths)

        for attempt in range(3):
            try:
                response = await self._client.chat.completions.create(
                    model=settings.llm_model,
                    messages=[
                        {"role": "system", "content": SYSTEM_PROMPT},
                        {"role": "user", "content": user_message},
                    ],
                    temperature=0.3,
                    max_tokens=2000,
                )
                raw = response.choices[0].message.content or ""
                return self._parse_response(raw)

            except (RateLimitError, APITimeoutError, APIConnectionError) as exc:
                delay = 2 ** (attempt + 1)
                logger.warning(
                    "LLM error (attempt %d): %s — retrying in %ds",
                    attempt + 1,
                    exc,
                    delay,
                )
                await asyncio.sleep(delay)

        raise RuntimeError("LLM triage failed after 3 retries")

    def _build_user_message(
        self,
        title: str,
        body: str,
        labels: list[str],
        language: str | None,
        repo_url: str,
        file_context: list[dict[str, str]],
        file_paths: list[str] | None = None,
    ) -> str:
        parts = [
            f"# Issue: {title}",
            f"Repository: {repo_url}",
            f"Labels: {', '.join(labels) if labels else 'none'}",
            f"Language: {language or 'unknown'}",
            "",
            "## Issue Body",
            body or "(empty)",
        ]

        if file_paths:
            parts.append("\n## Repository source files (use ONLY these paths when naming files in the plan)")
            for fp in sorted(file_paths):
                parts.append(f"- `{fp}`")

        if file_context:
            parts.append("\n## Repository File Context")
            for fc in file_context:
                parts.append(f"\n### {fc['path']}\n```\n{fc['content']}\n```")
        else:
            parts.append("\n## Repository File Context\n(No file context available — clone failed or repo is empty.)")

        return "\n".join(parts)

    def _parse_response(self, raw: str) -> dict[str, str]:
        match = SUMMARY_PATTERN.search(raw)
        if match:
            assignment_comment = match.group(3).strip()
            return {
                "architecture_context": "",
                "issue_breakdown": match.group(1).strip(),
                "action_plan": match.group(2).strip(),
                "claim_comment": assignment_comment,
                "claim_variants": self._parse_variants(assignment_comment),
                "raw_response": raw,
            }

        logger.warning("Could not parse LLM response into sections, storing raw")
        return {
            "architecture_context": "",
            "issue_breakdown": "",
            "action_plan": "",
            "claim_comment": json.dumps([raw]),
            "claim_variants": [raw],
            "raw_response": raw,
        }

    @staticmethod
    def _parse_variants(text: str) -> list[str]:
        matches = VARIANT_RE.findall(text)
        variants = [m.strip() for m in matches if m.strip()]
        if not variants and text.strip():
            variants = [text.strip()]
        return variants
