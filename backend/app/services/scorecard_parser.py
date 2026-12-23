"""Turn a raw LLM reply into a validated scorecard."""
import json

from pydantic import ValidationError

from app.models.schema import ScorecardPayload


class ScorecardParseError(ValueError):
    """The reply holds no JSON object that matches ScorecardPayload."""


def _reply_text(content) -> str:
    """LangChain content is a string, or a list of blocks for some models."""
    if isinstance(content, str):
        return content
    return "".join(
        block if isinstance(block, str) else block.get("text", "")
        for block in content or []
    )


def parse_scorecard(content) -> dict:
    """
    Return the last valid scorecard in the reply.

    Code fences, surrounding prose and reasoning text are skipped. The last match
    wins because reasoning models may draft a scorecard before the final one.
    """
    text = _reply_text(content)
    decoder = json.JSONDecoder()
    scorecard, reason = None, "no JSON object"
    pos = text.find("{")
    while pos != -1:
        try:
            candidate, end = decoder.raw_decode(text, pos)
        except json.JSONDecodeError:
            end = pos + 1
        else:
            try:
                scorecard = ScorecardPayload.model_validate(candidate)
            except ValidationError as err:
                # Field names only: the values can quote the candidate's answers.
                fields = {str(e["loc"][0]) for e in err.errors() if e["loc"]}
                reason = "invalid fields: " + ", ".join(sorted(fields))
        pos = text.find("{", end)
    if scorecard is None:
        raise ScorecardParseError(reason)
    return scorecard.model_dump()
