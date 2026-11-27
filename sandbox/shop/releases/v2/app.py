import os

from shoplib import create_app

# v2 "tidies config loading": the timeout must now be set explicitly. Nobody added it to the
# config, so this release crashes on boot with KeyError. That is the bad deploy.
app = create_app("v2", payments_timeout_s=int(os.environ["PAYMENTS_TIMEOUT_MS"]) / 1000)
