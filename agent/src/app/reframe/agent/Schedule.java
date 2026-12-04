package app.reframe.agent;

import java.util.Calendar;
import java.util.TimeZone;

/** The screen schedule's times (HH:MM, local time). No Android here, so agent/test.sh can test it. */
final class Schedule {
    private Schedule() {}

    /** Whether `atMs` is between off and on, which may span midnight. */
    static boolean inOffHours(String off, String on, long atMs, TimeZone tz) {
        int start = minutes(off), end = minutes(on);
        if (start < 0 || end < 0 || start == end) return false;
        Calendar c = Calendar.getInstance(tz);
        c.setTimeInMillis(atMs);
        int now = c.get(Calendar.HOUR_OF_DAY) * 60 + c.get(Calendar.MINUTE);
        return start < end ? now >= start && now < end : now >= start || now < end;
    }

    /** The first time after `fromMs` that the schedule switches to its off or on hours, or Long.MAX_VALUE if it never does. */
    static long nextSwitch(String off, String on, long fromMs, TimeZone tz) {
        int start = minutes(off), end = minutes(on);
        if (start < 0 || end < 0 || start == end) return Long.MAX_VALUE;
        long next = Long.MAX_VALUE;
        for (int day = 0; day <= 2; day++) {
            for (int m : new int[] {start, end}) {
                Calendar c = Calendar.getInstance(tz);
                c.setTimeInMillis(fromMs);
                c.add(Calendar.DAY_OF_MONTH, day);
                c.set(Calendar.HOUR_OF_DAY, m / 60);
                c.set(Calendar.MINUTE, m % 60);
                c.set(Calendar.SECOND, 0);
                c.set(Calendar.MILLISECOND, 0);
                long t = c.getTimeInMillis();
                if (t > fromMs && t < next) next = t;
            }
        }
        return next;
    }

    static int minutes(String hhmm) {
        try {
            String[] parts = hhmm.split(":");
            return Integer.parseInt(parts[0]) * 60 + Integer.parseInt(parts[1]);
        } catch (Exception e) {
            return -1;
        }
    }
}
