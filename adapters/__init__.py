"""Chain adapters: one subpackage per convenience-store chain and region.

Every subpackage with a ``stock`` submodule is auto-discovered by
``adapters.registry`` -- adding a chain means adding a new subpackage
(see ``adapters/base.py`` for the contract), with no edits to ``cli/``
or ``catalog/``.
"""
