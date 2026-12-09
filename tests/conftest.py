import os

# Pytest must never touch the network: no live overlay, no global catalogue
# refresh, no on-demand snapshot fetches unless a test enables them itself.
os.environ["OVERLOOK_LIVE"] = "0"
os.environ["OVERLOOK_GLOBAL_CATALOG"] = "0"
os.environ["OVERLOOK_SNAPSHOT_FETCH"] = "0"
