#!/bin/sh
# Linux / macOS: start Gleaner.
cd "$(dirname "$0")" && exec python3 -m gleaner "$@"
