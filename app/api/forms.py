"""The one form parser for plain HTML forms (no python-multipart).

Invalid UTF-8 is replaced instead of raising, so a bad body never becomes a 500.
"""

from urllib.parse import parse_qs

from fastapi import Request


async def form_fields(request: Request) -> dict[str, str]:
    """First value of each urlencoded field; blank fields are kept as ""."""
    form = parse_qs((await request.body()).decode("utf-8", errors="replace"), keep_blank_values=True)
    return {key: values[0] for key, values in form.items()}
