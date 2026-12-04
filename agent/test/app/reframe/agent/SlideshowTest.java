package app.reframe.agent;

import java.util.List;

/** Tests for Slideshow, without Android: run by agent/test.sh. */
public class SlideshowTest {
    private static final long NOW_S = 1796000000L;
    private static final long UP = 50_000_000L;  // the uptime clock: far from the wall clock, as on a frame
    private static int failures;

    public static void main(String[] args) {
        actionsGoOutOnce();
        oldActionsAreDropped();
        onlyNextAndPrevious();
        showing();
        if (failures > 0) {
            System.out.println(failures + " failed");
            System.exit(1);
        }
        System.out.println("ok");
    }

    static void actionsGoOutOnce() {
        Slideshow s = new Slideshow();
        s.add("a-1", "next", 1000);
        s.add("a-2", "previous", 1000);
        s.add("a-1", "next", 1500);  // the same one again
        List<String[]> taken = s.take(2000);
        check("two actions", taken.size(), 2);
        check("oldest first", taken.get(0)[0] + " " + taken.get(0)[1], "a-1 next");
        check("then previous", taken.get(1)[1], "previous");
        check("taken once", s.take(2000).size(), 0);
        s.add("a-1", "next", 3000);
        check("a done id never comes back", s.take(3000).size(), 0);
    }

    static void oldActionsAreDropped() {
        Slideshow s = new Slideshow();
        s.add("a-3", "next", 1000);
        check("dropped after 30 s", s.take(1000 + Slideshow.ACTION_MS).size(), 0);
    }

    static void onlyNextAndPrevious() {
        Slideshow s = new Slideshow();
        s.add("a-4", "pause", 0);
        s.add("", "next", 0);
        s.add(null, "next", 0);
        check("nothing else", s.take(0).size(), 0);
    }

    static void showing() {
        Slideshow s = new Slideshow();
        check("nothing before the page says", s.showingId(), null);
        check("page's pause unknown", s.pagePaused(), null);
        s.page("p1.jpg", "photo", NOW_S - 5, false, NOW_S * 1000, UP);
        check("id", s.showingId(), "p1.jpg");
        check("kind", s.kind(), "photo");
        check("since from the page", s.since(), NOW_S - 5);
        check("a photo changing by itself is no news", s.state(), "false null");
        String shown = s.state();
        s.page("p1.jpg", "photo", NOW_S + 60, false, (NOW_S + 60) * 1000, UP + (NOW_S + 60 - NOW_S) * 1000);
        check("same item keeps its since", s.since(), NOW_S - 5);
        check("state unchanged", s.state(), shown);
        s.page("p1.jpg", "photo", NOW_S + 60, true, (NOW_S + 60) * 1000, UP + (NOW_S + 60 - NOW_S) * 1000);
        check("pause changes the state", s.state().equals(shown), false);
        check("page's pause", s.pagePaused(), Boolean.TRUE);
        shown = s.state();
        s.page("p2.jpg", "photo", NOW_S + 70, true, (NOW_S + 70) * 1000, UP + (NOW_S + 70 - NOW_S) * 1000);
        check("still no news", s.state(), shown);
        s.add("a-9", "next", UP + 80_000);
        check("handed over", s.take(UP + 80_000).size(), 1);
        s.page("p3.jpg", "photo", NOW_S + 82, true, (NOW_S + 82) * 1000, UP + (NOW_S + 82 - NOW_S) * 1000);
        check("the item after a next is news", s.state().equals(shown), false);
        shown = s.state();
        s.page("p4.jpg", "photo", NOW_S + 130, true, (NOW_S + 130) * 1000, UP + (NOW_S + 130 - NOW_S) * 1000);
        check("the one after that isn't", s.state(), shown);
        s.page("v.mp4", "video", 0, true, NOW_S * 1000, UP);
        check("since from the agent when the page's is unset", s.since(), NOW_S);
        s.page("x", "slide", NOW_S, false, NOW_S * 1000, UP);
        check("unknown kind is nothing", s.showingId(), null);
        s.page(null, null, 0, false, NOW_S * 1000, UP);
        check("nothing", s.since(), 0L);
    }

    static void check(String what, Object got, Object want) {
        if (got == null ? want != null : !got.equals(want)) {
            failures++;
            System.out.println("FAIL " + what + ": got " + got + ", want " + want);
        }
    }
}
