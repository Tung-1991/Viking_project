from __future__ import annotations

import customtkinter as ctk
import pytest


@pytest.fixture
def legacy_kernel(monkeypatch):
    """Exercise inherited fake-broker contracts, never the deployed capability.

    Only explicitly marked legacy tests use this; production Viking tests keep
    the default lock. The offline runner must already have blocked networking.
    """
    import socket
    from viking_v2 import config
    assert socket.create_connection.__name__ == "block_network", "Use support/tools/run_offline.py"
    monkeypatch.setattr(config, "VIKING_MODE", False)


@pytest.fixture(scope="session")
def ui_root():
    """Reuse one Tcl interpreter; Windows Store Python cannot reliably reopen it."""
    root = ctk.CTk()
    root.withdraw()
    yield root
    if root.winfo_exists():
        root.destroy()
