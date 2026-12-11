"""Constants for the Baby Daybook integration."""

from datetime import timedelta

DOMAIN = "babydaybook"

CONF_REFRESH_TOKEN = "refresh_token"

# Every baby's records are loaded once, in full. After that every poll asks
# only for records changed since the last one, which normally returns nothing.
# A full reload runs rarely as a safety net; if the cloud refuses the
# incremental query, full reloads are all there is and run more often.
POLL_INTERVAL = timedelta(seconds=30)
FULL_REFRESH_INTERVAL = timedelta(hours=24)
FULL_REFRESH_INTERVAL_WITHOUT_DELTA = timedelta(minutes=15)

# "Woke up at ..." may move the end of an already finished sleep, but only by
# this much, so a slip of the tongue cannot stretch yesterday's sleep to today.
MAX_END_CORRECTION = timedelta(hours=3)

OUTCOME_LOGGED = "logged"
OUTCOME_STARTED = "started"
OUTCOME_STOPPED = "stopped"
OUTCOME_SWITCHED = "switched"
OUTCOME_CORRECTED = "corrected"
OUTCOME_DELETED = "deleted"
OUTCOME_UNCHANGED = "unchanged"

MAX_BOTTLE_ML = 500
