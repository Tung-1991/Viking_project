"""Related regression cases; fixtures and assertions are preserved."""
from __future__ import annotations

import time
import tkinter as tk
import customtkinter as ctk
import pytest
from viking_v2.config import AppSettings, load_settings
from viking_v2.rules.window import RuleSettingsPopup
from viking_v2.trading.state import TradeStateStore
from concurrent.futures import Future
from copy import deepcopy
from types import SimpleNamespace
from support.tests.portfolio.test_priority_capital_and_block import _losses
from support.tests.ui.test_rule_capital_preview import Label, Value
from viking_v2.dashboard.actions import DashboardActionsMixin
from viking_v2.dashboard.panels import DashboardPanelsMixin
from viking_v2.dashboard.loss_preview import loss_lock_caption, loss_lock_key


# loss lock ui
def settle_blocks(rule):
    deadline = time.monotonic() + 5
    while rule._block_future is not None:
        assert time.monotonic() < deadline, "Loss-lock display did not finish"
        ready = tk.BooleanVar(master=rule.top, value=False)
        rule.top.after(20, lambda: ready.set(True))
        rule.top.wait_variable(ready)


@pytest.fixture
def make_rule(ui_root, tmp_path):
    popups = []
    sequence = 0

    def create(*, mode="TIMED", paper=True, state=True):
        nonlocal sequence
        sequence += 1
        settings = AppSettings(paper_mode=paper, rule_parameters={
            "loss_lock_count": 3, "loss_lock_hours": 24, "loss_lock_mode": mode,
        }).normalize()
        trades = TradeStateStore(tmp_path / f"trades-{sequence}.json",
                                 loss_lock_policy=lambda: (3, "BLOCK")) if state else None
        rule = RuleSettingsPopup(ui_root, settings, f"LOSS_UI_{sequence}", lambda: None,
                                 trade_state=trades)
        popups.append(rule)
        settle_blocks(rule)
        return rule

    yield create
    for rule in popups:
        rule._close()


def _block(trades, symbol, mode):
    for _ in range(3):
        cycle = trades.create(symbol, mode)
        trades.record_buy_fill(cycle.id, 100, 20)
        trades.record_sell_fill(cycle.id, 100, 19)


@pytest.mark.parametrize("mode", ["TIMED", "BLOCK"])
@pytest.mark.parametrize("state", [True, False])
def test_loss_modes_construct_sync_and_save_without_changing_thresholds(make_rule, mode, state):
    rule = make_rule(mode=mode, state=state)
    assert rule.loss_lock_mode_selector.get() == ("KHÓA HẲN" if mode == "BLOCK" else "THEO GIỜ")
    assert rule.loss_lock_hours.cget("state") == ("disabled" if mode == "BLOCK" else "normal")
    assert rule.loss_lock_hours.master.winfo_manager() == ("" if mode == "BLOCK" else "pack")

    for choice, expected in [("KHÓA HẲN", "BLOCK"), ("THEO GIỜ", "TIMED")]:
        # Invoke the native segmented control's user callback, not only the BooleanVar.
        rule.loss_lock_mode_selector.set(choice, from_button_callback=True)
        assert rule.loss_block.get() == (expected == "BLOCK")
        assert rule.loss_lock_hours.cget("state") == ("disabled" if expected == "BLOCK" else "normal")
        assert rule.loss_lock_hours.master.winfo_manager() == ("" if expected == "BLOCK" else "pack")
        assert rule.loss_lock_hours.get() == "24"
        rule.save()
        assert "ĐÃ LƯU" in rule.status.cget("text")
        saved = load_settings(rule.account_id)
        assert saved.rule_parameters["loss_lock_mode"] == expected
        assert saved.rule_parameters["loss_lock_count"] == 3
        assert saved.rule_parameters["loss_lock_hours"] == 24

    rule.loss_block.set(True)
    assert rule.loss_lock_mode_selector.get() == "KHÓA HẲN"


