package app.reframe.agent;

/** Tests for ScreenRules, without Android: run by agent/test.sh. */
public class ScreenRulesTest {
    private static final float NO_LUX = Float.NaN;
    private static final double NO_DARK = Double.NaN;
    private static int failures;

    public static void main(String[] args) {
        schedule();
        dark();
        touch();
        hold();
        notFollowing();
        followingAgain();
        brightness();
        if (failures > 0) {
            System.out.println(failures + " failed");
            System.exit(1);
        }
        System.out.println("ok");
    }

    static void schedule() {
        ScreenRules r = new ScreenRules();
        check("starts on", r.decide(true, null, false, NO_LUX, NO_DARK, 30000, 0), Boolean.TRUE);
        check("why on", r.why, "on");
        check("no change, no switch", r.decide(true, null, false, NO_LUX, NO_DARK, 30000, 1000), null);
        check("off hours", r.decide(true, null, true, NO_LUX, NO_DARK, 30000, 2000), Boolean.FALSE);
        check("why schedule", r.why, "schedule");
    }

    static void dark() {
        ScreenRules r = new ScreenRules();
        // Times are the uptime clock, never 0.
        r.decide(true, null, false, 2, 5, 30000, 1000);
        check("dark, not long enough", r.decide(true, null, false, 2, 5, 30000, 30999), null);
        check("dark long enough", r.decide(true, null, false, 2, 5, 30000, 31000), Boolean.FALSE);
        check("why dark", r.why, "dark");
        r.decide(true, null, false, 50, 5, 30000, 32000);
        check("lit, not long enough", r.decide(true, null, false, 50, 5, 30000, 34999), null);
        check("lit long enough", r.decide(true, null, false, 50, 5, 30000, 35000), Boolean.TRUE);
    }

    static void touch() {
        ScreenRules r = new ScreenRules();
        r.decide(true, null, true, NO_LUX, NO_DARK, 30000, 0);
        r.touched(1000);
        check("a touch wakes it", r.decide(true, null, true, NO_LUX, NO_DARK, 30000, 1000), Boolean.TRUE);
        check("why touch", r.why, "touch");
        check("for 5 minutes", r.decide(true, null, true, NO_LUX, NO_DARK, 30000, 1000 + ScreenRules.TOUCH_MS), Boolean.FALSE);
    }

    static void hold() {
        ScreenRules r = new ScreenRules();
        r.decide(true, null, true, NO_LUX, NO_DARK, 30000, 0);
        r.holdChanged(true);
        check("a hold beats the schedule", r.decide(true, Boolean.TRUE, true, NO_LUX, NO_DARK, 30000, 1000), Boolean.TRUE);
        check("why hold", r.why, "hold");
        r.holdChanged(false);
        check("the schedule again when it ends", r.decide(true, null, true, NO_LUX, NO_DARK, 30000, 2000), Boolean.FALSE);
        r.holdChanged(true);
        check("a hold off switches even when unchanged", r.decide(true, Boolean.FALSE, true, NO_LUX, NO_DARK, 30000, 3000), Boolean.FALSE);
    }

    static void notFollowing() {
        ScreenRules r = new ScreenRules();
        check("not following: never switched at start", r.decide(false, null, true, 1, 5, 30000, 0), null);
        check("why manual", r.why, "manual");
        check("nor in the dark", r.decide(false, null, true, 1, 5, 30000, 60000), null);
        r.holdChanged(true);
        check("a hold applies", r.decide(false, Boolean.FALSE, false, NO_LUX, NO_DARK, 30000, 61000), Boolean.FALSE);
        check("why hold", r.why, "hold");
        r.holdChanged(false);
        check("its end leaves the screen as it is", r.decide(false, null, false, NO_LUX, NO_DARK, 30000, 62000), null);
        check("manual again", r.why, "manual");
    }

    static void followingAgain() {
        ScreenRules r = new ScreenRules();
        r.decide(true, null, false, 1, 5, 30000, 0);
        check("following: on", r.decide(true, null, false, 1, 5, 30000, 1000), null);
        check("not following in the dark", r.decide(false, null, false, 1, 5, 30000, 40000), null);
        // The room has been dark for 40 s: off at once.
        check("following again decides at once", r.decide(true, null, false, 1, 5, 30000, 41000), Boolean.FALSE);
        check("why dark", r.why, "dark");

        ScreenRules s = new ScreenRules();
        s.decide(true, null, false, NO_LUX, NO_DARK, 30000, 0);
        s.decide(false, null, false, NO_LUX, NO_DARK, 30000, 1000);
        check("switches even when the decision is the same", s.decide(true, null, false, NO_LUX, NO_DARK, 30000, 2000), Boolean.TRUE);
    }

    static void brightness() {
        ScreenRules r = new ScreenRules();
        check("at start: automatic", r.brightnessDue(0, 0), true);
        r.brightnessApplied(0, 0);
        check("unchanged", r.brightnessDue(0, 0), false);
        check("a new seq applies it again", r.brightnessDue(0, 1), true);
        r.brightnessApplied(0, 1);
        check("a new value", r.brightnessDue(80, 1), true);
        check("auto command", ScreenRules.brightnessCommand(0), "settings put system screen_brightness_mode 1");
        check("fixed command", ScreenRules.brightnessCommand(80),
                "settings put system screen_brightness_mode 0 && settings put system screen_brightness 204");
    }

    private static void check(String what, Object got, Object want) {
        if (got == null ? want == null : got.equals(want)) return;
        failures++;
        System.out.println("FAIL " + what + ": got " + got + ", want " + want);
    }
}
