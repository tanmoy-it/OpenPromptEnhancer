import os

# The package starts a background model prefetch at import time. Tests must
# never make real network calls, so disable it before any package import.
os.environ.setdefault("OPENPROMPTENHANCER_NO_PREFETCH", "1")
