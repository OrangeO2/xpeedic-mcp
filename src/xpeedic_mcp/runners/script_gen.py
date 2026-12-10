from pathlib import Path
from typing import Literal

Host = Literal["XDS", "XEDS"]


def script_text(
    host: Host, project: Path, parameters: dict[str, float], replay: Path | None
) -> str:
    return (
        f'"""Run this Python 3.8 template inside the {host} automation host."""\n'
        "from pathlib import Path\n\n"
        f"PROJECT_PATH = Path({str(project)!r})\n"
        f"PARAMETERS = {parameters!r}\n"
        f"RECORDING = {str(replay) if replay else None!r}\n\n"
        "def replay():\n"
        "    if RECORDING is None:\n"
        "        return\n"
        "    recording = Path(RECORDING)\n"
        "    code = compile(recording.read_bytes(), str(recording), 'exec')\n"
        "    exec(code, globals(), globals())\n\n"
        "replay()\n"
    )
