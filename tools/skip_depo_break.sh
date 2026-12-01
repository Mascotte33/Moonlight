#!/bin/sh
# Skip the running depot break, or the next one when none runs.
touch "$(dirname "$0")/../scripts/skip_depo_break"
