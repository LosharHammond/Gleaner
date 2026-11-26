#!/bin/bash
# macOS: double-click to start Gleaner.
cd "$(dirname "$0")" && exec python3 -m gleaner "$@"
