#!/usr/bin/env sh
# Convert every PDF in in/ to a readable book in out/, then move each source to done/.
cd "$(dirname "$0")" || exit 1
rpdf inbox "$@"
