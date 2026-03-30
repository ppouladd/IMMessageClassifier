"""Interactive terminal browser for classified messages.

Layout:
┌─────────────────────────────────────────────────────────────┐
│  iMessage Classifier                                        │
├──────────────────┬──────────────────────────────────────────┤
│ Taxonomy Tree    │  Message List                            │
│                  │                                          │
│ ▶ Technical (42) │  Date        Sub-Bucket   Body excerpt   │
│   Political (18) │  2024-01-15  AI Models    Article on…   │
│   Personal  (31) │  …                                       │
│   …              ├──────────────────────────────────────────┤
│                  │  Message Detail                          │
│                  │  Body: …                                 │
│                  │  URLs: …                                 │
│                  │  Reasoning: …                            │
└──────────────────┴──────────────────────────────────────────┘
"""

from pathlib import Path
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.widgets import DataTable, Footer, Header, RichLog, Tree
from textual.widgets.tree import TreeNode


class BrowserApp(App):
    """iMessage Classifier browser."""

    CSS = """
    Tree {
        width: 28;
        border-right: solid $primary-darken-2;
        scrollbar-size: 1 1;
    }
    DataTable {
        height: 60%;
        border-bottom: solid $primary-darken-2;
    }
    RichLog {
        height: 40%;
        padding: 0 1;
    }
    """

    BINDINGS = [
        Binding("q", "quit", "Quit"),
        Binding("j", "cursor_down", "Down", show=False),
        Binding("k", "cursor_up", "Up", show=False),
    ]

    def __init__(self, db_path: Path):
        super().__init__()
        self._db_path = db_path
        self._db = None

    def compose(self) -> ComposeResult:
        yield Header(show_clock=True)
        with Horizontal():
            yield Tree("Taxonomy", id="tree")
            with Vertical():
                yield DataTable(id="messages")
                yield RichLog(id="detail", highlight=True, markup=True)
        yield Footer()

    def on_mount(self) -> None:
        from src.storage.db import MessageDB
        self._db = MessageDB(self._db_path)
        self._populate_tree()
        self._setup_table()

    def _populate_tree(self) -> None:
        tree = self.query_one("#tree", Tree)
        tree.root.expand()
        stats = self._db.stats()
        for top_level, subs in sorted(stats.items()):
            total = sum(subs.values())
            top_node = tree.root.add(f"{top_level} ({total})", data=("top", top_level))
            for sub, count in sorted(subs.items()):
                top_node.add_leaf(f"  {sub} ({count})", data=("sub", top_level, sub))

    def _setup_table(self) -> None:
        table = self.query_one("#messages", DataTable)
        table.cursor_type = "row"
        table.add_columns("Date", "Top Level", "Sub-Bucket", "Body")

    def on_tree_node_selected(self, event: Tree.NodeSelected) -> None:
        if event.node.data is None:
            return
        table = self.query_one("#messages", DataTable)
        table.clear()
        detail = self.query_one("#detail", RichLog)
        detail.clear()

        d = event.node.data
        if d[0] == "top":
            rows = self._db.messages_in_bucket(d[1])
        elif d[0] == "sub":
            rows = self._db.messages_in_bucket(d[1], d[2])
        else:
            return

        for row in rows:
            date = row["timestamp"][:10]
            body_preview = row["body"].replace("\n", " ")[:60]
            table.add_row(
                date,
                row["top_level"],
                row["sub_bucket"],
                body_preview,
                key=row["id"],
            )
            # Store full row data for detail view
            table._row_data = getattr(table, "_row_data", {})
            table._row_data[row["id"]] = row

    def on_data_table_row_selected(self, event: DataTable.RowSelected) -> None:
        table = self.query_one("#messages", DataTable)
        row_data = getattr(table, "_row_data", {}).get(event.row_key.value)
        if not row_data:
            return

        detail = self.query_one("#detail", RichLog)
        detail.clear()
        detail.write(f"[bold cyan]{row_data['timestamp']}[/bold cyan]  "
                     f"[green]{row_data['top_level']}[/green] → "
                     f"[yellow]{row_data['sub_bucket']}[/yellow]  "
                     f"confidence: {row_data['confidence']:.0%}")
        detail.write("")
        detail.write(f"[bold]Message:[/bold] {row_data['body']}")
        if row_data["urls"]:
            detail.write("")
            for url in row_data["urls"]:
                detail.write(f"[bold]URL:[/bold] [link={url}]{url}[/link]")
        detail.write("")
        detail.write(f"[bold]Reasoning:[/bold] {row_data['reasoning']}")

    def on_unmount(self) -> None:
        if self._db:
            self._db.close()


def run_browser(db_path: Path) -> None:
    app = BrowserApp(db_path)
    app.run()
