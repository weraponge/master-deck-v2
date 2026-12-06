#!/bin/bash
set -e

cd "$(dirname "$0")"
export MASTERDECK_OPEN=1
exec "$(pwd)/dist/MasterDeck"