def test_empty_book_and_existing_manual_locks_remain_clear_in_timed_mode(make_rule, monkeypatch):
    rule = make_rule()
    trades = rule.trade_state
    assert rule.block_symbol.get() == "Không có mã"
    assert rule.block_symbol.cget("state") == "disabled"
    assert rule.block_unlock.cget("text") == "CHƯA CÓ MÃ KHÓA TAY"
    assert rule.block_unlock.cget("state") == "disabled"
    assert rule.loss_unlock_row.winfo_manager() == ""
    monkeypatch.setattr("viking_v2.rules.window.messagebox.askyesno",
                        lambda *_a, **_kw: pytest.fail("Empty book must not prompt"))
    rule._unlock_block()
    settle_blocks(rule)

    _block(trades, "FPT", "PAPER")
    _block(trades, "SSI", "PAPER")
    _block(trades, "MSN", "REAL")
    rule._refresh_blocks()
    settle_blocks(rule)
    assert rule.block_symbol.cget("values") == ["FPT", "SSI"]
    assert rule.block_symbol.cget("state") == "normal"
    assert rule.block_unlock.cget("text") == "MỞ KHÓA MÃ"
    assert rule.block_unlock.cget("state") == "normal"
    assert rule.loss_unlock_row.winfo_manager() == "pack"
    rule.block_symbol.set("SSI")
    rule._refresh_blocks()
    settle_blocks(rule)
    assert rule.block_symbol.get() == "SSI"
    rule.loss_block.set(True)
    rule.loss_block.set(False)
    assert trades.loss_blocks("PAPER") == ["FPT", "SSI"]

    rule.block_book.set("REAL")
    rule._refresh_blocks()
    settle_blocks(rule)
    assert rule.block_symbol.get() == "MSN"
    assert rule.block_symbol.cget("values") == ["MSN"]

    # The other book's locks keep its selector reachable when this book is empty.
    trades.unlock_loss_block("MSN", "REAL")
    rule._refresh_blocks()
    settle_blocks(rule)
    assert rule.block_unlock.cget("state") == "disabled"
    assert rule.loss_unlock_row.winfo_manager() == "pack"


def test_timed_cooldown_is_not_mislabeled_as_manual_lock(make_rule):
    rule = make_rule()
    trades = rule.trade_state
    trades.loss_lock_policy = lambda: (3, "TIMED")
    _block(trades, "FPT", "PAPER")
    assert trades.is_loss_locked("FPT", "PAPER", lock_mode="TIMED")
    rule._refresh_blocks()
    settle_blocks(rule)
    assert rule.block_symbol.get() == "Không có mã"
    assert rule.block_unlock.cget("state") == "disabled"
    assert rule.loss_unlock_row.winfo_manager() == ""


def test_permanent_mode_does_not_validate_hidden_duration(make_rule):
    rule = make_rule()
    rule.loss_lock_hours.delete(0, "end")
    rule.loss_lock_hours.insert(0, "invalid")
    rule.loss_lock_mode_selector.set("KHÓA HẲN", from_button_callback=True)
    rule.save()
    saved = load_settings(rule.account_id)
    assert "ĐÃ LƯU" in rule.status.cget("text")
    assert saved.rule_parameters["loss_lock_mode"] == "BLOCK"
    assert saved.rule_parameters["loss_lock_hours"] == 24
    rule.loss_lock_mode_selector.set("THEO GIỜ", from_button_callback=True)
    rule.save()
    assert "KHÔNG THỂ LƯU" in rule.status.cget("text")
    assert load_settings(rule.account_id).rule_parameters["loss_lock_mode"] == "BLOCK"


def test_unlock_cancel_success_and_stale_book_selection(make_rule, monkeypatch):
    rule = make_rule(mode="BLOCK")
    trades = rule.trade_state
    _block(trades, "FPT", "PAPER")
    _block(trades, "FPT", "REAL")
    rule._refresh_blocks()
    settle_blocks(rule)
    monkeypatch.setattr("viking_v2.rules.window.messagebox.askyesno", lambda *_a, **_kw: False)
    rule._unlock_block()
    settle_blocks(rule)
    assert trades.loss_blocks("PAPER") == ["FPT"]
    assert trades.loss_streak("FPT", "PAPER") == 3

    monkeypatch.setattr("viking_v2.rules.window.messagebox.askyesno", lambda *_a, **_kw: True)
    rule._unlock_block()
    settle_blocks(rule)
    assert trades.loss_blocks("PAPER") == []
    assert trades.loss_streak("FPT", "PAPER") == 0
    assert trades.loss_blocks("REAL") == ["FPT"]
    assert rule.block_symbol.get() == "Không có mã"
    assert rule.block_unlock.cget("state") == "disabled"
    assert "ĐÃ MỞ KHÓA · FPT · PAPER" == rule.status.cget("text")

    # A selection left over from another book must not unlock that book's symbol.
    rule.block_symbol.set("FPT")
    monkeypatch.setattr("viking_v2.rules.window.messagebox.askyesno",
                        lambda *_a, **_kw: pytest.fail("Stale selection must not prompt"))
    rule._unlock_block()
    settle_blocks(rule)
    assert trades.loss_blocks("REAL") == ["FPT"]
    assert rule.block_symbol.get() == "Không có mã"


