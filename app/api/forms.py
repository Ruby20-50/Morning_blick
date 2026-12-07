"""Plain HTML forms: the one parser (no python-multipart) and the one redirect back.

Invalid UTF-8 is replaced instead of raising, so a bad body never becomes a 500.
"""

from urllib.parse import parse_qs

from fastapi import Request
from fastapi.responses import RedirectResponse


async def form_fields(request: Request) -> dict[str, str]:
    """First value of each urlencoded field; blank fields are kept as ""."""
    form = parse_qs((await request.body()).decode("utf-8", errors="replace"), keep_blank_values=True)
    return {key: values[0] for key, values in form.items()}


def back_to(anchor: str, param: str, code: str | None = None) -> RedirectResponse:
    """303 to the start page at `anchor`, with a fixed code (an error, or a done message)
    in `param`. 303: the browser follows with GET, so a reload does not resend the form."""
    url = f"/?{param}={code}#{anchor}" if code else f"/#{anchor}"
    return RedirectResponse(url, status_code=303)
