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

Return-value contract with the dispatcher: ``False`` means "not
handled"; otherwise the hook returns a process exit code (``True``
is accepted as handled-with-success).  PX Mart returns
``auth.run_login``'s exit code verbatim so a failed login surfaces
as failure instead of being mistaken for success or an unsupported
command.
"""

from __future__ import annotations

import argparse
from typing import Any

from adapters.pxmart_tw import auth


def run_setup(command: str, args: argparse.Namespace) -> Any:
    if command != "login":
        return False
    return auth.run_login(
        force=getattr(args, "force", False),
        out=getattr(args, "out", None),
    )