def test_lock_removed_while_confirmation_open_does_not_claim_success(make_rule, monkeypatch):
    rule = make_rule()
    trades = rule.trade_state
    _block(trades, "FPT", "PAPER")
    rule._refresh_blocks()
    settle_blocks(rule)

    def confirm(*_a, **_kw):
        trades.unlock_loss_block("FPT", "PAPER")
        return True

    monkeypatch.setattr("viking_v2.rules.window.messagebox.askyesno", confirm)
    rule._unlock_block()
    settle_blocks(rule)
    assert rule.status.cget("text") == "KHÓA ĐÃ THAY ĐỔI · FPT · PAPER"
    assert rule.block_unlock.cget("state") == "disabled"


@pytest.mark.parametrize("scaling", [1.0, 1.25, 1.5])
@pytest.mark.parametrize("width", [900, 1080])
def test_loss_card_controls_stay_inside_card_at_small_width_and_dpi(make_rule, ui_root, scaling, width):
    ctk.set_widget_scaling(scaling)
    ctk.set_window_scaling(scaling)
    try:
        rule = make_rule()
        rule.top.geometry(f"{width}x720+0+0")
        rule.tabs.set("NGHIỆP VỤ")
        rule.phase_tabs.set("PHASE 3 · VỐN & BẢO VỆ")
        ui_root.update()
        ui_root.update_idletasks()
        card = rule.loss_lock.master.master
        # Each native control and hint must remain within its row/card. No new rows.
        rows = [child for child in card.winfo_children() if isinstance(child, ctk.CTkFrame)]
        assert len(rows) == 5
        for row in rows:
            if not row.winfo_manager():
                continue
            assert row.winfo_x() + row.winfo_width() <= card.winfo_width() + 2
            for child in row.winfo_children():
                if isinstance(child, (ctk.CTkLabel, ctk.CTkEntry, ctk.CTkOptionMenu,
                                      ctk.CTkButton, ctk.CTkSegmentedButton)):
                    assert child.winfo_x() >= -2
                    assert child.winfo_x() + child.winfo_width() <= row.winfo_width() + 2
        assert rule.loss_unlock_row.winfo_manager() == ""
    finally:
        ctk.set_widget_scaling(1.0)
        ctk.set_window_scaling(1.0)


# p3 loss preview
NOW = 1_700_003_600.0


@pytest.mark.parametrize("mode", ["REAL", "PAPER"])
@pytest.mark.parametrize("policy", ["TIMED", "BLOCK"])
def test_preview_reads_exact_lock_without_changing_ledger(tmp_path, mode, policy):
    state = TradeStateStore(tmp_path / "trades.json")
    _losses(state, "HDB", mode)
    before = deepcopy(state.store.read())
    status = state.loss_lock_status("HDB", mode, lock_mode=policy, now=NOW)
    assert status["streak"] == 3 and status["locked"]
    assert status["mode"] == policy
    assert status["until"] == (1_700_086_400 if policy == "TIMED" else None)
    assert state.store.read() == before
    assert state.loss_lock_status("HDB", "PAPER" if mode == "REAL" else "REAL", now=NOW)["streak"] == 0
    restarted = TradeStateStore(tmp_path / "trades.json")
    assert restarted.loss_lock_status("HDB", mode, lock_mode=policy, now=NOW) == status


@pytest.mark.parametrize("count,hours,now,expected", [
    (0, 24, NOW, 0), (2, 24, NOW, 2), (3, 24, NOW, 3),
    (3, 24, 1_700_086_400, 0), (3, 24, 1_700_090_000, 0),
    (3, 0, NOW, 0), (3, 48, 1_700_090_000, 3),
])
def test_preview_and_rule_share_expiry_and_streak(tmp_path, count, hours, now, expected):
    state = TradeStateStore(tmp_path / "trades.json")
    _losses(state, "HDB", count=count)
    before = deepcopy(state.store.read())
    preview = state.loss_lock_status("HDB", "REAL", lock_hours=hours, now=now)
    assert preview["streak"] == expected
    assert state.store.read() == before
    assert state.active_loss_streak("HDB", "REAL", lock_hours=hours, now=now) == expected
    assert state.is_loss_locked("HDB", "REAL", lock_hours=hours, now=now) == preview["locked"]


