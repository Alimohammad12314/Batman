import os

from shoplib import create_app

app = create_app("v1", payments_timeout_s=float(os.environ.get("PAYMENTS_TIMEOUT_MS", "2000")) / 1000)
