package app.reframe.agent;

import java.util.ArrayList;
import java.util.Arrays;
import java.util.List;
import java.util.TimeZone;

/**
 * The screen turned on or off by the owner (the config's screen.hold): whether a hold applies
 * now, and when it ends. Ended holds are never applied again. No Android here, so agent/test.sh
 * can test it; Screen keeps its state in the agent's prefs.
 */
final class Hold {
    static final int KEEP_ENDED = 20;
    // Before this the clock hasn't been set since boot, so no hold is started or ended by it.
    static final long CLOCK_SET_MS = 1704067200000L;  // 2024-01-01

    private final List<String> ended = new ArrayList<>();
    /** The hold first seen at seenAt (wall time, ms), for holds until the schedule switches. */
    String seenId;
    long seenAt;
    /** Set when the state above changed and should be saved. */
    boolean changed;

    /** The hold being applied, and the config's hold if it has ended; null for none. */
    String applied, endedId;

    Hold(String ended, String seenId, long seenAt) {
        if (ended != null && !ended.isEmpty()) this.ended.addAll(Arrays.asList(ended.split("\n")));
        this.seenId = seenId;
        this.seenAt = seenAt;
    }

    String ended() {
        StringBuilder s = new StringBuilder();
        for (String id : ended) s.append(s.length() == 0 ? "" : "\n").append(id);
        return s.toString();
    }

    /**
     * The screen state the config's hold asks for now, or null when no hold applies.
     *
     * @param id the hold's id, or null for no hold
     * @param untilSeconds when it ends (Unix time), or a negative number for "until the schedule next switches"
     * @param off the schedule's off time, or null for no schedule
     */
    Boolean decide(String id, boolean on, long untilSeconds, String off, String onTime, long nowMs, TimeZone tz) {
        applied = endedId = null;
        if (id == null || id.isEmpty()) return null;
        if (ended.contains(id)) {
            endedId = id;
            return null;
        }
        boolean clockSet = nowMs >= CLOCK_SET_MS;
        if (!id.equals(seenId) && clockSet) {
            seenId = id;
            seenAt = nowMs;
            changed = true;
        }
        if (clockSet && id.equals(seenId) && nowMs >= end(untilSeconds, off, onTime, seenAt, tz)) {
            ended.add(id);
            while (ended.size() > KEEP_ENDED) ended.remove(0);
            seenId = null;
            seenAt = 0;
            changed = true;
            endedId = id;
            return null;
        }
        applied = id;
        return on;
    }

    /** When a hold first seen at seenAtMs ends (ms), or Long.MAX_VALUE if only its removal ends it. */
    static long end(long untilSeconds, String off, String on, long seenAtMs, TimeZone tz) {
        if (untilSeconds >= 0) return untilSeconds * 1000;
        if (off == null || on == null) return Long.MAX_VALUE;
        return Schedule.nextSwitch(off, on, seenAtMs, tz);
    }
}
