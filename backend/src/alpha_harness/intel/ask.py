"""One way for the Intelligence features to ask the assistant for JSON or text.

Wraps :meth:`LLMService.generate`: picks the first model that can run, asks for a schema,
and reads the answer tolerantly (models wrap JSON in fences or add a sentence around it).
"""

import json
import re
from typing import TYPE_CHECKING, Any, TypeVar

from pydantic import BaseModel, ValidationError

if TYPE_CHECKING:
    from ..llm.service import LLMService

T = TypeVar("T", bound=BaseModel)

_FENCE = re.compile(r"^```[a-zA-Z]*\s*(.*?)\s*```$", re.DOTALL)


class NoModel(RuntimeError):
    """No assistant model can run: no key, or every budget spent."""


def loose_json(text: str) -> Any:
    """The first JSON value in ``text``, fences and surrounding prose ignored."""
    body = text.strip()
    if m := _FENCE.match(body):
        body = m.group(1)
    try:
        return json.loads(body)
    except json.JSONDecodeError:
        pass
    for open_, close in (("{", "}"), ("[", "]")):
        start, end = body.find(open_), body.rfind(close)
        if 0 <= start < end:
            try:
                return json.loads(body[start : end + 1])
            except json.JSONDecodeError:
                continue
    raise ValueError("no JSON in the answer")


async def model_ref(llm: LLMService, preferred: str | None = None) -> str:
    runnable = await llm.runnable()
    if not runnable:
        raise NoModel("No assistant model is available. Add a key in Settings › Assistant.")
    refs = [str(r["ref"]) for r in runnable]
    return preferred if preferred in refs else refs[0]


async def ask_json(
    llm: LLMService,
    schema: type[T],
    *,
    system: str,
    user: str,
    temperature: float = 0.3,
    preferred: str | None = None,
    tries: int = 2,
) -> tuple[T, int]:
    """``(answer, tokens)``. Asks again once, naming the fault, when the answer does not parse."""
    ref = await model_ref(llm, preferred)
    spent, fault = 0, ""
    for _ in range(max(1, tries)):
        answer = await llm.generate(
            system=system,
            user=user
            + (
                f"\n\nYour last answer was unusable: {fault}. Return only the JSON."
                if fault
                else ""
            ),
            model_ref=ref,
            response_schema=schema.model_json_schema(),
            temperature=temperature,
        )
        spent += answer.total_tokens
        try:
            return schema.model_validate(loose_json(answer.text)), spent
        except (ValueError, ValidationError) as exc:
            fault = str(exc)[:200]
    raise ValueError(f"The assistant did not return usable JSON: {fault}")


async def ask_text(
    llm: LLMService,
    *,
    system: str,
    user: str,
    temperature: float = 0.2,
    preferred: str | None = None,
) -> tuple[str, int]:
    ref = await model_ref(llm, preferred)
    answer = await llm.generate(
        system=system,
        user=user,
        model_ref=ref,
        response_schema={"type": "string"},
        temperature=temperature,
    )
    return answer.text, answer.total_tokens
