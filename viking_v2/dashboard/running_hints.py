"""One delayed tooltip per running table, following its column and row."""
from math import ceil
from time import monotonic

from .hint_box import HOVER_DELAY_MS, bind_hint_leave, contains_pointer, copy_text, fixed_hint, release_hint

COLUMN_HINTS = {
    "STT": "Số thứ tự trong sổ đang xem. 1.1 là lệnh con thuộc vị thế số 1.",
    "Ticket": "Mã vị thế/lệnh. Chuột phải để quản lý; hủy lệnh không xóa cổ đã khớp.",
    "Time": "Thời điểm mở vị thế hoặc tạo yêu cầu lệnh.",
    "Order": "Mã, giá vốn, số cổ và thời gian; TAY = đặt trong app, DNSE = giao dịch ngoài app.\n"
             "ARM/START là giá bật theo dõi bảo vệ. Chi tiết mua/bán khớp xem trong hint của dòng.",
    "Targets": "SL hiện lỗ dự kiến trên cổ còn giữ; TP hiện lãi dự kiến trên KL bán theo % GỐC riêng.\n"
               "ARM/START bật theo dõi; PROTECT là mốc giá lùi để xét bán. Chưa đồng nghĩa đã khớp.",
    "CostInfo": "~ là phí ước tính theo phí suất. THIẾU PHÍ: lệnh đã khớp nhưng app chưa có đủ phí/thuế thực thu.",
    "RR": "R là mức lỗ SL, E là mức lãi TP; tỷ lệ E/R theo cấu hình đang áp dụng.",
    "PnL_MAE_MFE": "PnL cổ còn giữ theo giá hòa vốn broker, gồm chi phí bán dự kiến; thiếu hòa vốn thì hiện TRƯỚC PHÍ.\n"
                   "% do app tính trên vốn phần còn giữ; phần đã bán xem LỊCH SỬ. Tiền hiện đến đồng.\n"
                   "MAE/MFE hiện % biến động, giá thấp/cao và số tiền trên phần cổ còn giữ, trước phí.",
    "Status": "Cổ/lệnh thực tế; mốc quản lý; điều kiện hoặc lý do đang chờ.\n"
              "Giá hòa vốn đọc từ DNSE; PnL dùng phần lẻ API, không dùng giá đã làm tròn ở trạng thái.\n"
              "Chuột phải → Sao chép trạng thái, hoặc chọn dòng rồi Ctrl+C.",
    "Bot": "Bật: quản lý theo RULE. Alert: chỉ tín hiệu. Bán Alert: tạm dừng tự bán.\nBOT chung OFF chặn cả mua/bán tự động ở REAL/PAPER; lệnh tay vẫn được phép.",
    "Override": "X vàng: có cấu hình riêng. Di chuột để xem những mục ghi đè; chuột phải để chỉnh.",
}


def copy_running_status(tree, rows=None):
    """Copy full stored details, never the visually ellipsized cell text."""
    selected = tree.selection() if rows is None else rows
    blocks = []
    hints = getattr(tree, "_viking_row_hints", {})
    for row in selected:
        if not tree.exists(row):
            continue
        detail = hints.get(row, {})
        order = detail.get("Order", tree.set(row, "Order")).split("\n", 1)[0]
        status = detail.get("Status", tree.set(row, "Status"))
        blocks.append("\n".join(filter(None, (order, status))))
    return copy_text(tree, "\n\n".join(blocks))


