"""PX Mart setup hook for ``duskdeal setup --chain pxmart-tw``.

The generic setup dispatcher (``cli.setup_cmd``) looks for this
module as ``adapters.pxmart_tw.setup`` and calls
``run_setup(command, args)``:

- ``"login"`` is handled here by delegating to
  :func:`adapters.pxmart_tw.auth.run_login` (the same interactive
  phone + password + SMS OTP flow behind
  ``python -m adapters.pxmart_tw.auth login``), forwarding the
  dispatcher's ``--force``/``--out`` arguments.
- Every other command returns ``False`` (not handled), which the
  dispatcher turns into an error for this chain.

Return-value contract with the dispatcher (bool | int): ``False``
or ``None`` means "not handled" (the dispatcher may fall through or
report ``unsupported_command``); ``True`` means handled with exit
code 0; any ``int`` means handled with that int as the process exit
code.  A hook that handled a command but failed MUST return a
nonzero int, never ``False`` — ``False`` is reserved exclusively
for "not handled".  PX Mart returns ``auth.run_login``'s exit code
verbatim so a failed login surfaces as failure instead of being
mistaken for success or an unsupported command.
"""

from __future__ import annotations

import argparse
import sys
from typing import Any

from adapters.pxmart_tw import auth


def run_setup(command: str, args: argparse.Namespace) -> Any:
    """Hook contract (bool | int): ``False``/``None`` = not handled
    (dispatcher may fall through or report ``unsupported_command``);
    ``True`` = handled exit 0; ``int`` = handled, int is the process
    exit code — a hook that handled but failed must return a nonzero
    int, never ``False``.  ``"login"`` delegates to
    ``auth.run_login`` and returns its exit code verbatim; every
    other command is not handled.
    """
    if command != "login":
        return False
    # ``--mobile``/``--mobile-country`` are 7-ELEVEN-only login args
    # (shared parser surface); PX Mart login takes phone/password/OTP
    # interactively inside ``auth.run_login`` and ignores them.  Warn
    # explicitly instead of silently dropping them.
    if getattr(args, "mobile", None) or getattr(args, "mobile_country", None):
        print(
            "warning: --mobile/--mobile-country are ignored for "
            "pxmart-tw (7-ELEVEN-only login arguments)",
            file=sys.stderr,
        )
    return auth.run_login(
        force=getattr(args, "force", False),
        out=getattr(args, "out", None),
    )
