"""Nonmodal running-table menu; Windows native Menu.post holds the Tk caller."""
import tkinter as tk


class RunningContextMenu(tk.Frame):
    """The small Menu API used by running positions, with no native modal loop."""

    def __init__(self, master, *, scale=1.0):
        super().__init__(master, bg="#CBD5E1", borderwidth=1, relief="solid", takefocus=True)
        self._entries = []
        self._active_index = -1
        self._previous_focus = None
        self._focus_check = None
        self._scale = scale
        self._outside_binding = master.bind("<ButtonPress-1>", self._outside_click, add="+")
        self._right_binding = master.bind("<ButtonPress-3>", self._outside_click, add="+")
        self._focus_binding = master.bind("<FocusOut>", self._focus_out, add="+")
        self.bind("<Escape>", lambda _event: self.unpost() or "break")
        self.bind("<Up>", lambda _event: self._step(-1))
        self.bind("<Down>", lambda _event: self._step(1))
        self.bind("<Return>", lambda _event: self.invoke(self._active_index) or "break")
        self.bind("<space>", lambda _event: self.invoke(self._active_index) or "break")

    def add_command(self, *, label, command=None, state="normal", image=None, compound="left"):
        index = len(self._entries)
        button = tk.Button(
            self, text=label, image=image, compound=compound, anchor="w", state=state,
            font=("Segoe UI", -max(1, round(14 * self._scale))),
            bg="#F1F5F9", fg="#172B4D", activebackground="#1D4ED8", activeforeground="#FFFFFF",
            disabledforeground="#7C8592", relief="flat", borderwidth=0, highlightthickness=0,
            padx=round(10 * self._scale), pady=round(6 * self._scale), takefocus=False,
            command=lambda: self.invoke(index),
        )
        button.pack(fill="x")
        button.bind("<Enter>", lambda _event: self._activate(index))
        self._entries.append((button, command))

    def delete(self, first, last=None):
        self.unpost()
        for button, _command in self._entries:
            button.destroy()
        self._entries.clear()
        self._active_index = -1

    def index(self, index):
        if index == "end":
            return len(self._entries) - 1 if self._entries else None
        return int(index)

    def entrycget(self, index, option):
        return self._entries[self.index(index)][0].cget("text" if option == "label" else option)

    def invoke(self, index):
        index = self.index(index)
        if index is None or not 0 <= index < len(self._entries):
            return
        button, command = self._entries[index]
        if str(button.cget("state")) == "disabled":
            return
        # Dismiss before opening a position dialog or changing clipboard focus.
        self.unpost()
        if command is not None:
            return command()

    def post(self, x, y):
        self._previous_focus = self.focus_get()
        # Child requests are available before the packer's next idle pass.
        # Do not call update/update_idletasks from a right-click callback.
        width = max((button.winfo_reqwidth() for button, _command in self._entries), default=1) + 2
        height = sum(button.winfo_reqheight() for button, _command in self._entries) + 2
        x = min(max(2, x - self.master.winfo_rootx()), max(2, self.master.winfo_width() - width - 2))
        y = min(max(2, y - self.master.winfo_rooty()), max(2, self.master.winfo_height() - height - 2))
        self.place(x=x, y=y, width=width, height=height)
        self.lift()
        self.focus_set()
        self._active_index = -1
        self._step(1)

    def unpost(self):
        self.place_forget()
        focus = self.focus_get()
        previous, self._previous_focus = self._previous_focus, None
        if self._contains(focus):
            target = previous if previous is not None and previous.winfo_exists() else self.master
            target.focus_set()

    def _activate(self, index):
        if str(self._entries[index][0].cget("state")) == "disabled":
            return
        self._active_index = index
        for offset, (button, _command) in enumerate(self._entries):
            button.configure(bg="#1D4ED8" if offset == index else "#F1F5F9")

    def _step(self, direction):
        for offset in range(1, len(self._entries) + 1):
            index = (self._active_index + direction * offset) % len(self._entries)
            if str(self._entries[index][0].cget("state")) != "disabled":
                self._activate(index)
                break
        return "break"

    def _contains(self, widget):
        while widget is not None:
            if widget is self:
                return True
            widget = getattr(widget, "master", None)
        return False

    def _outside_click(self, event):
        if self.winfo_ismapped() and not self._contains(event.widget):
            self.unpost()

    def _focus_out(self, _event):
        if self._focus_check is not None:
            return
        def dismiss_if_outside():
            self._focus_check = None
            if self.winfo_exists() and self.winfo_ismapped() and not self._contains(self.focus_get()):
                self.unpost()
        self._focus_check = self.after_idle(dismiss_if_outside)

    def destroy(self):
        if self._focus_check is not None:
            self.after_cancel(self._focus_check)
        self.master.unbind("<ButtonPress-1>", self._outside_binding)
        self.master.unbind("<ButtonPress-3>", self._right_binding)
        self.master.unbind("<FocusOut>", self._focus_binding)
        super().destroy()
