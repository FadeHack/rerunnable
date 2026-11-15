import json
from datetime import datetime

from timestamp_fixture import mean

xs = [1.0, 2.0, 3.0, 4.0]
now = datetime.now().isoformat()
with open("summary.json", "w") as f:
    json.dump({"created": now, "n": len(xs), "mean": mean(xs)}, f, indent=2)
with open("run.log", "w") as f:
    f.write(f"{now} computed mean of {len(xs)} values\n")
