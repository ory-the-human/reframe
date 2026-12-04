package app.reframe.agent;

/**
 * Decides whether the screen should be on, from the owner's hold, whether the frame follows
 * the schedule, the schedule, the room light and touches. It answers only on changes, so
 * someone switching the screen on the frame isn't overruled until the next one. No Android
 * here, so agent/test.sh can test it; Screen switches the screen.
 */
final class ScreenRules {
    static final long TOUCH_MS = 5 * 60 * 1000;
    static final long LIGHT_MS = 3 * 1000;  // lit this long before the screen comes back

    private long darkSince, lightSince;
    private long touchUntil;
    private Boolean lastWanted;
    private boolean lastFollow = true;
    String why = "on";

    /** Someone woke the screen. */
    void touched(long now) {
        touchUntil = now + TOUCH_MS;
    }

    /** A hold started (true) or ended: switch to what the screen should now be, even if that's unchanged. */
    void holdChanged(boolean started) {
        lastWanted = null;
        // A touch from before doesn't outlast the owner's new choice.
        if (started) touchUntil = 0;
    }

    /**
     * The state to switch the screen to now, or null to leave it alone.
     *
     * @param held the hold's state, or null for none
     * @param lux the room light, or NaN without a reading
     * @param darkLux below this the room is dark; NaN when the dark rule is off
     */
    Boolean decide(boolean follow, Boolean held, boolean offHours, float lux, double darkLux, long darkMs, long now) {
        // The light is tracked also while not following, so the dark rule applies at once when it's back.
        if (!Double.isNaN(darkLux) && !Float.isNaN(lux)) {
            if (lux < darkLux) {
                lightSince = 0;
                if (darkSince == 0) darkSince = now;
            } else {
                if (lightSince == 0) lightSince = now;
                if (now - lightSince >= LIGHT_MS) darkSince = 0;
            }
        } else {
            darkSince = lightSince = 0;
        }
        if (follow != lastFollow) {
            lastFollow = follow;
            lastWanted = null;
        }

        boolean off = false;
        String reason = "on";
        if (held != null) {
            off = !held;
            reason = "hold";
        } else if (!follow) {
            why = "manual";
            return null;
        } else if (offHours) {
            off = true;
            reason = "schedule";
        } else if (darkSince != 0 && now - darkSince >= darkMs) {
            off = true;
            reason = "dark";
        }

        boolean wanted = !off;
        if (off && now < touchUntil) {
            wanted = true;
            reason = "touch";
        }
        why = reason;
        if (lastWanted != null && lastWanted == wanted) return null;
        lastWanted = wanted;
        return wanted;
    }

    private int brightness = -1;  // the percent last applied, 0 for automatic, -1 before the first
    private long brightnessSeq = -1;

    /** Whether the config's brightness (0 for automatic) should be applied: at start, and when it or its seq changes. */
    boolean brightnessDue(int percent, long seq) {
        return percent != brightness || seq != brightnessSeq;
    }

    void brightnessApplied(int percent, long seq) {
        brightness = percent;
        brightnessSeq = seq;
    }

    long appliedSeq() {
        return brightnessSeq;
    }

    /**
     * Prints the screen's level as "source level max", as root: the first backlight in
     * /sys/class/backlight, else the LCD's LED (MediaTek and others), else the level automatic
     * brightness picked, from Android's display service (0-255).
     */
    static final String LEVEL_COMMAND =
            "for b in /sys/class/backlight/*; do [ -r $b/brightness ] && echo backlight $(cat $b/brightness $b/max_brightness) && exit; done; "
            + "l=/sys/class/leds/lcd-backlight; [ -r $l/brightness ] && echo leds $(cat $l/brightness $l/max_brightness) && exit; "
            + "a=$(dumpsys display | grep -o 'mScreenAutoBrightness=[0-9]*' | head -1 | cut -d= -f2); [ -n \"$a\" ] && echo display $a 255";

    /** {source, percent} from LEVEL_COMMAND's output, or null. */
    static Object[] level(String out) {
        if (out == null) return null;
        String[] parts = out.trim().split("\\s+");
        if (parts.length < 3) return null;
        try {
            int level = Integer.parseInt(parts[1]), max = Integer.parseInt(parts[2]);
            if (max <= 0 || level < 0) return null;
            return new Object[]{parts[0], Math.min(100, Math.round(level * 100f / max))};
        } catch (NumberFormatException e) {
            return null;
        }
    }

    /** The brightness last applied (0 for automatic), or -1 before the first. */
    int appliedBrightness() {
        return brightness;
    }

    static final long OUTSIDE_STEADY_MS = 2000;  // a slider being dragged settles first
    static final long OWN_BRIGHTNESS_MS = 5000;  // the agent's own change may show up late
    private int outside = -1;
    private long outsideSince;

    /**
     * A brightness someone set with Android's own controls, to adopt (0 for automatic, 1-100 %),
     * or -1. `current` is the frame's now (-1 unknown), `expected` what the agent set (-1 nothing
     * yet). It must differ for OUTSIDE_STEADY_MS, and not just after the agent's own change.
     */
    int outsideBrightness(int current, int expected, long now, long ownChangeAt) {
        if (current < 0 || expected < 0 || current == expected || now - ownChangeAt < OWN_BRIGHTNESS_MS) {
            outside = -1;
            return -1;
        }
        if (current != outside) {
            outside = current;
            outsideSince = now;
            return -1;
        }
        if (now - outsideSince < OUTSIDE_STEADY_MS) return -1;
        outside = -1;
        return current;
    }

    /**
     * The root command that applies a brightness: 1-100 %, or 0 for automatic. Automatic goes
     * off first for a fixed one, or it changes the value again.
     */
    static String brightnessCommand(int percent) {
        if (percent <= 0) return "settings put system screen_brightness_mode 1";
        int value = Math.round(Math.min(100, percent) * 255 / 100f);
        return "settings put system screen_brightness_mode 0 && settings put system screen_brightness " + value;
    }
}
