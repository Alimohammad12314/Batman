"""Start whichever release /deploy/state.json says is current, with /deploy/config/current.env."""
import json
import os
import re

with open("/deploy/state.json") as f:
    release = json.load(f)["current"]
if not re.fullmatch(r"v\d+", release):
    raise SystemExit(f"refusing to start unknown release {release!r}")

with open("/deploy/config/current.env") as f:
    for line in f:
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            key, value = line.split("=", 1)
            os.environ[key] = value

print(f"starting release {release}", flush=True)
os.execvp("uvicorn", ["uvicorn", f"releases.{release}.app:app", "--host", "0.0.0.0", "--port", "8000"])
