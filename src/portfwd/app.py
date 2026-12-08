"""The Textual UI."""

from __future__ import annotations

from dataclasses import replace

from rich.text import Text
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, VerticalScroll
from textual.screen import ModalScreen
from textual.suggester import SuggestFromList
from textual.widgets import Button, Checkbox, DataTable, Footer, Header, Input, Label, Static

from .core import Forward, ForwardError, Manager, parse_ports, ssh_hosts

STATES = {
    "up": ("● up", "bold green"),
    "starting": ("◐ starting", "yellow"),
    "stopped": ("○ stopped", "dim"),
    "exited": ("✖ exited", "bold red"),
}

COLUMNS = [
    ("state", "Status"),
    ("name", "Name"),
    ("host", "Host"),
    ("listen", "Listens on"),
    ("target", "Forwards to"),
    ("pid", "PID"),
    ("note", "Note"),
]

CSS = """
ForwardForm, ConfirmScreen { align: center middle; }
#dialog {
    width: 76; height: auto; max-height: 90%;
    border: thick $primary; background: $surface; padding: 1 2;
}
#dialog .title { text-style: bold; margin-bottom: 1; }
#dialog .hint { color: $text 60%; }
#dialog Input { margin-bottom: 1; }
#error { color: $error; }
#buttons { height: auto; align-horizontal: right; margin-top: 1; }
#buttons Button { margin-left: 1; }
#table { height: 1fr; }
#empty { padding: 1 2; color: $text 60%; }
#log { height: 10; border-top: solid $primary; padding: 0 1; }
"""


class ForwardForm(ModalScreen[tuple[list[Forward], bool] | None]):
    """Add one or more forwards, or edit one."""

    BINDINGS = [Binding("escape", "cancel", "Cancel")]

    def __init__(self, hosts: list[str], forward: Forward | None = None) -> None:
        super().__init__()
        self.hosts = hosts
        self.forward = forward

    def compose(self) -> ComposeResult:
        f = self.forward
        ports = ""
        if f:
            ports = str(f.local_port) if f.local_port == f.remote_port else f"{f.local_port}:{f.remote_port}"
        with VerticalScroll(id="dialog"):
            yield Label("Edit forward" if f else "New forward", classes="title")
            yield Label("Host  [dim](an alias from ~/.ssh/config, or user@host)[/]")
            yield Input(
                value=f.host if f else "",
                placeholder=self.hosts[0] if self.hosts else "compute1",
                suggester=SuggestFromList(self.hosts, case_sensitive=False),
                id="host",
            )
            yield Label(
                "Port  [dim](8888 forwards to the same port; 8080:80 is local:remote)[/]"
                if f
                else "Ports  [dim](8888, 8889 8240; 8080:80 is local:remote)[/]"
            )
            yield Input(value=ports, placeholder="8888, 8889, 8240", id="ports")
            yield Label("Target host  [dim](resolved on the far side; usually localhost)[/]")
            yield Input(value=f.target_host if f else "localhost", id="target")
            yield Label("Name  [dim](optional)[/]")
            yield Input(value=f.name if f else "", placeholder="jupyter", id="name")
            yield Checkbox(
                "Reverse (-R): open the port on the remote, pointing back here",
                value=f.reverse if f else False,
                id="reverse",
            )
            if not f:
                yield Checkbox("Start now", value=True, id="start")
            yield Label("", id="error")
            with Horizontal(id="buttons"):
                yield Button("Save", variant="primary", id="save")
                yield Button("Cancel", id="cancel")

    def _value(self, wid: str) -> str:
        return self.query_one(f"#{wid}", Input).value.strip()

    def _submit(self) -> None:
        host = self._value("host")
        try:
            if not host:
                raise ForwardError("enter a host")
            pairs = parse_ports(self._value("ports"))
            if self.forward and len(pairs) != 1:
                raise ForwardError("an edit changes one forward: enter a single port")
        except ForwardError as e:
            self.query_one("#error", Label).update(str(e))
            return
        fields = dict(
            host=host,
            target_host=self._value("target") or "localhost",
            name=self._value("name"),
            reverse=self.query_one("#reverse", Checkbox).value,
        )
        if self.forward:
            (local, remote), = pairs
            self.dismiss(([replace(self.forward, local_port=local, remote_port=remote, **fields)], False))
        else:
            start = self.query_one("#start", Checkbox).value
            self.dismiss(([Forward(local_port=lp, remote_port=rp, **fields) for lp, rp in pairs], start))

    def on_input_submitted(self) -> None:
        self._submit()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "save":
            self._submit()
        else:
            self.dismiss(None)

    def action_cancel(self) -> None:
        self.dismiss(None)


class ConfirmScreen(ModalScreen[bool]):
    BINDINGS = [
        Binding("y", "answer(True)", "Yes"),
        Binding("n,escape", "answer(False)", "No"),
    ]

    def __init__(self, message: str) -> None:
        super().__init__()
        self.message = message

    def compose(self) -> ComposeResult:
        with VerticalScroll(id="dialog"):
            yield Label(self.message)
            with Horizontal(id="buttons"):
                yield Button("Delete", variant="error", id="yes")
                yield Button("Cancel", id="no")

    def on_button_pressed(self, event: Button.Pressed) -> None:
        self.dismiss(event.button.id == "yes")

    def action_answer(self, yes: bool) -> None:
        self.dismiss(yes)


