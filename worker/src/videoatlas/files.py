import json
import os
import time
import uuid
from pathlib import Path


def atomic_json(path: Path, value):
    temporary = path.with_name(path.name + "." + uuid.uuid4().hex + ".tmp")
    try:
        temporary.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")
        delays = (0.01, 0.02, 0.04, 0.08, 0.16, 0.25, 0.25)
        for attempt in range(len(delays) + 1):
            try:
                os.replace(temporary, path)
                break
            except PermissionError as error:
                # Windows readers/antivirus may temporarily deny replacement.
                # Keep the old checkpoint intact; never truncate it as fallback.
                if getattr(error, "winerror", None) not in {5, 32, 33} or attempt == len(delays):
                    raise
                time.sleep(delays[attempt])
    finally:
        temporary.unlink(missing_ok=True)
