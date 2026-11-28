import json
import logging
from pathlib import Path

logger = logging.getLogger(__name__)

RATE_LIMIT_FILE = Path(__file__).resolve().parent.parent / "data" / "rate_limit.json"


def _read_state() -> dict:
    try:
        if RATE_LIMIT_FILE.exists():
            with open(RATE_LIMIT_FILE) as f:
                state = json.load(f)
                if isinstance(state, dict):
                    return state
    except OSError, json.JSONDecodeError:
        logger.exception("Failed to read rate limit info")
    return {}


def save_rate_limit(remaining: int | None, reset_epoch: int | None) -> None:
    state = _read_state()
    state.update({"remaining": remaining, "reset_epoch": reset_epoch})
    try:
        RATE_LIMIT_FILE.parent.mkdir(parents=True, exist_ok=True)
        with open(RATE_LIMIT_FILE, "w") as f:
            json.dump(state, f)
    except OSError:
        logger.exception("Failed to save rate limit info")


def read_rate_limit() -> dict:
    state = _read_state()
    return {
        "remaining": state.get("remaining"),
        "reset_epoch": state.get("reset_epoch"),
        "pools": state.get("pools", {}),
    }


def save_rate_limit_pool(name: str, limit: int | None, remaining: int | None, reset_epoch: int | None) -> None:
    """Store one GitHub quota pool without disturbing the legacy flat values."""
    state = _read_state()
    pools = state.get("pools")
    if not isinstance(pools, dict):
        pools = {}
    pools[name] = {"limit": limit, "remaining": remaining, "reset_epoch": reset_epoch}
    state["pools"] = pools
    try:
        RATE_LIMIT_FILE.parent.mkdir(parents=True, exist_ok=True)
        with open(RATE_LIMIT_FILE, "w") as f:
            json.dump(state, f)
    except OSError:
        logger.exception("Failed to save rate limit pool info")
