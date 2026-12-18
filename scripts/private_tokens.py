"""Write newly issued development credentials without terminal disclosure."""

import json
import os
from pathlib import Path


def write_new_tokens(destination: Path, tokens: dict[str, str]) -> None:
    fd = os.open(destination, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as output:
            json.dump(tokens, output, indent=2)
            output.write("\n")
    except BaseException:
        destination.unlink(missing_ok=True)
        raise
