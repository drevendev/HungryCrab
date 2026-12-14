"""Load strict analysis policy and ledger from an admitted maw snapshot.

This is an input boundary, not a remote result exporter or publication grant.
The caller owns the live private snapshot and supplies its logical maw label.
"""

from __future__ import annotations

import yaml

from .errors import CrabError
from .fetch.strict_materialization import StrictSnapshot
from .ledger import Ledger
from .maw import CONFIG_FILE, MAX_MAW_CONFIG_BYTES, MawConfig, load_maw_yaml

REPO_LEDGER = ".crab/ledger.json"


def _load_policy(snapshot: StrictSnapshot) -> MawConfig:
    payload = snapshot.read_control_file(CONFIG_FILE, max_bytes=MAX_MAW_CONFIG_BYTES)
    if payload is None:
        return MawConfig(root=snapshot.root.resolve())
    try:
        text = payload.decode("utf-8")
        data = load_maw_yaml(text)
        if data is None and all(
            not line.strip() or line.lstrip().startswith("#") for line in text.splitlines()
        ):
            data = {}
        if isinstance(data, dict):
            return MawConfig.from_data(snapshot.root, data)
    except (
        CrabError,
        yaml.YAMLError,
        ValueError,
        TypeError,
        KeyError,
        IndexError,
        AttributeError,
        OverflowError,
        RecursionError,
    ):
        # The ordinary validator may quote a private key, value, or stage path.
        pass
    raise CrabError("MAW_CONTROL_INVALID")


def load_strict_maw_controls(
    snapshot: StrictSnapshot, *, maw_label: str, max_ledger_bytes: int
) -> tuple[MawConfig, Ledger]:
    """Read each selected control from verified bytes, with no ordinary loader fallback.

    Only the repo ledger in the admitted tree can influence strict analysis.
    A genuinely absent repo ledger or explicit none mode has empty memory.
    A cache ledger is mutable external state and is not part of this profile.
    """
    if not isinstance(maw_label, str) or not maw_label.strip():
        raise ValueError("strict analysis requires a logical maw label")
    if type(max_ledger_bytes) is not int or max_ledger_bytes <= 0:
        raise ValueError("strict ledger byte limit must be a positive integer")
    config = _load_policy(snapshot)
    if config.ledger == "none":
        return config, Ledger(None, maw=maw_label)
    if config.ledger != "repo":
        raise CrabError("LEDGER_MODE_NOT_ADMITTED")
    payload = snapshot.read_control_file(REPO_LEDGER, max_bytes=max_ledger_bytes)
    if payload is None:
        return config, Ledger(None, maw=maw_label)
    return config, Ledger.from_control_bytes(payload, maw=maw_label)