def test_legacy_preview_never_invents_or_restarts_timer(tmp_path):
    state = TradeStateStore(tmp_path / "trades.json")
    _losses(state, "HDB")
    raw = state.store.read()
    raw["loss_streak_updated_at"] = {}
    state.store.write(raw)
    assert state.loss_lock_status("HDB", "REAL", now=NOW)["started_at"] == 1_700_000_000
    assert state.store.read() == raw
    raw["cycles"] = []
    state.store.write(raw)
    status = state.loss_lock_status("HDB", "REAL", now=NOW)
    assert status["locked"] and status["until"] is None
    assert state.loss_lock_status("HDB", "REAL", now=NOW + 3600)["until"] is None
    assert state.store.read() == raw


@pytest.mark.parametrize("policy", ["TIMED", "BLOCK"])
def test_unlock_only_selected_symbol_and_book_preserves_history_capital(tmp_path, policy):
    state = TradeStateStore(tmp_path / "trades.json", loss_lock_policy=lambda: (3, policy))
    for symbol, book in (("HDB", "REAL"), ("CTS", "REAL"), ("HDB", "PAPER")):
        _losses(state, symbol, book)
    before = deepcopy(state.store.read())
    assert state.unlock_loss_lock("HDB", "REAL", lock_mode=policy, now=NOW)
    after = state.store.read()
    assert after["cycles"] == before["cycles"] and after["capital"] == before["capital"]
    assert after["loss_streaks"]["REAL|HDB"] == 0
    for field in ("loss_streaks", "loss_streak_updated_at", "loss_blocks"):
        for key, value in before[field].items():
            if key != "REAL|HDB":
                assert after[field][key] == value
    assert not state.unlock_loss_lock("HDB", "REAL", lock_mode=policy, now=NOW)
    restarted = TradeStateStore(tmp_path / "trades.json")
    assert not restarted.is_loss_locked("HDB", "REAL", lock_mode=policy, now=NOW)


def test_expired_lock_is_not_reset_again_and_latched_block_survives_policy_change(tmp_path):
    state = TradeStateStore(tmp_path / "trades.json", loss_lock_policy=lambda: (3, "BLOCK"))
    _losses(state, "HDB")
    assert state.loss_lock_status("HDB", "REAL", now=NOW + 1e6)["permanent"]
    assert state.unlock_loss_lock("HDB", "REAL", now=NOW + 1e6)
    _losses(state, "CTS")
    raw = state.store.read()
    raw["loss_blocks"].pop("REAL|CTS")
    state.store.write(raw)
    assert not state.unlock_loss_lock("CTS", "REAL", now=NOW + 1e6)
    assert state.store.read() == raw


def test_caption_shows_remaining_and_full_timestamp_without_negative_time(tmp_path):
    state = TradeStateStore(tmp_path / "trades.json")
    _losses(state, "HDB")
    status = state.loss_lock_status("HDB", "REAL", now=NOW)
    key = loss_lock_key("HDB", "REAL", {})
    text, hint, locked = loss_lock_caption(status, key, now=NOW)
    assert text == "LỖ 3/3 · 23h" and locked
    assert "HDB · REAL" in hint and "15/11/2023" in hint and "không reset thống kê" in hint
    text, _, locked = loss_lock_caption(status, key, now=status["until"])
    assert text.endswith("CHỜ") and not locked
    for missing in (None, {"error": True}):
        text, _, locked = loss_lock_caption(missing, key, now=NOW)
        assert "LỖ --/3" in text and not locked


class Deferred:
    def __init__(self):
        self.jobs = []

    def submit(self, fn, *args, **kwargs):
        future = Future()
        self.jobs.append((future, fn, args, kwargs))
        return future

    def finish(self):
        future, fn, args, kwargs = self.jobs.pop(0)
        try:
            future.set_result(fn(*args, **kwargs))
        except Exception as exc:
            future.set_exception(exc)


class Preview(DashboardPanelsMixin, DashboardActionsMixin):
    pass


