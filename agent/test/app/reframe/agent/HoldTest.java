package app.reframe.agent;

import java.util.Calendar;
import java.util.TimeZone;

/** Tests for Schedule and Hold, without Android: run by agent/test.sh. */
public class HoldTest {
    private static final TimeZone TZ = TimeZone.getTimeZone("America/New_York");
    private static int failures;

    public static void main(String[] args) {
        nextSwitch();
        inOffHours();
        untilTime();
        untilScheduleSwitch();
        noSchedule();
        endedStaysEnded();
        clockNotSet();
        newHoldReplacesOld();
        if (failures > 0) {
            System.out.println(failures + " failed");
            System.exit(1);
        }
        System.out.println("ok");
    }

    static void nextSwitch() {
        // Off 23:00, on 07:00.
        check("evening -> 23:00", Schedule.nextSwitch("23:00", "07:00", at(2026, 12, 4, 20, 0), TZ), at(2026, 12, 4, 23, 0));
        check("night -> 07:00 next day", Schedule.nextSwitch("23:00", "07:00", at(2026, 12, 4, 23, 30), TZ), at(2026, 12, 5, 7, 0));
        check("early -> 07:00 same day", Schedule.nextSwitch("23:00", "07:00", at(2026, 12, 5, 3, 0), TZ), at(2026, 12, 5, 7, 0));
        check("exactly at a switch -> the next one", Schedule.nextSwitch("23:00", "07:00", at(2026, 12, 4, 23, 0), TZ), at(2026, 12, 5, 7, 0));
        check("same times never switch", Schedule.nextSwitch("07:00", "07:00", at(2026, 12, 4, 3, 0), TZ), Long.MAX_VALUE);
        check("bad times never switch", Schedule.nextSwitch("", "07:00", at(2026, 12, 4, 3, 0), TZ), Long.MAX_VALUE);
        // DST ends on 2026-11-01 in New York: 01:30 happens twice, the switch is still 07:00 local.
        check("across DST", Schedule.nextSwitch("23:00", "07:00", at(2026, 10, 31, 23, 30), TZ), at(2026, 11, 1, 7, 0));
    }

    static void inOffHours() {
        check("off at night", Schedule.inOffHours("23:00", "07:00", at(2026, 12, 4, 23, 30), TZ), true);
        check("on in the day", Schedule.inOffHours("23:00", "07:00", at(2026, 12, 4, 12, 0), TZ), false);
        check("daytime off hours", Schedule.inOffHours("09:00", "17:00", at(2026, 12, 4, 12, 0), TZ), true);
    }

    static void untilTime() {
        Hold h = new Hold(null, null, 0);
        long now = at(2026, 12, 4, 20, 0);
        long until = now / 1000 + 3600;
        check("applies before until", h.decide("h-1", false, until, "23:00", "07:00", now, TZ), Boolean.FALSE);
        check("reports the applied id", h.applied, "h-1");
        check("ignores the schedule switch", h.decide("h-1", false, until, "20:30", "07:00", now + 40 * 60000, TZ), Boolean.FALSE);
        check("ends at until", h.decide("h-1", false, until, "23:00", "07:00", now + 3600 * 1000, TZ), null);
        check("reports the end", h.endedId, "h-1");
        check("nothing applied", h.applied, null);
    }

