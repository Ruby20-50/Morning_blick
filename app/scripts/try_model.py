"""Try the local model by hand: uv run python -m app.scripts.try_model "your question"

Prints the answer, or a plain sentence on failure (exit code 1). Nothing else uses it.
"""

import sys

from app.ai_models.client import ModelError, ask

SYSTEM = "You are a helpful assistant. Answer briefly and in plain words."


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    question = " ".join(args).strip()
    if not question:
        print('Usage: uv run python -m app.scripts.try_model "your question"', file=sys.stderr)
        return 2
    try:
        print(ask(SYSTEM, question))
    except ModelError as error:
        print(error, file=sys.stderr)  # the fixed text for its code, e.g. "...not configured..."
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