class PortfwdApp(App):
    TITLE = "portfwd"
    SUB_TITLE = "tunnels keep running after you quit"
    CSS = CSS
    BINDINGS = [
        Binding("a", "add", "Add"),
        Binding("space", "toggle", "Start/stop"),
        Binding("r", "restart", "Restart"),
        Binding("e", "edit", "Edit"),
        Binding("d", "delete", "Delete"),
        Binding("s", "start_all", "Start all"),
        Binding("x", "stop_all", "Stop all"),
        Binding("l", "toggle_log", "Log"),
        Binding("q", "quit", "Quit"),
    ]

    def __init__(self, manager: Manager | None = None) -> None:
        super().__init__()
        self.manager = manager or Manager()
        self.hosts: list[str] = []
        self._ids: list[str] = []

    def compose(self) -> ComposeResult:
        yield Header()
        yield DataTable(id="table", cursor_type="row", zebra_stripes=True)
        yield Static("No forwards yet. Press [b]a[/] to add one.", id="empty")
        yield Static(id="log")
        yield Footer()

    def on_mount(self) -> None:
        self.hosts = ssh_hosts()
        table = self.query_one(DataTable)
        for key, label in COLUMNS:
            table.add_column(label, key=key)
        self.query_one("#log").display = False
        self.refresh_table()
        self.set_interval(1.0, self.refresh_table)
        table.focus()

    # table -------------------------------------------------------------

    def _row(self, f: Forward) -> list:
        st = self.manager.status(f.id)
        label, style = STATES[st.state]
        return [
            Text(label, style=style),
            f.name,
            f.host,
            f.listen,
            f.target,
            str(st.pid or ""),
            Text(st.detail, style="red"),
        ]

    def refresh_table(self) -> None:
        try:
            self.manager.reload()
        except ForwardError as e:
            self.notify(str(e), severity="error")
            return
        table = self.query_one(DataTable)
        ids = [f.id for f in self.manager.forwards]
        if ids != self._ids:
            row = table.cursor_row
            table.clear()
            for f in self.manager.forwards:
                table.add_row(*self._row(f), key=f.id)
            if ids:
                table.move_cursor(row=min(max(row, 0), len(ids) - 1))
            self._ids = ids
        else:
            for f in self.manager.forwards:
                for (col, _), value in zip(COLUMNS, self._row(f)):
                    table.update_cell(f.id, col, value)
        self.query_one("#empty").display = not ids
        self._update_log()

    def _selected(self) -> Forward | None:
        table = self.query_one(DataTable)
        if not self._ids or table.cursor_row < 0:
            return None
        return self.manager.get(self._ids[min(table.cursor_row, len(self._ids) - 1)])

    def _update_log(self) -> None:
        log = self.query_one("#log", Static)
        if not log.display:
            return
        f = self._selected()
        if f is None:
            log.update("")
            return
        lines = self.manager.log_tail(f.id) or ["(no log yet)"]
        text = Text(f"{f.label}: {self.manager.log_path(f.id)}\n", style="bold")
        text.append("\n".join(lines), style="dim")
        log.update(text)

    def on_data_table_row_highlighted(self) -> None:
        self._update_log()

    def _run(self, fn, *args) -> bool:
        try:
            fn(*args)
            return True
        except ForwardError as e:
            self.notify(str(e), severity="error")
            return False

    # actions -----------------------------------------------------------

    def action_add(self) -> None:
        def done(result: tuple[list[Forward], bool] | None) -> None:
            if not result:
                return
            forwards, start = result
            for f in forwards:
                if self._run(self.manager.add, f) and start:
                    self._run(self.manager.start, f.id)
            self.refresh_table()

        self.push_screen(ForwardForm(self.hosts), done)

    def action_edit(self) -> None:
        if (f := self._selected()) is None:
            return

        def done(result: tuple[list[Forward], bool] | None) -> None:
            if result:
                self._run(self.manager.update, result[0][0])
                self.refresh_table()

        self.push_screen(ForwardForm(self.hosts, f), done)

    def action_toggle(self) -> None:
        if (f := self._selected()) is None:
            return
        if self.manager.is_running(f.id):
            self._run(self.manager.stop, f.id)
        else:
            self._run(self.manager.start, f.id)
        self.refresh_table()

    def action_restart(self) -> None:
        if (f := self._selected()) is None:
            return
        self._run(self.manager.stop, f.id)
        self._run(self.manager.start, f.id)
        self.refresh_table()

    def action_delete(self) -> None:
        if (f := self._selected()) is None:
            return

        def done(yes: bool | None) -> None:
            if yes:
                self._run(self.manager.remove, f.id)
                self.refresh_table()

        self.push_screen(ConfirmScreen(f"Delete {f.label}? Its tunnel will be stopped."), done)

    def action_start_all(self) -> None:
        for err in self.manager.start_all():
            self.notify(err, severity="error")
        self.refresh_table()

    def action_stop_all(self) -> None:
        self.manager.stop_all()
        self.refresh_table()

    def action_toggle_log(self) -> None:
        log = self.query_one("#log")
        log.display = not log.display
        self._update_log()


def run() -> None:
    PortfwdApp().run()
