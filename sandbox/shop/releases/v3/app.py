import os

from shoplib import create_app

# v3 is a harmless release (copy tweaks only). It exists so a deploy can land right before an
# unrelated outage, and Batman must not blame it.
app = create_app("v3", payments_timeout_s=float(os.environ.get("PAYMENTS_TIMEOUT_MS", "2000")) / 1000)
