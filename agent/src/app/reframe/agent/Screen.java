package app.reframe.agent;

import android.content.SharedPreferences;
import android.os.PowerManager;
import android.util.Log;

import org.json.JSONObject;

import java.util.TimeZone;

/**
 * Decides whether the screen should be on, from the owner's hold, the schedule, the
 * room light and touches, and switches it when that decision changes. It acts only on
 * changes, so someone turning the screen on or off by hand isn't overruled until the
 * next one. Also sets the brightness the config asks for.
 */
final class Screen {
    static final long TOUCH_MS = 5 * 60 * 1000;
    static final long LIGHT_MS = 3 * 1000;  // lit this long before the screen comes back
    static final long OWN_ACTION_MS = 5 * 1000;
    static final long BRIGHTNESS_RETRY_MS = 60 * 1000;

    private final PowerManager power;
    private final SharedPreferences prefs;
    private final Hold hold;

    float lux = Float.NaN;
    long luxAt;
    private long darkSince, lightSince;
    private long touchUntil;
    private long ownActionUntil;
    private Boolean lastWanted;
    private int brightness = -1;  // the percent last applied, 0 for none, -1 before the first tick
    private long brightnessRetryAt;
    String why = "on";
    /** For the report: the hold being applied, and the config's hold if it has ended, or null. */
    volatile String holdId, holdEnded;
    /** Runs when a hold ends here, so the server hears of it at once. */
    Runnable onHoldEnded;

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
            touchUntil = now + TOUCH_MS;
            Log.i(AgentService.TAG, "screen turned on by hand; keeping it on for 5 minutes");
        }
    }

    boolean isOn() {
        return power.isInteractive();
    }

    /** Called about once a second. */
    void tick(JSONObject screen, long now) {
        boolean off = false;
        String reason = "on";

        JSONObject schedule = screen == null ? null : screen.optJSONObject("schedule");
        if (schedule != null && Schedule.inOffHours(schedule.optString("off"), schedule.optString("on"),
                System.currentTimeMillis(), TimeZone.getDefault())) {
            off = true;
            reason = "schedule";
        }

        if (screen != null && screen.optBoolean("dark", false) && !Float.isNaN(lux)) {
            double threshold = screen.optDouble("dark_lux", 5);
            if (lux < threshold) {
                lightSince = 0;
                if (darkSince == 0) darkSince = now;
            } else {
                if (lightSince == 0) lightSince = now;
                if (now - lightSince >= LIGHT_MS) darkSince = 0;
            }
            if (!off && darkSince != 0 && now - darkSince >= screen.optLong("dark_seconds", 30) * 1000) {
                off = true;
                reason = "dark";
            }
        } else {
            darkSince = lightSince = 0;
        }

        Boolean held = held(screen, schedule);
        if (held != null) {
            off = !held;
            reason = "hold";
        }

        boolean wanted = !off;
        if (off && now < touchUntil) {
            wanted = true;
            reason = "touch";
        }
        why = reason;

        if (lastWanted == null || lastWanted != wanted) {
            Log.i(AgentService.TAG, "screen should be " + (wanted ? "on" : "off") + " (" + reason + ")");
            lastWanted = wanted;
            set(wanted, now);
        }
        brightness(screen, now);
    }

    /** The state the config's hold asks for, or null. A hold starting or ending switches the screen even if the decision stays. */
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
            lastWanted = null;
            // A touch from before doesn't outlast the owner's new choice.
            if (holdId != null) touchUntil = 0;
            if (holdId == null && before.equals(holdEnded) && onHoldEnded != null) onHoldEnded.run();
        }
        return held;
    }

    /** Sets the config's brightness (1-100 %) when it changes and at start; leaves the frame's own alone when there's none. */
    private void brightness(JSONObject screen, long now) {
        int percent = screen == null || screen.isNull("brightness") ? 0 : Math.max(1, Math.min(100, screen.optInt("brightness")));
        if (percent == brightness || now < brightnessRetryAt) return;
        if (percent == 0) {
            brightness = 0;
            return;
        }
        int value = Math.round(percent * 255 / 100f);
        // Automatic brightness off first, or it changes the value again.
        if (Root.run("settings put system screen_brightness_mode 0 && settings put system screen_brightness " + value) != null) {
            Log.i(AgentService.TAG, "brightness set to " + percent + "% (" + value + ")");
            brightness = percent;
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
