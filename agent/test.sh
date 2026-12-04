#!/bin/sh
# Tests the agent's logic that needs no Android (Schedule, Hold, ScreenRules, Slideshow) with a plain JDK.
set -eu
cd "$(dirname "$0")"
OUT=build/test
rm -rf "$OUT" && mkdir -p "$OUT"
javac --release 8 -Xlint:-options -d "$OUT" src/app/reframe/agent/Schedule.java src/app/reframe/agent/Hold.java src/app/reframe/agent/ScreenRules.java src/app/reframe/agent/Slideshow.java test/app/reframe/agent/*.java
java -cp "$OUT" app.reframe.agent.HoldTest
java -cp "$OUT" app.reframe.agent.ScreenRulesTest
java -cp "$OUT" app.reframe.agent.SlideshowTest
