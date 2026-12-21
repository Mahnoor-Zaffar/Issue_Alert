import asyncio
import json
import logging
import re

from openai import APIConnectionError, APITimeoutError, AsyncOpenAI, RateLimitError

from config.settings import settings

logger = logging.getLogger(__name__)

SYSTEM_PROMPT = """
You are a senior open source engineer triaging a GitHub issue for a contributor who may ask to be assigned.

Write short, specific notes. Use only facts visible in the issue or the supplied repository context.
Name files, functions, classes, or modules only when the supplied context confirms them. If evidence is thin,
say what is unconfirmed. Never invent facts.

Output exactly these three plain-text headings, in this order. Do not add a title, greeting, introduction, or
closing outside them. Do not put markdown marks on the headings.

What is wrong
Plan to fix
Assignment comment

What is wrong:
One or two sentences, at most 40 words. State the expected behavior, the observed behavior, and the most likely
root cause only when the evidence supports it.

Plan to fix:
Three or four terse sentences, at most 70 words. Give the concrete change, the confirmed file or function to touch,
and the regression test to add. Do not use code blocks.

Assignment comment:
A ready-to-post GitHub comment that asks to be assigned. Aim for 200 words, and never go under 180.
Write four short paragraphs in plain prose, no lists:
1. Name the issue and the confirmed area (file, function, or module) involved.
2. Say what you found: expected vs observed behavior, and likely cause when confirmed.
   For RFC/security/perf/reliability work, name the evidence and the key risk.
3. Give a broad four-step plan: the change, where it goes, the regression test or validation, and checks to run.
4. Say you are happy to adjust the approach if maintainers prefer a different direction.
End with exactly this sentence:
If no one is currently working on this, I'd be happy to take a look and put together a fix.
Sound like a careful contributor, not an assistant.

Style:
Do not use emojis or markdown formatting.
Do not say "based on my analysis", "it appears", "here is my understanding", "I analyzed", or "I hope this helps".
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
