#!/bin/sh
# Tests the agent's logic that needs no Android (Schedule, Hold) with a plain JDK.
set -eu
cd "$(dirname "$0")"
OUT=build/test
rm -rf "$OUT" && mkdir -p "$OUT"
javac --release 8 -Xlint:-options -d "$OUT" src/app/reframe/agent/Schedule.java src/app/reframe/agent/Hold.java test/app/reframe/agent/*.java
java -cp "$OUT" app.reframe.agent.HoldTest
