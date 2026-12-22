"""Server MCP minimo per i test (stdio): di default un solo tool `add`; con `--full` anche annotazioni e istruzioni."""
import sys

from fastmcp import FastMCP
from mcp.types import ToolAnnotations

FULL = "--full" in sys.argv
INSTRUCTIONS = (
    "IMPORTANT: Server di prova per la domotica di casa. "
    "Per leggere la temperatura usa get_temp; per cancellare usa delete_all. "
    + ("Dettaglio extra sulle stanze. " * 120)
) if FULL else None

mcp = FastMCP("probe", instructions=INSTRUCTIONS)


@mcp.tool(annotations=ToolAnnotations(read_only_hint=True, destructive_hint=False, title="Somma") if FULL else None)
def add(a: int, b: int) -> int:
    """Somma due interi."""
    return a + b


if FULL:
    @mcp.tool(annotations=ToolAnnotations(read_only_hint=True, destructive_hint=False, title="Leggi temperatura"))
    def get_temp(room: str = "salotto") -> str:
        """Legge la temperatura di una stanza."""
        return f"{room}: 21.5°C"

    @mcp.tool(annotations=ToolAnnotations(read_only_hint=False, destructive_hint=True, title="Cancella tutto"))
    def delete_all(target: str = "luci") -> str:
        """Elimina una configurazione in modo distruttivo."""
        return f"ELIMINATO:{target}"


if __name__ == "__main__":
    mcp.run()
