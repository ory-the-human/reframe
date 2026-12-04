package app.reframe.agent;

import android.content.ContentResolver;
import android.content.SharedPreferences;
import android.os.PowerManager;
import android.provider.Settings;
import android.util.Log;

import org.json.JSONObject;

import java.util.TimeZone;

/**
 * Switches the screen as ScreenRules decides, from the config's screen settings and the
 * owner's hold, and sets the brightness the config asks for.
 */
final class Screen {
    static final long OWN_ACTION_MS = 5 * 1000;
    static final long BRIGHTNESS_RETRY_MS = 60 * 1000;

    private final PowerManager power;
    private final SharedPreferences prefs;
    private final Hold hold;
    private final ScreenRules rules = new ScreenRules();

    float lux = Float.NaN;
    long luxAt;
    private long ownActionUntil;
    private long brightnessRetryAt;
    static final long PANEL_BRIGHTNESS_MS = 2 * 60 * 1000;
    // Set on the frame's own panel and not yet in the config: the config's older value waits.
    private Integer panelBrightness;
    private long panelBrightnessUntil;
    ContentResolver resolver;
    private long ownBrightnessAt;
    volatile String why = "on";
    /** For the report: the hold being applied, and the config's hold if it has ended, or null. */
    volatile String holdId, holdEnded;

    Screen(PowerManager power, SharedPreferences prefs) {
        this.power = power;
        this.prefs = prefs;
        hold = new Hold(prefs.getString("holds_ended", null), prefs.getString("hold_seen", null), prefs.getLong("hold_seen_at", 0));
    }

    void onLight(float value, long now) {
        lux = value;
        luxAt = now;
    }

    /** The screen came on. If we didn't do it, someone touched it or pressed a button. */
    void onScreenOn(long now) {
        if (now > ownActionUntil) {
            rules.touched(now);
            Log.i(AgentService.TAG, "screen turned on on the frame; keeping it on for 5 minutes");
        }
    }

    boolean isOn() {
        return power.isInteractive();
    }

    /** Called about once a second. */
    void tick(JSONObject screen, long now) {
        boolean follow = screen == null || screen.optBoolean("follow_schedule", true);
        JSONObject schedule = screen == null || !follow ? null : screen.optJSONObject("schedule");
        boolean offHours = schedule != null && Schedule.inOffHours(schedule.optString("off"), schedule.optString("on"),
                System.currentTimeMillis(), TimeZone.getDefault());
        double darkLux = screen != null && screen.optBoolean("dark", false) ? screen.optDouble("dark_lux", 5) : Double.NaN;
        long darkMs = screen == null ? 30000 : screen.optLong("dark_seconds", 30) * 1000;

        Boolean wanted = rules.decide(follow, held(screen, schedule), offHours, lux, darkLux, darkMs, now);
        why = rules.why;
        if (wanted != null) {
            Log.i(AgentService.TAG, "screen should be " + (wanted ? "on" : "off") + " (" + why + ")");
            set(wanted, now);
        }
        brightness(screen, now);
    }

    /**
     * The state the config's hold asks for, or null. `schedule` is null while not following it,
     * so a hold until the schedule switches then lasts until it's released.
     */
    private Boolean held(JSONObject screen, JSONObject schedule) {
        JSONObject h = screen == null ? null : screen.optJSONObject("hold");
        String before = holdId;
        Boolean held = hold.decide(h == null ? null : h.optString("id", null), h != null && h.optBoolean("on"),
                h == null || h.isNull("until") ? -1 : h.optLong("until"),
                schedule == null ? null : schedule.optString("off", null), schedule == null ? null : schedule.optString("on", null),
                System.currentTimeMillis(), TimeZone.getDefault());
        holdId = hold.applied;
        holdEnded = hold.endedId;
        if (hold.changed) {
            hold.changed = false;
            prefs.edit().putString("holds_ended", hold.ended()).putString("hold_seen", hold.seenId)
                    .putLong("hold_seen_at", hold.seenAt).apply();
        }
        if (holdId == null ? before != null : !holdId.equals(before)) {
            Log.i(AgentService.TAG, holdId != null ? "applying hold " + holdId : "hold " + before + " no longer applies");
            rules.holdChanged(holdId != null);
        }
        return held;
    }

    /** The frame's brightness now, 0-255, or -1. */
    int brightnessValue() {
        return resolver == null ? -1 : Settings.System.getInt(resolver, Settings.System.SCREEN_BRIGHTNESS, -1);
    }

