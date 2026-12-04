#!/bin/sh
# One command: fetch, score, describe, group, evaluate, rank, build the page, verify.
cd "$(dirname "$0")" && exec python3 -m researcher run
