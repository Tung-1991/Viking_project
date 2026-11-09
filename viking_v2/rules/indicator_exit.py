"""One partial E execution per continuous exit condition, shared by all books."""
from __future__ import annotations


def observe_exit(state: dict | None, active: bool) -> dict:
    current = dict(state or {})
    episode = max(0, int(current.get("episode", 0) or 0))
    if active and not current.get("active"):
        episode += 1
    return {"active": bool(active), "episode": episode,
            "filled_episode": max(0, int(current.get("filled_episode", 0) or 0))}


def record_exit_fill(state: dict | None, episode: int) -> dict:
    current = dict(state or {})
    current["filled_episode"] = max(int(current.get("filled_episode", 0) or 0), int(episode or 0))
    return current


def exit_already_filled(state: dict, *, repeat: bool = True) -> bool:
    if not repeat and int(state.get("filled_episode", 0) or 0) > 0:
        return True
    return bool(state.get("active") and 0 < state["episode"] <= state["filled_episode"])