    static void untilScheduleSwitch() {
        Hold h = new Hold(null, null, 0);
        long seen = at(2026, 12, 4, 20, 0);
        check("held on", h.decide("h-2", true, -1, "23:00", "07:00", seen, TZ), Boolean.TRUE);
        check("first sight saved", h.changed && "h-2".equals(h.seenId) && h.seenAt == seen, true);
        check("still held at 22:59", h.decide("h-2", true, -1, "23:00", "07:00", at(2026, 12, 4, 22, 59), TZ), Boolean.TRUE);
        // After a restart, the saved first sight still counts.
        Hold again = new Hold(h.ended(), h.seenId, h.seenAt);
        check("ends at 23:00 after a restart", again.decide("h-2", true, -1, "23:00", "07:00", at(2026, 12, 4, 23, 0), TZ), null);
        check("end reported", again.endedId, "h-2");

        // Seen during the off hours, it lasts until they end.
        Hold night = new Hold(null, null, 0);
        check("held on at night", night.decide("h-3", true, -1, "23:00", "07:00", at(2026, 12, 4, 23, 30), TZ), Boolean.TRUE);
        check("still held at 06:59", night.decide("h-3", true, -1, "23:00", "07:00", at(2026, 12, 5, 6, 59), TZ), Boolean.TRUE);
        check("ends at 07:00", night.decide("h-3", true, -1, "23:00", "07:00", at(2026, 12, 5, 7, 0), TZ), null);
    }

    static void noSchedule() {
        Hold h = new Hold(null, null, 0);
        check("no schedule: held", h.decide("h-4", false, -1, null, null, at(2026, 12, 4, 20, 0), TZ), Boolean.FALSE);
        check("no schedule: still held a week later", h.decide("h-4", false, -1, null, null, at(2026, 12, 11, 20, 0), TZ), Boolean.FALSE);
        check("no hold", h.decide(null, false, -1, null, null, at(2026, 12, 11, 20, 0), TZ), null);
        check("no hold: nothing reported", h.applied == null && h.endedId == null, true);
    }

    static void endedStaysEnded() {
        Hold h = new Hold("h-0\nh-5", null, 0);
        check("an ended hold isn't applied", h.decide("h-5", true, -1, null, null, at(2026, 12, 4, 20, 0), TZ), null);
        check("and is reported", h.endedId, "h-5");
        for (int i = 0; i < Hold.KEEP_ENDED + 5; i++) h.decide("x-" + i, true, 0, null, null, at(2026, 12, 4, 20, 0), TZ);
        check("keeps the last ones", h.ended().split("\n").length, Hold.KEEP_ENDED);
        check("the newest kept", h.decide("x-" + (Hold.KEEP_ENDED + 4), true, -1, null, null, at(2026, 12, 4, 20, 0), TZ), null);
    }

    static void clockNotSet() {
        // After a boot the clock is in 1970 until the server sets it.
        Hold h = new Hold(null, null, 0);
        check("applied while the clock is wrong", h.decide("h-6", false, -1, "23:00", "07:00", 5000, TZ), Boolean.FALSE);
        check("first sight not taken from a wrong clock", h.seenId, null);
        check("a past until doesn't end it either", h.decide("h-6", false, 10, "23:00", "07:00", 5000, TZ), Boolean.FALSE);
        Hold saved = new Hold(null, "h-7", at(2026, 12, 4, 20, 0));
        check("a saved hold survives a wrong clock", saved.decide("h-7", false, -1, "23:00", "07:00", 5000, TZ), Boolean.FALSE);
        check("then ends on time", saved.decide("h-7", false, -1, "23:00", "07:00", at(2026, 12, 4, 23, 1), TZ), null);
    }

    static void newHoldReplacesOld() {
        Hold h = new Hold(null, null, 0);
        h.decide("h-8", false, -1, "23:00", "07:00", at(2026, 12, 4, 20, 0), TZ);
        check("a new hold starts its own wait", h.decide("h-9", true, -1, "23:00", "07:00", at(2026, 12, 4, 23, 30), TZ), Boolean.TRUE);
        check("seen at its own time", h.seenAt, at(2026, 12, 4, 23, 30));
        check("the old one isn't marked ended", h.ended(), "");
    }

    private static long at(int y, int mo, int d, int h, int mi) {
        Calendar c = Calendar.getInstance(TZ);
        c.clear();
        c.set(y, mo - 1, d, h, mi);
        return c.getTimeInMillis();
    }

    private static void check(String what, Object got, Object want) {
        if (got == null ? want == null : got.equals(want)) return;
        failures++;
        System.out.println("FAIL " + what + ": got " + got + ", want " + want);
    }
}