def view_at(tmp_path, monkeypatch):
    view = Preview()
    view.running = True
    view.settings = AppSettings()
    view.symbol, view.mode = Value("HDB"), Value("REAL")
    view.trade_state = TradeStateStore(tmp_path / "trades.json")
    view._position_read_executor = Deferred()
    view.preview_loss_label = Label()
    view.preview_loss_unlock = Label()
    view._post_ui = lambda callback: callback()
    view._update_order_preview = lambda: None
    view._log = lambda *_args: None
    monkeypatch.setattr("viking_v2.trading.state.time.time", lambda: NOW)
    return view


def test_background_read_ignores_old_symbol_and_book(tmp_path, monkeypatch):
    view = view_at(tmp_path, monkeypatch)
    _losses(view.trade_state, "HDB")
    assert view._loss_lock_preview("HDB", "REAL") is None
    view.symbol.value, view.mode.value = "CTS", "PAPER"
    view._position_read_executor.finish()
    assert not getattr(view, "_loss_preview_cache", {})
    assert view._loss_lock_preview("CTS", "PAPER") is None
    view._position_read_executor.finish()
    assert view._loss_lock_preview("CTS", "PAPER")["streak"] == 0


@pytest.mark.parametrize("confirm", [False, True])
def test_button_captures_original_book_and_only_writes_after_confirmation(tmp_path, monkeypatch, confirm):
    view = view_at(tmp_path, monkeypatch)
    _losses(view.trade_state, "HDB")
    _losses(view.trade_state, "CTS", "PAPER")
    view._loss_lock_preview("HDB", "REAL")
    view._position_read_executor.finish()
    view._render_loss_lock_preview("HDB")
    assert "LỖ 3/3" in view.preview_loss_label.options["text"]
    assert view.preview_loss_unlock.options["state"] == "normal"
    before = deepcopy(view.trade_state.store.read())
    def ask(*args, **kwargs):
        assert "HDB · REAL" in args[1]
        view.symbol.value, view.mode.value = "CTS", "PAPER"
        return confirm
    monkeypatch.setattr("viking_v2.dashboard.actions.messagebox.askyesno", ask)
    view._unlock_preview_loss()
    assert view.trade_state.store.read() == before
    if confirm:
        view._position_read_executor.finish()
        assert view.trade_state.loss_streak("HDB", "REAL") == 0
        assert view.trade_state.loss_streak("CTS", "PAPER") == 3
    else:
        assert not view._position_read_executor.jobs


def test_failed_read_shows_error_and_never_authorizes_unlock(tmp_path, monkeypatch):
    view = view_at(tmp_path, monkeypatch)
    def broken(*args, **kwargs):
        raise OSError("isolated read failure")
    view.trade_state.loss_lock_status = broken
    view._loss_lock_preview("HDB", "REAL")
    view._position_read_executor.finish()
    view._render_loss_lock_preview("HDB")
    assert "· LỖI" in view.preview_loss_label.options["text"]
    monkeypatch.setattr("viking_v2.dashboard.actions.messagebox.askyesno", lambda *_a, **_k: pytest.fail("no unlock on missing data"))
    view._unlock_preview_loss()
    assert not view._position_read_executor.jobs


def test_changing_selection_before_click_cannot_unlock_hidden_old_symbol(tmp_path, monkeypatch):
    view = view_at(tmp_path, monkeypatch)
    _losses(view.trade_state, "HDB")
    view._loss_lock_preview("HDB", "REAL")
    view._position_read_executor.finish()
    view._render_loss_lock_preview("HDB")
    view.symbol.value = "CTS"
    monkeypatch.setattr("viking_v2.dashboard.actions.messagebox.askyesno", lambda *_a, **_k: pytest.fail("stale button"))
    view._unlock_preview_loss()
    assert view.trade_state.loss_streak("HDB", "REAL") == 3
    assert not view._position_read_executor.jobs


@pytest.mark.parametrize("expired", [False, True])
def test_unlock_revalidates_expiry_and_reports_write_failure(tmp_path, monkeypatch, expired):
    view = view_at(tmp_path, monkeypatch)
    _losses(view.trade_state, "HDB")
    view._loss_lock_preview("HDB", "REAL")
    view._position_read_executor.finish()
    view._render_loss_lock_preview("HDB")
    before, logs = deepcopy(view.trade_state.store.read()), []
    view._log = lambda message, *_args: logs.append(message)
    monkeypatch.setattr("viking_v2.dashboard.actions.messagebox.askyesno", lambda *_a, **_k: True)
    view._unlock_preview_loss()
    if expired:
        monkeypatch.setattr("viking_v2.trading.state.time.time", lambda: NOW + 100_000)
    else:
        def fail(*_args, **_kwargs):
            raise OSError("isolated write failure")
        view.trade_state.unlock_loss_lock = fail
    view._position_read_executor.finish()
    assert not view._loss_unlock_busy and view.trade_state.store.read() == before
    assert any("đã hết" in message if expired else "Không mở được" in message for message in logs)