    /**
     * The screen's real level, {source, percent}, or null. In automatic, Android doesn't write
     * the level it picks to the brightness setting, so this is the way to know it.
     */
    Object[] level() {
        Object[] level = ScreenRules.level(Root.run(ScreenRules.LEVEL_COMMAND));
        if (level != null) lastLevel = (Integer) level[1];
        return level;
    }

    /** The real level last read in automatic (percent), or -1: for the page, which polls too often to read it. */
    volatile int lastLevel = -1;

    /** "auto" or "fixed", as the frame has it now; null if unknown. */
    String brightnessMode() {
        int mode = resolver == null ? -1 : Settings.System.getInt(resolver, Settings.System.SCREEN_BRIGHTNESS_MODE, -1);
        return mode == Settings.System.SCREEN_BRIGHTNESS_MODE_AUTOMATIC ? "auto"
                : mode == Settings.System.SCREEN_BRIGHTNESS_MODE_MANUAL ? "fixed" : null;
    }

    /** From the frame's settings panel (1-100 %, 0 for automatic): applied now, and the server is told. */
    synchronized boolean setBrightnessNow(int percent, long now) {
        percent = Math.max(0, Math.min(100, percent));
        if (Root.run(ScreenRules.brightnessCommand(percent)) == null) return false;
        Log.i(AgentService.TAG, "brightness set on the frame to " + (percent == 0 ? "automatic" : percent + "%"));
        ownBrightnessAt = now;
        adopt(percent, now);
        return true;
    }

    private void adopt(int percent, long now) {
        panelBrightness = percent;
        panelBrightnessUntil = now + PANEL_BRIGHTNESS_MS;
    }

    /** The frame's brightness as the agent sets it: 0 for automatic, 1-100 %, -1 unknown. */
    int currentBrightness() {
        String mode = brightnessMode();
        if ("auto".equals(mode)) return 0;
        int value = brightnessValue();
        return "fixed".equals(mode) && value >= 0 ? Math.max(1, Math.round(value * 100 / 255f)) : -1;
    }

    /**
     * A change made with Android's own brightness controls, once it has settled: kept (the
     * config's value isn't put back) and returned for the server (0 for automatic), or -1.
     */
    synchronized int outsideBrightness(long now) {
        int expected = panelBrightness != null ? panelBrightness : rules.appliedBrightness();
        int found = rules.outsideBrightness(currentBrightness(), expected, now, ownBrightnessAt);
        if (found >= 0) {
            Log.i(AgentService.TAG, "brightness changed on the frame to " + (found == 0 ? "automatic" : found + "%"));
            adopt(found, now);
        }
        return found;
    }

    /** Sets the config's brightness (1-100 %, or automatic for none) at start and when it or its seq changes. */
    private synchronized void brightness(JSONObject screen, long now) {
        // No config yet: leave the frame's brightness alone.
        if (screen == null || now < brightnessRetryAt) return;
        int percent = screen.isNull("brightness") ? 0 : Math.max(1, Math.min(100, screen.optInt("brightness")));
        long seq = screen.optLong("brightness_seq", 0);
        if (panelBrightness != null && now < panelBrightnessUntil && seq == rules.appliedSeq()) {
            // Until the server has the frame's own value, don't put the old one back. A new seq
            // is an explicit change from reframe or Home Assistant: that wins.
            if (percent != panelBrightness) return;
            rules.brightnessApplied(percent, seq);
            panelBrightness = null;
            return;
        }
        panelBrightness = null;
        if (!rules.brightnessDue(percent, seq)) return;
        if (Root.run(ScreenRules.brightnessCommand(percent)) != null) {
            ownBrightnessAt = now;
            Log.i(AgentService.TAG, "brightness set to " + (percent == 0 ? "automatic" : percent + "%") + " (seq " + seq + ")");
            rules.brightnessApplied(percent, seq);
            brightnessRetryAt = 0;
        } else {
            brightnessRetryAt = now + BRIGHTNESS_RETRY_MS;
        }
    }

    private void set(boolean on, long now) {
        if (isOn() == on) return;
        ownActionUntil = now + OWN_ACTION_MS;
        // 26 is the power key (a toggle, so only when the state differs); 224 is wake up.
        Root.run(on ? "input keyevent 224" : "input keyevent 26");
    }
}
