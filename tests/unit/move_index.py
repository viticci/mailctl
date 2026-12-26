"""Mail's index as the check after a move sees it, for the fake hosts.

`mailctl.writes` reads where a message is filed before and after a move
(`info ID --also=ID...`). This answers that read: one row in INBOX before the
move, one row in the destination after it, as Mail's own index does.
"""

from __future__ import annotations


class MoveIndex:
    def __init__(self) -> None:
        self.moved: dict[str, dict] = {}
        self.lost = False  # True: a moved message is in no mailbox, as in issue #4.

    def is_mine(self, argv) -> bool:
        return argv[0] == "info" and any(item.startswith("--also=") for item in argv)

    def answer(self, argv) -> dict:
        references = [argv[1], *(item.removeprefix("--also=") for item in argv[2:])]
        return {"status": "ok", "references": [{"reference": ref, "rows": self._rows(ref.removeprefix("mid:"))} for ref in references]}

    def _rows(self, header: str) -> list[dict]:
        target = self.moved.get(header)
        if target is None:
            return [row(11, "SOURCE", "INBOX")]
        return [] if self.lost else [row(900, target.get("accountId"), target["destination"])]

    def event(self, request) -> None:
        if request["verb"] in {"archive", "move"}:
            self.moved.update({target["messageId"]: target for target in request["targets"]})


def row(ident: int, account, path: str, scheme: str = "imap") -> dict:
    """One row as `info --all` and `--also` list it."""
    return {
        "id": ident,
        "mailbox": {"id": ident, "account": account, "name": path.rsplit("/", 1)[-1], "url": f"{scheme}://{account}/{path}"},
        "labels": [],
        "deleted": False,
    }