@pytest.mark.parametrize("scaling,width", [(1.0, 720), (1.5, 720), (1.0, 1100), (1.5, 1100)])
def test_native_p3_locked_row_and_button_fit_compact_card(ui_root, tmp_path, scaling, width):
    import tkinter as tk
    from tkinter import font as tkfont
    import customtkinter as ctk
    from support.tests.ui.test_rule_capital_preview import subject
    from viking_v2.dashboard.windows import fit_label_text

    ctk.set_widget_scaling(scaling)
    top = ctk.CTkToplevel(ui_root)
    top.geometry(f"{width}x640+0+0")
    view = subject()
    view._layout_preview_pages = lambda *_args: DashboardPanelsMixin._layout_preview_pages(view)
    state = TradeStateStore(tmp_path / "trades.json")
    _losses(state, "HDB")
    snapshot = state.loss_lock_status("HDB", "REAL", now=NOW)
    # Presentation clock and ledger snapshot agree without touching real runtime.
    snapshot["started_at"] = time.time() - 3600
    snapshot["until"] = snapshot["started_at"] + 24 * 3600
    view._loss_lock_preview = lambda *_args: snapshot
    try:
        view._build_order_preview_tab(top)
        view._select_preview_tab("TỔNG QUAN")
        view._em_states = {}
        view._refresh_rule_preview({"execution_mode": "REAL", "decisions": {"HDB": {
            "action": "WAIT", "details": {"entry_checks": {
                "whipsaw_enabled": True, "whipsaw_crossovers": 3,
                "whipsaw_limit": 3, "whipsaw_window": 7,
                "loss_streak": 3, "loss_lock_count": 3, "loss_blocked": True,
            }}}}}, "HDB")
        view._render_loss_lock_preview("HDB")
        settled = tk.BooleanVar(master=ui_root, value=False)
        ui_root.after(220, lambda: settled.set(True))
        ui_root.wait_variable(settled)
        ui_root.update_idletasks()
        label, button = view.preview_loss_label, view.preview_loss_unlock
        whipsaw = view.preview_rule_phase3_detail
        fit_label_text(label, base_font=("Segoe UI", 11), minimum_size=8)
        ui_root.update_idletasks()
        assert button.winfo_ismapped() and button.cget("state") == "normal"
        assert label.winfo_rootx() + label.winfo_width() <= button.winfo_rootx()
        assert button.winfo_rootx() + button.winfo_width() <= button.master.winfo_rootx() + button.master.winfo_width()
        font = tkfont.Font(root=ui_root, font=label._label.cget("font"))
        assert font.measure(label.cget("text")) <= label.winfo_width()
        assert label.winfo_y() + label.winfo_height() <= label.master.winfo_height()
        assert label.winfo_rooty() + label.winfo_height() <= view.preview_health_group.winfo_rooty()
        assert abs(label.winfo_rooty() - whipsaw.winfo_rooty()) <= 2
        assert whipsaw.winfo_rootx() + whipsaw.winfo_width() <= label.master.winfo_rootx()
        font = tkfont.Font(root=ui_root, font=whipsaw._label.cget("font"))
        assert font.measure(whipsaw.cget("text")) <= whipsaw.winfo_width(), (
            whipsaw.cget("text"), whipsaw.winfo_width())
        geometry = (view.preview_rule_phase3_card.winfo_height(),
                    view.preview_focus_panel.winfo_height(), button.winfo_rootx())
        snapshot.update(locked=False, streak=0)
        view._render_loss_lock_preview("HDB")
        ui_root.update_idletasks()
        assert button.winfo_ismapped() and button.cget("state") == "disabled"
        assert (view.preview_rule_phase3_card.winfo_height(),
                view.preview_focus_panel.winfo_height(), button.winfo_rootx()) == geometry
    finally:
        top.destroy()
        ctk.set_widget_scaling(1.0)
