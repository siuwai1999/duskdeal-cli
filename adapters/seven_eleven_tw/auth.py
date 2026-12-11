"""Authentication for the 7-ELEVEN Taiwan (OPENPOINT LoveFood) API.

The upstream API requires an access token obtained from
``/LoveFood/api/Auth/FrontendAuth/AccessToken``. How the token is
acquired and cached lives here so ``stock.py`` stays a thin client.
"""

from __future__ import annotations


def get_access_token() -> str:
    """Return a valid LoveFood access token, refreshing it if needed."""
    raise NotImplementedError("7-ELEVEN auth is not implemented yet")
