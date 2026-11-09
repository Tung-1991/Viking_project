"""Presentation of recorded SELL sizing, shared by the running table and Telegram."""
from math import isfinite


def sell_request_lines(intent, *, compact=False):
    evidence = intent.details.get("exit_allocation") or {}
    lines = []
    pct = evidence.get("requested_pct")
    if pct is not None:
        basis = "GỐC" if evidence.get("basis") == "ORIGINAL" else "CÒN GIỮ"
        lines.append(f"RULE {float(pct):g}% {basis} → {intent.quantity:,} CP")
    held = int(evidence.get("held_quantity", 0) or 0)
    if held > 0:
        lines.append(f"THỰC {round(intent.quantity / held * 100, 2):g}% · {intent.quantity:,}/{held:,} CP khi tính KL")
    elif not lines:
        lines.append(f"ĐẶT {intent.quantity:,} CP · TỶ LỆ GỐC CHƯA LƯU")
    level = float(intent.details.get("normal_next_trigger_price") or intent.details.get("normal_trigger_price") or 0)
    step = float(intent.details.get("normal_repeat_step_pct") or intent.details.get("normal_giveback_pct") or 0)
    if compact:
        lines = [f"{float(pct):g}% {basis}" if pct is not None else "TỶ LỆ CHƯA LƯU"]
        if pct is not None and held > 0 and abs(intent.quantity / held * 100 - float(pct)) >= .5:
            lines.append(f"THỰC {round(intent.quantity / held * 100, 2):g}%")
        if isfinite(level) and level > 0:
            lines.append(f"MỐC {level * 1000:,.0f}đ")
        # This is the original request's frozen sizing context, not a fresh
        # broker position. Unknown results/concurrent SELLs cannot prove holdings.
        if intent.status != "UNKNOWN" and not evidence.get("reserved_quantity") and held >= intent.filled_quantity and held > 0:
            lines.append(f"CÒN GIỮ {held - intent.filled_quantity:,} CP")
        if evidence.get("reserved_quantity"):
            lines.append(f"SELL KHÁC CHỜ {int(evidence['reserved_quantity']):,} CP")
        return lines
    if isfinite(level) and level > 0:
        lines.append(f"MỐC {level * 1000:,.0f}đ")
    if intent.details.get("normal_repeat_enabled") is True and isfinite(step) and step > 0:
        if intent.details.get("protection_stage") == "ARM":
            limit = "TRÊN VỐN" if intent.details.get("normal_repeat_below_arm_enabled") else f"LÃI ≥{float(intent.details.get('normal_arm_pct', 0)):g}%"
            lines.append(f"LẶP: LÙI {step:g} ĐIỂM % LÃI · {limit}")
        else:
            lines.append(f"LẶP: GIẢM THÊM {step:g}%")
    if evidence.get("sold_quantity") is not None:
        lines.append(f"TRƯỚC LỆNH · MUA {int(evidence.get('entry_quantity', 0)):,} CP · ĐÃ BÁN {int(evidence['sold_quantity']):,} CP")
    if evidence.get("reserved_quantity"):
        lines.append(f"SELL KHÁC ĐANG GIỮ {int(evidence['reserved_quantity']):,} CP")
    return lines


def sell_fill_costs(intent):
    """Read confirmed fees/tax for exactly this request's filled shares."""
    if intent.filled_quantity <= 0 or intent.details.get("fill_accounting_reconcile_required") or intent.details.get("unaccounted_fill_quantity"):
        return None, None
    try:
        progress = dict(intent.details.get("broker_progress") or {})
        if intent.broker_filled_quantity > 0 and intent.broker_order_id not in progress:
            progress[intent.broker_order_id] = dict(filled=intent.broker_filled_quantity,
                fee=intent.broker_fee_logged, tax=intent.broker_tax_logged)
        rows = [row for row in progress.values() if float(row.get("filled", 0) or 0) > 0]
        if not rows or sum(float(row["filled"]) for row in rows) != intent.filled_quantity:
            return None, None
        costs = []
        for field in ("fee", "tax"):
            values = [float(row.get(field, 0)) for row in rows]
            known = all(str(row.get(field + "_known")).lower() in {"true", "1"}
                        or row.get(field + "_known") is None and value > 0
                        for row, value in zip(rows, values))
            total = sum(values)
            costs.append(total if known and isfinite(total) and all(isfinite(value) and value >= 0 for value in values) else None)
        return tuple(costs)
    except (AttributeError, TypeError, ValueError, OverflowError):
        return None, None
