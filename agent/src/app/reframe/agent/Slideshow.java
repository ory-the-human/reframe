package app.reframe.agent;

import java.util.ArrayList;
import java.util.List;

/**
 * The owner's slideshow control, between the server and the page: the pause from the config,
 * the nexts and previouses from report replies (each handed to the page once), and what the
 * page says is on screen, for the report. No Android here, so agent/test.sh can test it.
 */
final class Slideshow {
    static final long ACTION_MS = 30 * 1000;  // one the page hasn't fetched by then is dropped
    static final int KEEP_IDS = 50;
    // Before this the clock hasn't been set since boot.
    static final long CLOCK_SET_S = 1704067200L;  // 2024-01-01
    static final long FOLLOW_MS = 15 * 1000;  // after a next or previous, how long the new item makes a check-in

    /** The owner's pause, from the config. */
    volatile boolean paused;

    private final List<String[]> actions = new ArrayList<>();  // {id, action, received at (elapsedRealtime)}
    private final List<String> seen = new ArrayList<>();
    private String showingId, kind;
    private long since;
    private Boolean pagePaused;
    // The item that came on screen after the owner's last next or previous: only that one
    // makes the agent check in. Others wait for the minute's report.
    private String followed;
    private long followUntil;

    /** A next or previous from the server; one already seen, or of another kind, is ignored. Times here are elapsedRealtime. */
    synchronized void add(String id, String action, long nowMs) {
        if (id == null || id.isEmpty() || seen.contains(id)) return;
        if (!"next".equals(action) && !"previous".equals(action)) return;
        seen.add(id);
        while (seen.size() > KEEP_IDS) seen.remove(0);
        actions.add(new String[]{id, action, Long.toString(nowMs)});
    }

    /** The actions for the page, oldest first, each once; old ones are dropped. */
    synchronized List<String[]> take(long nowMs) {
        List<String[]> out = new ArrayList<>();
        for (String[] a : actions) {
            if (nowMs - Long.parseLong(a[2]) < ACTION_MS) out.add(new String[]{a[0], a[1]});
        }
        actions.clear();
        if (!out.isEmpty()) followUntil = nowMs + FOLLOW_MS;
        return out;
    }

    /**
     * What the page shows (id null for nothing) and whether it's paused. `sinceS` is when it
     * came on screen (Unix time); kept for the same id, and the agent's own time if it's unset.
     */
    synchronized void page(String id, String kind, long sinceS, boolean paused, long nowMs, long uptimeMs) {
        pagePaused = paused;
        if (id == null || id.isEmpty() || (!"photo".equals(kind) && !"video".equals(kind))) {
            showingId = this.kind = null;
            since = 0;
            return;
        }
        if (id.equals(showingId) && kind.equals(this.kind)) return;
        // followUntil is on the uptime clock, like take()'s; nowMs is the wall clock, for `since`.
        if (uptimeMs < followUntil) {
            followed = id;
            followUntil = 0;
        }
        showingId = id;
        this.kind = kind;
        since = sinceS >= CLOCK_SET_S ? sinceS : nowMs / 1000;
    }

    synchronized String showingId() {
        return showingId;
    }

    synchronized String kind() {
        return kind;
    }

    synchronized long since() {
        return since;
    }

    /** The page's pause, or null before it has said. */
    synchronized Boolean pagePaused() {
        return pagePaused;
    }

    /**
     * What should make the agent check in when it changes: the page's pause, and the item the
     * owner moved to. A photo changing by itself doesn't: the minute's report carries it.
     */
    synchronized String state() {
        return pagePaused + " " + followed;
    }
}