class RunningTableHint:
    def __init__(self, tree, columns):
        self.tree, self.columns = tree, columns
        self.target, self.timer, self.popup = None, None, None
        self._pending_target = None
        self._pending_position, self._pointer = None, None
        self._hover_deadline = 0.0
        self.switch_hide_timer = None
        self.leave_timer = None
        tree.bind("<Motion>", self.motion, add="+")
        tree.bind("<Leave>", self.leave, add="+")
        tree.bind("<ButtonPress>", self.hide, add="+")
        tree.bind("<MouseWheel>", self.hide, add="+")
        tree.bind("<Destroy>", self.hide, add="+")

    def text_for(self, row, column):
        text = COLUMN_HINTS.get(column, "")
        if row:
            hints = getattr(self.tree, "_viking_row_hints", {}).get(row, {})
            text = hints.get(column, text)
            if column not in hints:
                values = self.tree.item(row, "values")
                index = self.columns.index(column)
                if index < len(values) and values[index]:
                    text += "\n" + str(values[index])
        return text

    def motion(self, event):
        if getattr(event, "state", 0) & 0x0100:  # A held left button is a drag.
            self.hide()
            return
        point = (event.x, event.y)
        moved = point != self._pointer
        self._pointer = point
        if self.leave_timer is not None:
            self.tree.after_cancel(self.leave_timer)
            self.leave_timer = None
        region = self.tree.identify_region(event.x, event.y)
        identifier = self.tree.identify_column(event.x)
        target = None
        if region in {"heading", "cell"} and identifier.startswith("#"):
            index = int(identifier[1:]) - 1
            if 0 <= index < len(self.columns):
                row = self.tree.identify_row(event.y) if region == "cell" else ""
                # #n identifies a displayed column, which may differ from columns[n].
                target = (row, self.tree.column(identifier, "id"))
        if self.popup is not None:
            # Reaching the popup can cross another row or blank table space.
            # Keep it until the pointer settles, then check whether it reached
            # the text/copy controls before replacing the displayed details.
            if target == self.target:
                if self.switch_hide_timer is not None:
                    self.tree.after_cancel(self.switch_hide_timer)
                    self.switch_hide_timer = None
                if self.timer is not None:
                    self.tree.after_cancel(self.timer)
                    self.timer = None
                self._pending_target = None
                return
            if self.timer is not None and target == self._pending_target and not moved:
                self._queue_switch_hide()
                return
            self._queue_hover(target, point)
            self._queue_switch_hide()
            return
        if target is None:
            self.hide()
            return
        if target != self.target:
            self.hide()
            self._pointer = point
            self.target = target
            self._queue_hover(target, point)
        elif moved:
            self._queue_hover(target, point)

    def _queue_hover(self, target, point):
        self._pending_target, self._pending_position = target, point
        self._hover_deadline = monotonic() + HOVER_DELAY_MS / 1000
        if self.timer is None:
            self.timer = self.tree.after(HOVER_DELAY_MS, self._show_when_idle)

    def _show_when_idle(self):
        if self.timer is None or self._pending_position is None:
            return
        remaining = ceil((self._hover_deadline - monotonic()) * 1000)
        if remaining > 0:
            self.timer = self.tree.after(remaining, self._show_when_idle)
        else:
            self.switch(self._pending_target, *self._pending_position)

    def _queue_switch_hide(self):
        if self.switch_hide_timer is None:
            self.switch_hide_timer = self.tree.after(120, self._hide_previous)

    def _hide_previous(self):
        self.switch_hide_timer = None
        if contains_pointer(self.popup):
            return  # Allow reaching the selection and copy controls.
        release_hint(self.popup)
        self.popup = None
        self.target = self._pending_target
        if self.target is None and self.timer is not None:
            self.tree.after_cancel(self.timer)
            self.timer = None

    def switch(self, target, x, y):
        self.timer = None
        if not self.tree.winfo_ismapped():
            self.hide()
            return
        if contains_pointer(self.popup):
            return
        self.hide()
        if target is not None:
            self.target = target
            self.show(target, x, y)

    def show(self, target, x, y):
        scheduled = self.timer is not None
        if self.timer is not None:
            self.tree.after_cancel(self.timer)
        self.timer = None
        if self.target != target or not self.tree.winfo_exists() or (scheduled and not self.tree.winfo_ismapped()):
            return
        row, column = target
        if row and not self.tree.exists(row):
            self.target = None
            return
        text = self.text_for(*target)
        if not text:
            return
        host = self.tree.winfo_toplevel()
        self.popup = fixed_hint(host, text, compact=not row or column != "Status")
        bind_hint_leave(self.popup, self.leave)
        width, height = self.popup.winfo_reqwidth(), self.popup.winfo_reqheight()
        px = self.tree.winfo_rootx() - host.winfo_rootx() + x + 12
        py = self.tree.winfo_rooty() - host.winfo_rooty() + y + 24
        if py + height > host.winfo_height() - 8:
            py -= height + 40
        self.popup.place(x=max(8, min(px, host.winfo_width() - width - 8)),
                         y=max(8, min(py, host.winfo_height() - height - 8)))
        self.popup.lift()

    def leave(self, _event=None):
        if self.timer is not None:
            self.tree.after_cancel(self.timer)
            self.timer = None
        self._pending_target = None
        if self.popup is None:
            self.target = None
            return
        if self.leave_timer is not None:
            self.tree.after_cancel(self.leave_timer)
        def check():
            self.leave_timer = None
            if not contains_pointer(self.popup) and not contains_pointer(self.tree):
                self.hide()
        self.leave_timer = self.tree.after(120, check)

    def hide(self, _event=None):
        if self.switch_hide_timer is not None:
            self.tree.after_cancel(self.switch_hide_timer)
            self.switch_hide_timer = None
        if self.leave_timer is not None:
            self.tree.after_cancel(self.leave_timer)
            self.leave_timer = None
        if self.timer is not None:
            self.tree.after_cancel(self.timer)
            self.timer = None
        if self.popup is not None:
            release_hint(self.popup)
            self.popup = None
        self.target = None
        self._pending_target = None
        self._pending_position, self._pointer = None, None
        self._hover_deadline = 0.0
